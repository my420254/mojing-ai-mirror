// Package auth ports HotGo's mojing/auth.AuthenticateBearer: opaque access
// tokens stored as SHA-256 hashes in backend.auth_tokens.
//
// 包 auth 是 mojing-backend 的统一身份认证与账户中心模块（从原 HotGo 的认证逻辑迁移而来）：
// 1. 在三端架构（小程序/App <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中承担所有用户态入口守卫；
// 2. 采用“不透明随机令牌（Opaque Bearer Token）+ 数据库存储 SHA-256 哈希”机制，而非无状态 JWT，从而原生支持服务端即时吊销（logout/refresh rotation）；
// 3. 结合 Redis（cache.Store 与 ratelimit.Limiter）实现令牌校验加速、用户信息缓存防击穿/防雪崩及验证码暴力破解限流。
package auth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"log/slog"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/cache"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/ratelimit"
)

// User 表示通过 Bearer Token 鉴权后注入 Gin 上下文的当前登录用户精简身份。
type User struct {
	TokenID  string // 对应 backend.auth_tokens.id（UUID 字符串），用于登出时精准吊销当前会话令牌
	UserID   string // 对应 backend.users.id（UUID 字符串），所有下游业务表的主键外键关联依据
	Platform string // 客户端平台标识（如 ios/android/miniprogram/web/app）
}

// userKey 是 Gin Context 中存放 User 结构体的私有键，避免与其他中间件键名冲突。
const userKey = "auth.user"

// Current is the user Require stored; handlers behind Require always have one.
// Current 从 Gin 上下文中提取经过 Require 中间件校验的登录用户信息。
// 注意：必须在受 Require 保护的路由组内调用，否则 MustGet 会触发 panic（属于契约前置条件）。
func Current(c *gin.Context) User {
	return c.MustGet(userKey).(User)
}

// AvatarUploader stores a user avatar image and returns its stable URL.
// AvatarUploader 定义头像上传的防腐层接口，解耦 auth 模块与 media 模块（由 media.Handler 实现），
// 上传成功后返回持久化稳定的访问 URL（stable_url）。
type AvatarUploader interface {
	UploadUserImage(ctx context.Context, userID string, src io.Reader, size int64, sourceType, keyPrefix string) (string, error)
}

// AgentPrivacyWiper 抽象 mojing_agent 侧用户隐私一键销毁客户端，避免 auth 与 agent 包紧耦合。
type AgentPrivacyWiper interface {
	WipeUserPrivacy(ctx context.Context, userID string) error
}

// TOSObjectStore 抽象对象存储（Volc TOS）物理对象删除能力，供账号注销时销毁人脸/单据原图（G-SEC-03）。
type TOSObjectStore interface {
	Delete(ctx context.Context, key string) error
}

// Authenticator 是 auth 模块的核心服务对象，聚合数据库连接池、认证配置、头像上传器及可选 Redis 基础设施。
type Authenticator struct {
	pool       *pgxpool.Pool      // PostgreSQL 连接池，用于读写 users / auth_identities / auth_tokens / auth_verification_events
	cfg        config.Auth        // 认证配置（包含微信小程序 AppID/Secret 等）
	avatar     AvatarUploader     // 头像存储适配接口，可为 nil（未挂载媒体服务时返回不可用）
	tosStore   TOSObjectStore     // 可选 TOS 对象销毁器（若 avatar 同时实现该接口则自动挂载）
	cache      *cache.Store       // 可选 Redis 缓存封装（通过 WithInfra 注入，nil 时优雅降级为直查 DB）
	limiter    *ratelimit.Limiter // 可选 Redis 限流器（通过 WithInfra 注入，用于 OTP 试错次数限制）
	agentWiper AgentPrivacyWiper  // 可选 Agent 隐私清零客户端（G-SEC-03）
}

// NewAuthenticator 构造基础的 Authenticator 实例；如需启用 Redis 缓存与防刷限流，需链式调用 WithInfra。
func NewAuthenticator(pool *pgxpool.Pool, cfg config.Auth, avatar AvatarUploader) *Authenticator {
	a := &Authenticator{pool: pool, cfg: cfg, avatar: avatar}
	if store, ok := avatar.(TOSObjectStore); ok {
		a.tosStore = store
	}
	return a
}

// WithInfra attaches optional Redis-backed cache and rate-limiter infrastructure.
// WithInfra 注入可选的 Redis 缓存（cache.Store）与限流器（ratelimit.Limiter）基础设施，支持流式链式初始化。
func (a *Authenticator) WithInfra(c *cache.Store, l *ratelimit.Limiter) *Authenticator {
	a.cache = c
	a.limiter = l
	return a
}

// WithAgentWiper 注入 mojing_agent 隐私销毁回调客户端（用于账号注销一键清零 G-SEC-03）。
func (a *Authenticator) WithAgentWiper(w AgentPrivacyWiper) *Authenticator {
	a.agentWiper = w
	return a
}

// WithTOSStore 注入自定义 TOS 对象删除器（供测试替身或独立存储实例装配）。
func (a *Authenticator) WithTOSStore(s TOSObjectStore) *Authenticator {
	a.tosStore = s
	return a
}

// tokenCacheKey 生成访问令牌哈希对应的 Redis 逻辑缓存键（前缀由 cache.Store 统一追加命名空间）。
func tokenCacheKey(tokenHash string) string { return "auth:token:" + tokenHash }

// UserCacheKey returns the Redis cache key for a user's profile summary.
// UserCacheKey 返回用户画像摘要在 Redis 中的逻辑缓存键。
func UserCacheKey(userID string) string { return "auth:user:" + userID }

// invalidateToken 在令牌轮换（refresh）或主动登出（logout）后删除 Redis 中的访问令牌缓存，
// 确保旧令牌即使未到 2 分钟 TTL 也立即失效（Cache-Aside 写后删策略）。
func (a *Authenticator) invalidateToken(ctx context.Context, tokenHash string) {
	if a.cache != nil && tokenHash != "" {
		a.cache.Delete(ctx, tokenCacheKey(tokenHash))
	}
}

// invalidateUserProfile 在用户修改资料、切换通知开关、上传头像或换绑手机号后主动淘汰用户画像缓存，
// 防止下游读取到旧缓存（最终一致性保障）。
func (a *Authenticator) invalidateUserProfile(ctx context.Context, userID string) {
	if a.cache != nil && userID != "" {
		a.cache.Delete(ctx, UserCacheKey(userID))
	}
}

// Require rejects requests without a live token, answering with write (the
// envelope of the group it guards), and stores the user for Current.
// Require 返回 Gin 鉴权中间件：从 Authorization 请求头解析 Bearer Token 并校验有效性。
// 若鉴权失败则调用传入的 write 统一响应封装器（如 httpx.AppJSON）写回 401 并终止链；
// 鉴权成功则将 User 写入上下文供后续处理器通过 Current(c) 读取。
func (a *Authenticator) Require(write func(*gin.Context, any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		user, err := a.Authenticate(c.Request.Context(), c.GetHeader("Authorization"))
		if err != nil {
			write(c, nil, err)
			return
		}
		c.Set(userKey, user)
		c.Next()
	}
}

// Authenticate 执行核心令牌认证逻辑：
// 1. 解析 Authorization Header 中的 Bearer Token；
// 2. 使用 SHA-256 计算摘要（库内仅存哈希，不存明文）；
// 3. 通过 cache.GetOrLoadJSON 优先走 Redis（TTL 2 分钟 + 15 秒随机抖动防止雪崩，内置 singleflight 防击穿）；
// 4. 缓存未命中时回源 PostgreSQL 校验未软删、未吊销、未过期，并按 1 分钟节流窗口更新 last_used_at；
// 5. 故意不对未命中结果做空值负缓存，防止攻击者随机枚举令牌打爆 Redis，且保证新签发/恢复令牌即时生效。
func (a *Authenticator) Authenticate(ctx context.Context, authorization string) (User, error) {
	token := httpx.BearerToken(authorization)
	if token == "" {
		return User{}, httpx.NotAuthorized("AUTH_TOKEN_REQUIRED")
	}
	tokenHash := HashSecret(token)
	u, err := cache.GetOrLoadJSON[User](
		ctx,
		a.cache,
		"auth_token",
		tokenCacheKey(tokenHash),
		2*time.Minute,
		15*time.Second,
		func(loadCtx context.Context) (User, error) {
			var loaded User
			// 查询有效会话：必须未逻辑删除、未被主动吊销（revoked_at is null）且访问令牌尚未过期
			qErr := a.pool.QueryRow(loadCtx, `
		select id::text, user_id::text, coalesce(client_platform, '')
		from backend.auth_tokens
		where access_token_hash = $1
		  and deleted = false
		  and revoked_at is null
		  and access_expires_at > now()
	`, tokenHash).Scan(&loaded.TokenID, &loaded.UserID, &loaded.Platform)
			if qErr != nil {
				return User{}, qErr
			}
			// HotGo wrote last_used_at on every request. Writing at most once a minute
			// keeps the audit value without turning every read into a row update.
			// 写节流优化：仅当距上次记录超过 1 分钟时才更新 last_used_at，避免高频读请求把行级写锁变成数据库瓶颈；
			// 且即使更新失败也仅记录警告日志，不影响正常鉴权主流程（非关键路径降级）。
			if _, uErr := a.pool.Exec(loadCtx, `
		update backend.auth_tokens
		set last_used_at = now(), updated_at = now()
		where id = $1 and (last_used_at is null or last_used_at < now() - interval '1 minute')
	`, loaded.TokenID); uErr != nil {
				slog.WarnContext(loadCtx, "auth token last_used_at update failed", "err", uErr)
			}
			return loaded, nil
		},
		// Do not negative-cache bearer token misses: attackers probing random tokens would
		// bloat Redis, and re-seeded/reactivated tokens must take effect immediately.
		// 显式关闭空值缓存（notFoundPredicate 为 nil），避免恶意扫描随机 Token 污染 Redis 内存
		nil,
		nil,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return User{}, httpx.NotAuthorized("AUTH_TOKEN_INVALID")
	}
	if err != nil {
		return User{}, err
	}
	return u, nil
}

// HashSecret matches HotGo shared.HashSecret so existing tokens keep working.
// HashSecret 对敏感凭证（access_token / refresh_token）计算标准 SHA-256 十六进制摘要。
// 与历史 HotGo 实现保持字节级兼容，确保库内历史令牌在平滑迁移后仍可验证。
func HashSecret(secret string) string {
	sum := sha256.Sum256([]byte(secret))
	return hex.EncodeToString(sum[:])
}
