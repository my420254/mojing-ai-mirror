package auth

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"golang.org/x/crypto/bcrypt"

	"mojing-backend/internal/cache"
	"mojing-backend/internal/httpx"
)

// RegisterPublic mounts login/register/refresh routes that must stay outside
// Require. RegisterProtected mounts me/logout/profile behind Require.
// RegisterPublic 挂载无需登录态的公开认证接口（注册、登录、刷新令牌、发送验证码）。
// 必须挂载在 Require 鉴权中间件之外，并由上层路由组施加公开限流中间件（如 120 req/min）。
func (a *Authenticator) RegisterPublic(g *gin.RouterGroup) {
	g.POST("/auth/password-register", a.passwordRegister)
	g.POST("/auth/password-login", a.passwordLogin)
	g.POST("/auth/refresh", a.refresh)
	g.POST("/auth/verification-codes/send", a.sendVerificationCode)
	g.POST("/auth/wechat-miniprogram-login", a.wechatMiniProgramLogin)
	g.POST("/auth/phone-code-login", a.phoneCodeLogin)
	g.POST("/auth/email-code-login", a.emailCodeLogin)
}

// RegisterProtected 挂载需要有效 Bearer Token（经过 Require 中间件校验）的受保护接口，
// 包含登出、个人资料查询/更新、消息通知开关、头像上传与手机号换绑。
func (a *Authenticator) RegisterProtected(g *gin.RouterGroup) {
	g.POST("/auth/logout", a.logout)
	g.GET("/auth/me", a.me)
	g.GET("/user/profile", a.me)
	g.POST("/user/profile", a.updateProfile)
	g.PUT("/user/message-notify", a.setMessageNotify)
	g.POST("/user/avatar", a.uploadAvatar)
	g.POST("/user/mobile", a.rebindMobile)
}

// passwordBody 定义用户名密码注册请求体，要求密码不少于 8 位。
type passwordBody struct {
	Username       string `json:"username" binding:"required"`       // 登录用户名（内部会转为小写并 trim）
	Password       string `json:"password" binding:"required,min=8"` // 明文密码（至少 8 字符，使用 bcrypt 加盐哈希存储）
	ClientPlatform string `json:"client_platform"`                   // 客户端平台（ios/android/harmony/web/miniprogram/app）
	ClientID       string `json:"client_id"`                         // 设备/客户端实例 ID，留空则自动生成
	Nickname       string `json:"nickname"`                          // 可选初始昵称
}

// loginBody 定义用户名密码登录请求体。
type loginBody struct {
	Username       string `json:"username" binding:"required"`
	Password       string `json:"password" binding:"required"`
	ClientPlatform string `json:"client_platform"`
	ClientID       string `json:"client_id"`
}

// refreshBody 定义 Refresh Token 轮换请求体。
type refreshBody struct {
	RefreshToken string `json:"refresh_token" binding:"required"` // 原 refresh_token 明文，校验通过后立即吊销并签发新令牌对
	ClientID     string `json:"client_id"`
}

// profileBody 定义用户资料局部更新请求体；使用 *string 指针区分“未传字段（nil -> SQL coalesce 保留原值）”与“传空串清空”。
type profileBody struct {
	Nickname  *string `json:"nickname"`
	AvatarURL *string `json:"avatar_url"`
	Locale    *string `json:"locale"`
	Timezone  *string `json:"timezone"`
}

// passwordRegister 处理用户名密码注册：
// 1. 规范化用户名（去空白+全小写）并校验非空；
// 2. 使用 bcrypt.DefaultCost 生成随机盐哈希（抗彩虹表与暴力破解）；
// 3. 在事务内写入 backend.users 与 backend.auth_identities（由数据库唯一索引兜底重名冲突 -> AUTH_USERNAME_TAKEN）；
// 4. 提交事务后调用 issueToken 签发双令牌并返回完整用户画像。
func (a *Authenticator) passwordRegister(c *gin.Context) {
	var body passwordBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	username := normalizeUsername(body.Username)
	if username == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_PASSWORD_INVALID"))
		return
	}
	// bcrypt 内置随机盐，每次生成结果不同，cost=DefaultCost(10)
	hash, err := bcrypt.GenerateFromPassword([]byte(body.Password), bcrypt.DefaultCost)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	userID, identityID := uuid.NewString(), uuid.NewString()
	platform := normalizePlatform(body.ClientPlatform)
	ctx := c.Request.Context()
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	defer tx.Rollback(ctx)
	if err := insertUsernameUser(ctx, tx, userID, identityID, username, string(hash), body.Nickname, channelFromPlatform(platform)); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := tx.Commit(ctx); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := a.issueToken(ctx, userID, identityID, platform, body.ClientID, "password_register", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

// passwordLogin 处理用户名密码登录：
// 联表查询活跃用户及其 username 身份记录，随后用 bcrypt.CompareHashAndPassword 常时间比对密文；
// 无论“用户不存在”还是“密码错误”，均统一返回 AUTH_PASSWORD_INVALID，防止账号枚举攻击。
func (a *Authenticator) passwordLogin(c *gin.Context) {
	var body loginBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	username := normalizeUsername(body.Username)
	var userID, identityID, passwordHash string
	err := a.pool.QueryRow(c.Request.Context(), `
		select u.id::text, ai.id::text, coalesce(u.password_hash, '')
		from backend.users u
		join backend.auth_identities ai on ai.user_id = u.id and ai.deleted = false
		where u.deleted = false and lower(u.username) = $1
		  and ai.identity_type = 'username' and ai.subject = $1
		limit 1`, username).Scan(&userID, &identityID, &passwordHash)
	if err != nil || bcrypt.CompareHashAndPassword([]byte(passwordHash), []byte(body.Password)) != nil {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("AUTH_PASSWORD_INVALID"))
		return
	}
	out, err := a.issueToken(c.Request.Context(), userID, identityID, normalizePlatform(body.ClientPlatform), body.ClientID, "password", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

// refresh 实现 Refresh Token 单次轮换（Rotation）机制：
// 1. 对入参 refresh_token 计算 SHA-256 哈希，查询未删除、未吊销且未过期的令牌行；
// 2. 立即将该记录标记为 revoked_at=now(), revoke_reason='refreshed'，防止同一 refresh_token 被并发或二次重放；
// 3. 调用 invalidateToken 清除旧 access_token 在 Redis 中的缓存，使其即时失效；
// 4. 调用 issueToken 签发全新的一对 access_token 与 refresh_token。
func (a *Authenticator) refresh(c *gin.Context) {
	var body refreshBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	ctx := c.Request.Context()
	var tokenID, userID, identityID, platform, oldAccessHash string
	err := a.pool.QueryRow(ctx, `
		select id::text, user_id::text, identity_id::text, coalesce(client_platform,''), coalesce(access_token_hash,'')
		from backend.auth_tokens
		where refresh_token_hash = $1 and deleted = false and revoked_at is null and refresh_expires_at > now()`,
		HashSecret(body.RefreshToken)).Scan(&tokenID, &userID, &identityID, &platform, &oldAccessHash)
	if err != nil {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("AUTH_REFRESH_INVALID"))
		return
	}
	// 吊销旧令牌对，完成 Refresh Token Rotation
	if _, err := a.pool.Exec(ctx, `update backend.auth_tokens set revoked_at = now(), revoke_reason = 'refreshed', updated_at = now() where id = $1`, tokenID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	// 同步删除旧 access_token 的 Redis 缓存，缩短窗口期至 0
	a.invalidateToken(ctx, oldAccessHash)
	out, err := a.issueToken(ctx, userID, identityID, platform, body.ClientID, "refresh", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

// logout 吊销当前会话令牌（通过 Current(c).TokenID 精准定位）并清理 Redis 令牌缓存。
// 即使数据库行已不存在（pgx.ErrNoRows）也按幂等成功处理。
func (a *Authenticator) logout(c *gin.Context) {
	user := Current(c)
	var accessHash string
	err := a.pool.QueryRow(c.Request.Context(), `
		update backend.auth_tokens
		set revoked_at = now(), revoke_reason = 'logout', updated_at = now()
		where id = $1
		returning coalesce(access_token_hash, '')`, user.TokenID).Scan(&accessHash)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		httpx.AppJSON(c, nil, err)
		return
	}
	a.invalidateToken(c.Request.Context(), accessHash)
	httpx.AppJSON(c, gin.H{"logged_out": true}, nil)
}

// me 返回当前登录用户的完整画像摘要（复用 userProfile 缓存旁路加载）。
func (a *Authenticator) me(c *gin.Context) {
	profile, err := a.userProfile(c.Request.Context(), Current(c).UserID)
	httpx.AppJSON(c, profile, err)
}

// updateProfile 局部更新用户基础资料（nickname/avatar_url/locale/timezone）：
// 使用 SQL coalesce($n, column) 保留未传递的字段，更新后主动删除用户画像缓存并重新回源返回最新数据。
func (a *Authenticator) updateProfile(c *gin.Context) {
	var body profileBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := Current(c)
	if _, err := a.pool.Exec(c.Request.Context(), `
		update backend.users
		set nickname = coalesce($2, nickname),
		    avatar_url = coalesce($3, avatar_url),
		    locale = coalesce($4, locale),
		    timezone = coalesce($5, timezone),
		    updated_at = now()
		where id = $1 and deleted = false`,
		user.UserID, body.Nickname, body.AvatarURL, body.Locale, body.Timezone); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	a.invalidateUserProfile(c.Request.Context(), user.UserID)
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

// setMessageNotify 更新用户订阅消息通知偏好（存储在 Redis user_notify 持久化键中，TTL=0 永久），
// 并主动淘汰用户画像缓存使 subscribe_message_notify 摘要字段保持同步。
func (a *Authenticator) setMessageNotify(c *gin.Context) {
	var body struct {
		Enabled bool `json:"enabled"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := Current(c)
	ctx := c.Request.Context()
	if a.cache != nil && a.cache.Enabled() {
		// 使用 WithoutCancel + 独立 1.5s 超时，避免客户端断开导致半途取消，同时防止 Redis 阻塞拖垮请求
		rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 1500*time.Millisecond)
		val := "0"
		if body.Enabled {
			val = "1"
		}
		err := a.cache.Client().Set(rctx, a.cache.Key("user_notify", user.UserID), val, 0).Err()
		cancel()
		if err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	a.invalidateUserProfile(ctx, user.UserID)
	httpx.AppJSON(c, gin.H{"subscribe_message_notify": body.Enabled}, nil)
}

// loadMessageNotify 从 Redis 读取用户消息通知开关状态；Redis 未启用或读取失败时安全降级为 false。
func (a *Authenticator) loadMessageNotify(ctx context.Context, userID string) bool {
	if a.cache == nil || !a.cache.Enabled() {
		return false
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 1500*time.Millisecond)
	defer cancel()
	val, err := a.cache.Client().Get(rctx, a.cache.Key("user_notify", userID)).Result()
	return err == nil && val == "1"
}

// issueToken 生成新的不透明双令牌（access_token 有效期 2 小时，refresh_token 有效期 30 天）：
// - 明文以 acc_ / ref_ 前缀 + 128-bit crypto/rand 随机十六进制串返回给客户端；
// - 数据库 backend.auth_tokens 仅存储两者的 SHA-256 哈希值；
// - 返回体附带 token_type="Bearer" 与完整 user 画像，减少前端登录后的二次 /auth/me 请求。
func (a *Authenticator) issueToken(ctx context.Context, userID, identityID, platform, clientID, loginMethod, ip, ua string) (gin.H, error) {
	access, refresh := "acc_"+randomToken(), "ref_"+randomToken()
	if clientID == "" {
		clientID = platform + ":" + HashSecret(access)[:12]
	}
	if ip == "" {
		ip = "127.0.0.1"
	}
	accessExp := time.Now().Add(2 * time.Hour)
	refreshExp := time.Now().Add(30 * 24 * time.Hour)
	if _, err := a.pool.Exec(ctx, `
		insert into backend.auth_tokens
		  (id, user_id, identity_id, client_id, client_platform, access_token_hash, refresh_token_hash,
		   access_expires_at, refresh_expires_at, last_ip, last_user_agent)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::inet,$11)`,
		uuid.NewString(), userID, nullUUID(identityID), clientID, platform,
		HashSecret(access), HashSecret(refresh), accessExp, refreshExp, ip, ua); err != nil {
		return nil, err
	}
	profile, err := a.userProfile(ctx, userID)
	if err != nil {
		return nil, err
	}
	return gin.H{
		"access_token": access, "refresh_token": refresh,
		"access_expires_at":  accessExp.Format(time.RFC3339Nano),
		"refresh_expires_at": refreshExp.Format(time.RFC3339Nano),
		"token_type":         "Bearer", "client_platform": platform, "login_method": loginMethod,
		"user": profile,
	}, nil
}

// userProfile 通过 cache.GetOrLoadJSON 加载并脱敏组装用户画像：
// - 缓存策略：TTL 5 分钟 + 30 秒抖动（防雪崩），singleflight 并发合并（防击穿），pgx.ErrNoRows 映射为 USER_NOT_FOUND 哨兵缓存（防穿透）；
// - 隐私脱敏：返回 mobile_masked（前3后4）与 email_masked，不暴露明文敏感字段。
func (a *Authenticator) userProfile(ctx context.Context, userID string) (gin.H, error) {
	profile, err := cache.GetOrLoadJSON[gin.H](
		ctx,
		a.cache,
		"auth_user",
		UserCacheKey(userID),
		5*time.Minute,
		30*time.Second,
		func(loadCtx context.Context) (gin.H, error) {
			var mobile, email, username, nickname, avatar, locale, tz *string
			var hasWechatMini, hasWechatApp, hasPhone, hasEmail, hasUsername, hasDevice bool
			var boundCount int
			qErr := a.pool.QueryRow(loadCtx, `
		select mobile, email, username, nickname, avatar_url, locale, timezone,
		       has_wechat_miniapp_identity, has_wechat_app_identity, has_phone_identity, has_email_identity,
		       has_username_identity, has_bound_device, bound_device_count
		from backend.users where id = $1 and deleted = false`, userID).
				Scan(&mobile, &email, &username, &nickname, &avatar, &locale, &tz,
					&hasWechatMini, &hasWechatApp, &hasPhone, &hasEmail, &hasUsername, &hasDevice, &boundCount)
			if qErr != nil {
				return nil, qErr
			}
			return gin.H{
				"user_id": userID,
				"profile": gin.H{
					"nickname": deref(nickname), "avatar_url": deref(avatar),
					"locale": deref(locale), "timezone": deref(tz),
					"subscribe_message_notify": a.loadMessageNotify(loadCtx, userID),
				},
				"identity_summary": gin.H{
					"has_wechat_miniprogram": hasWechatMini, "has_wechat_app": hasWechatApp,
					"has_phone": hasPhone, "has_email": hasEmail, "has_username": hasUsername,
					"mobile_masked": maskMobile(deref(mobile)), "email_masked": maskEmail(deref(email)),
					"username": deref(username),
				},
				"device_summary": gin.H{"has_bound_device": hasDevice, "bound_device_count": boundCount},
			}, nil
		},
		func(err error) bool { return errors.Is(err, pgx.ErrNoRows) },
		func() error { return httpx.NotFound("USER_NOT_FOUND") },
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	return profile, nil
}

// normalizeUsername 统一用户名大小写并去除首尾空白。
func normalizeUsername(v string) string { return strings.ToLower(strings.TrimSpace(v)) }

// normalizePlatform 归一化客户端平台标识，未识别值回落为 "app"。
func normalizePlatform(p string) string {
	switch strings.ToLower(strings.TrimSpace(p)) {
	case "ios", "android", "harmony", "web", "miniprogram", "mini_program", "wechat_miniprogram":
		if p == "mini_program" || p == "wechat_miniprogram" {
			return "miniprogram"
		}
		return strings.ToLower(strings.TrimSpace(p))
	default:
		return "app"
	}
}

// randomToken 使用密码学安全随机数生成器（crypto/rand）生成 16 字节（32 位 hex）高熵令牌。
func randomToken() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

// nullIfEmpty 将空白字符串转为 nil 以便 PostgreSQL 插入 SQL NULL（避免空字符串触发唯一索引冲突）。
func nullIfEmpty(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

// nullUUID 将空字符串转换为 nil，避免非空检查或 ::uuid 类型转换失败。
func nullUUID(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// deref 安全解引用可空字符串指针，nil 时返回空字符串。
func deref(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}

// maskMobile 对手机号做脱敏处理（保留前 3 位与后 4 位，中间替换为 ****）。
func maskMobile(m string) string {
	m = strings.TrimSpace(m)
	if len(m) < 7 {
		return m
	}
	return m[:3] + "****" + m[len(m)-4:]
}

// maskEmail 对邮箱做脱敏处理（保留首字符与 @ 及域名部分，中间替换为 ***）。
func maskEmail(e string) string {
	e = strings.TrimSpace(e)
	at := strings.IndexByte(e, '@')
	if at <= 1 {
		return e
	}
	return e[:1] + "***" + e[at:]
}
