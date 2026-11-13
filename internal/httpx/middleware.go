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
	"github.com/google/uuid"
	sloggin "github.com/samber/slog-gin"

	"mojing-backend/internal/platform"
)

const loggerKey = "httpx.logger"

// Trace reuses the caller's X-Trace-Id (the gateway sets one) or generates a
// UUIDv7, echoes it on the response and puts it on the request context, so
// every log line written with that context carries it. The header is client
// controlled and lands in every log line, so it is only reused when it is a
// short printable token.
func Trace(logger *slog.Logger) gin.HandlerFunc {
	assign := requestid.New(
		requestid.WithCustomHeaderStrKey("X-Trace-Id"),
		requestid.WithGenerator(func() string { return uuid.Must(uuid.NewV7()).String() }),
		requestid.WithHandler(func(c *gin.Context, traceID string) {
			c.Request = c.Request.WithContext(platform.WithTraceID(c.Request.Context(), traceID))
			c.Set(loggerKey, logger)
		}),
	)
	return func(c *gin.Context) {
		if validate.Var(c.GetHeader("X-Trace-Id"), "max=64,printascii,excludes= ") != nil {
			c.Request.Header.Del("X-Trace-Id")
		}
		assign(c)
	}
}

// AccessLog writes one line per request; the trace id comes from the context.
func AccessLog(logger *slog.Logger) gin.HandlerFunc {
	return sloggin.NewWithConfig(logger, sloggin.Config{
		DefaultLevel:     slog.LevelInfo,
		ClientErrorLevel: slog.LevelWarn,
		ServerErrorLevel: slog.LevelError,
		Filters:          []sloggin.Filter{sloggin.IgnorePath("/health", "/metrics")},
	})
}

// Timeout bounds every downstream call made with the request context.
func Timeout(limit time.Duration) gin.HandlerFunc {
	return func(c *gin.Context) {
		ctx, cancel := context.WithTimeout(c.Request.Context(), limit)
		defer cancel()
		c.Request = c.Request.WithContext(ctx)
		c.Next()
	}
}

// CORS is only enabled for explicit origins. WeChat mini program requests are
// not subject to browser CORS, so an empty list is the safe default.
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
func AgentProjection(token string, write func(*gin.Context, any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		if err := CheckAgentProjection(c.GetHeader("Authorization"), token); err != nil {
			write(c, nil, err)
			return
		}
		c.Next()
	}
}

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
func BearerToken(authorization string) string {
	scheme, token, ok := strings.Cut(strings.TrimSpace(authorization), " ")
	if !ok || !strings.EqualFold(scheme, "Bearer") {
		return ""
	}
	return strings.TrimSpace(token)
}

func loggerFrom(c *gin.Context) *slog.Logger {
	if logger, ok := c.Get(loggerKey); ok {
		if l, ok := logger.(*slog.Logger); ok {
			return l
		}
	}
	return slog.Default()
}
