// Package realtime 负责为微信小程序提供 Centrifugo 实时连接接入能力：
//  1. handler.go: 基于当前已鉴权用户签发带频道白名单与 15 分钟有效期的 Centrifugo HMAC-SHA256 JWT 令牌；
//  2. proxy.go: 将小程序的 WebSocket 长连接端点 /connection/websocket 反向代理至 Centrifugo 网关。
//
// 在三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包处于前端实时通道的接入边界，将用户认证态安全地转化为 Centrifugo 可验证的无状态订阅凭证。
package realtime

import (
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// Handler 封装 Centrifugo 连接令牌签发处理器。
type Handler struct {
	// secret 与 Centrifugo 服务配置共享的 HMAC-SHA256 签名密钥。
	secret string
}

// New 根据 Centrifugo 配置构造 realtime.Handler。
func New(cfg config.Centrifuge) *Handler {
	return &Handler{secret: strings.TrimSpace(cfg.TokenHMACSecretKey)}
}

// Register 将令牌签发路由挂载到已受 auth.Require 保护的 /api/mojing 路由组上。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/realtime/token", h.token)
}

// tokenBody 表示客户端可选传入的订阅频道列表请求体（允许为空体）。
type tokenBody struct {
	Channels []string `json:"channels"`
}

// token 为当前登录用户签发 Centrifugo 连接及自动订阅 JWT。
// 处理流程：
//  1. 校验服务端 HMAC 密钥已配置（Fail-Fast 返回内部错误，防止签出空密钥弱签名 Token）；
//  2. 若请求体非空则解析期望订阅的 channels，为空时默认授予该用户全部 4 个标准私有频道；
//  3. 严格校验客户端请求的每个频道都在当前用户的白名单内，防止越权订阅其他用户频道；
//  4. 使用 HS256 签发有效期 15 分钟的 JWT（含 sub、channels、trace_id、iat、exp 声明）并返回。
func (h *Handler) token(c *gin.Context) {
	if h.secret == "" {
		httpx.AppJSON(c, nil, httpx.Internal("REALTIME_TOKEN_SECRET_UNRESOLVED"))
		return
	}
	var body tokenBody
	// 允许小程序发空 POST Body 直接获取全部默认频道，仅在 ContentLength > 0 时解析 JSON。
	if c.Request.ContentLength > 0 {
		if err := c.ShouldBindJSON(&body); err != nil {
			httpx.AppJSON(c, nil, httpx.BindError(err))
			return
		}
	}
	// 从认证中间件上下文提取当前已验证的用户信息。
	user := auth.Current(c)
	// 计算当前用户唯一合法的 4 个私有频道清单。
	allowed := allowedChannels(user.UserID)
	// 去重并裁剪请求频道列表；若未指定则回退到全量允许频道。
	channels := normalizeChannels(body.Channels)
	if len(channels) == 0 {
		channels = allowed
	}
	// 构建 O(1) 查找的白名单集合，逐一校验请求的频道，杜绝水平越权（IDOR）。
	allowedSet := make(map[string]bool, len(allowed))
	for _, ch := range allowed {
		allowedSet[ch] = true
	}
	for _, ch := range channels {
		if !allowedSet[ch] {
			httpx.AppJSON(c, nil, httpx.NotAuthorized("REALTIME_CHANNEL_DENIED"))
			return
		}
	}
	// Centrifugo 连接令牌有效期固定为 15 分钟；过期前小程序需重新调用本接口刷新令牌。
	expiresAt := time.Now().Add(15 * time.Minute)
	token, err := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub":      user.UserID,
		"channels": channels,
		"trace_id": platform.TraceID(c.Request.Context()),
		"iat":      time.Now().Unix(),
		"exp":      expiresAt.Unix(),
	}).SignedString([]byte(h.secret))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"token":      token,
		"user_id":    user.UserID,
		"channels":   channels,
		"expires_at": expiresAt.Format(time.RFC3339Nano),
	}, nil)
}

// allowedChannels 返回单个用户允许订阅的全部 Centrifugo 私有频道列表：
//   - tasks: 异步任务进度与状态变更；
//   - devices: 硬件设备状态与绑定事件；
//   - messages: 硬件语音/对话实时流；
//   - notifications: 系统通知中心。
func allowedChannels(userID string) []string {
	prefix := "user:" + userID + ":"
	return []string{
		prefix + "tasks",
		prefix + "devices",
		prefix + "messages",
		prefix + "notifications",
	}
}

// normalizeChannels 对传入频道名切片执行 TrimSpace、空串过滤和保序去重。
func normalizeChannels(channels []string) []string {
	out := make([]string, 0, len(channels))
	seen := map[string]bool{}
	for _, ch := range channels {
		ch = strings.TrimSpace(ch)
		if ch == "" || seen[ch] {
			continue
		}
		seen[ch] = true
		out = append(out, ch)
	}
	return out
}
