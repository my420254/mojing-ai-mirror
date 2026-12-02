package httpx

import (
	"context"
	"crypto/subtle"
	"log/slog"
	"strings"
	"time"

	"github.com/gin-contrib/cors"
	"github.com/gin-contrib/requestid"
	"github.com/gin-gonic/gin"
	sloggin "github.com/samber/slog-gin"

	"mojing-backend/internal/platform"
)

// loggerKey 是保存在 gin.Context 中用于向下游传递 *slog.Logger 的上下文键名。
const loggerKey = "httpx.logger"

// Trace 注入请求级全链路唯一权威追踪中间件：
// 1. 公网入口（非 /internal/ 路由）一律丢弃外网传入的任何 X-Trace-Id，强制由网关生成全新 UUIDv7，杜绝客户端伪造或重复 ID 造成 Langfuse 串线；
// 2. 内网受信任回调路由（/internal/）仅在 X-Trace-Id 合法（<=64 可打印 ASCII 且无空格）时复用以串联同一轮回调，否则同样重建 UUIDv7；
// 3. 将权威 traceID 绑定至 c.Request.Context() 并回写响应头 X-Trace-Id。
func Trace(logger *slog.Logger) gin.HandlerFunc {
	assign := requestid.New(
		requestid.WithCustomHeaderStrKey("X-Trace-Id"),
		requestid.WithGenerator(platform.NewUUIDv7),
		requestid.WithHandler(func(c *gin.Context, traceID string) {
			c.Request.Header.Set("X-Trace-Id", traceID)
			c.Request = c.Request.WithContext(platform.WithTraceID(c.Request.Context(), traceID))
			c.Set(loggerKey, logger)
		}),
	)
	return func(c *gin.Context) {
		if !strings.HasPrefix(c.Request.URL.Path, "/internal/") ||
			validate.Var(c.GetHeader("X-Trace-Id"), "max=64,printascii,excludes= ") != nil {
			c.Request.Header.Del("X-Trace-Id")
		}
		assign(c)
	}
}

// AccessLog writes one line per request; the trace id comes from the context.
// AccessLog 使用 slog-gin 按 HTTP 状态码分级输出访问日志（2xx/3xx->Info，4xx->Warn，5xx->Error），
// 并过滤高频探活路由 /health 与 /metrics 避免刷屏。
func AccessLog(logger *slog.Logger) gin.HandlerFunc {
	return sloggin.NewWithConfig(logger, sloggin.Config{
		DefaultLevel:     slog.LevelInfo,
		ClientErrorLevel: slog.LevelWarn,
		ServerErrorLevel: slog.LevelError,
		Filters:          []sloggin.Filter{sloggin.IgnorePath("/health", "/metrics")},
	})
}

// Timeout bounds every short-lived HTTP request context, while exempting
// WebSocket upgrades and long-lived SSE streaming endpoints.
// Timeout 为普通短请求设置 context.WithTimeout 截止时间，防止慢 SQL/慢上游长时间挂起 Goroutine；
// 对 WebSocket 升级请求以及流式长连接（如聊天 SSE、Agent 转发/接入）自动放行豁免。
func Timeout(limit time.Duration) gin.HandlerFunc {
	return func(c *gin.Context) {
		if limit <= 0 || isLongLivedRequest(c) {
			c.Next()
			return
		}
		ctx, cancel := context.WithTimeout(c.Request.Context(), limit)
		defer cancel()
		c.Request = c.Request.WithContext(ctx)
		c.Next()
	}
}

// isLongLivedRequest 判断当前请求是否属于长连接或流式响应端点，若是则豁免全局短请求超时限制。
func isLongLivedRequest(c *gin.Context) bool {
	if c == nil || c.Request == nil {
		return false
	}
	// WebSocket 握手升级请求（包含 Gin 检测或标准 Upgrade: websocket 请求头）。
	if c.IsWebsocket() || strings.EqualFold(c.GetHeader("Upgrade"), "websocket") {
		return true
	}
	path := c.Request.URL.Path
	// Centrifugo WebSocket 代理及 Agent 流式转发/接入前缀。
	if path == "/connection/websocket" || strings.HasPrefix(path, "/agent/forward") || strings.HasPrefix(path, "/agent/ingress") {
		return true
	}
	// 媒体上传（TOS 跨公网上传大图）、个人皮肤档案上传、护肤柜图片识别与深度报告再生豁免 10s 短超时。
	if path == "/api/mojing/media/assets/upload" ||
		path == "/api/mojing/personal-docs/upload" ||
		path == "/api/mojing/skincare-cabinet/recognize" ||
		(strings.HasPrefix(path, "/api/mojing/deep-reports/") && strings.HasSuffix(path, "/regenerate")) {
		return true
	}
	// 小程序发起 AI 对话 SSE 流式发送接口。
	return strings.HasPrefix(path, "/api/mojing/chat/sessions/") && strings.HasSuffix(path, "/send")
}

// CORS is only enabled for explicit origins. WeChat mini program requests are
// not subject to browser CORS, so an empty list is the safe default.
// CORS 根据显式配置的白名单 origins 启用跨域策略；当列表为空时退化为无操作透传（微信小程序无需浏览器 CORS）。
func CORS(origins []string) gin.HandlerFunc {
	if len(origins) == 0 {
		return func(c *gin.Context) { c.Next() }
	}
	return cors.New(cors.Config{
		AllowOrigins:  origins,
		AllowMethods:  []string{"GET", "POST", "PUT", "DELETE", "OPTIONS"},
		AllowHeaders:  []string{"Authorization", "Content-Type", "X-Trace-Id", "traceparent"},
		ExposeHeaders: []string{"X-Trace-Id"},
		MaxAge:        12 * time.Hour,
	})
}

// AgentProjection guards /internal/agent/*. It is the same shared secret and
// error codes as HotGo's auth.AuthenticateAgentProjection.
// AgentProjection 是挂载在 /internal/agent/* 路由组上的共享密钥鉴权中间件：
// 校验失败时调用传入的 write 回调（通常为 AgentJSON 或 AppJSON）按对应协议格式中止请求。
func AgentProjection(token string, write func(*gin.Context, any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		if err := CheckAgentProjection(c.GetHeader("Authorization"), token); err != nil {
			write(c, nil, err)
			return
		}
		c.Next()
	}
}

// CheckAgentProjection 使用常量时间比对（subtle.ConstantTimeCompare）校验 Authorization Bearer Token，
// 防止通过响应时间差实施侧信道时序攻击（Timing Attack）。
func CheckAgentProjection(authorization, expected string) error {
	if expected == "" {
		return Internal("AGENT_MESSAGE_AUTH_UNCONFIGURED")
	}
	if subtle.ConstantTimeCompare([]byte(BearerToken(authorization)), []byte(expected)) != 1 {
		return NotAuthorized("AGENT_MESSAGE_AUTH_INVALID")
	}
	return nil
}

// BearerToken is the credentials of an "Authorization: Bearer <token>"
// header (RFC 6750; the scheme is case-insensitive).
// BearerToken 按 RFC 6750 规范从 Authorization 头中提取 Bearer 令牌，scheme 不区分大小写。
func BearerToken(authorization string) string {
	scheme, token, ok := strings.Cut(strings.TrimSpace(authorization), " ")
	if !ok || !strings.EqualFold(scheme, "Bearer") {
		return ""
	}
	return strings.TrimSpace(token)
}

// loggerFrom 从 gin.Context 提取请求绑定的 *slog.Logger；缺失时回退到 slog.Default()。
func loggerFrom(c *gin.Context) *slog.Logger {
	if logger, ok := c.Get(loggerKey); ok {
		if l, ok := logger.(*slog.Logger); ok {
			return l
		}
	}
	return slog.Default()
}
