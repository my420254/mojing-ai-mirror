package httpx

import (
	"context"
	"crypto/subtle"
	"log/slog"
	"strings"
	"time"

	"github.com/gin-contrib/cors"
	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"mojing-backend/internal/platform"
)

const loggerKey = "httpx.logger"

// Trace reuses the caller's X-Trace-Id (set by the gateway), or generates a
// UUIDv7 like HotGo's request_link.go, and echoes it on the response. The
// header is client-controlled, so it is only reused when it is a short
// token: it goes into every log line.
func Trace(logger *slog.Logger) gin.HandlerFunc {
	return func(c *gin.Context) {
		traceID := strings.TrimSpace(c.GetHeader("X-Trace-Id"))
		if !validTraceID(traceID) {
			if id, err := uuid.NewV7(); err == nil {
				traceID = id.String()
			} else {
				traceID = uuid.NewString()
			}
		}
		c.Request = c.Request.WithContext(platform.WithTraceID(c.Request.Context(), traceID))
		c.Set(loggerKey, logger)
		c.Header("X-Trace-Id", traceID)
		c.Next()
	}
}

func validTraceID(id string) bool {
	if id == "" || len(id) > 64 {
		return false
	}
	for _, r := range id {
		if !(r == '-' || r == '_' || r >= '0' && r <= '9' || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z') {
			return false
		}
	}
	return true
}

// AccessLog writes one line per request after the handler finishes.
func AccessLog() gin.HandlerFunc {
	return func(c *gin.Context) {
		start := time.Now()
		c.Next()
		if c.FullPath() == "/health" {
			return
		}
		loggerFrom(c).InfoContext(c.Request.Context(), "http",
			"method", c.Request.Method,
			"path", c.FullPath(),
			"status", c.Writer.Status(),
			"elapsed_ms", time.Since(start).Milliseconds(),
		)
	}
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

func BearerToken(authorization string) string {
	header := strings.TrimSpace(authorization)
	const prefix = "bearer "
	if len(header) < len(prefix) || !strings.EqualFold(header[:len(prefix)], prefix) {
		return ""
	}
	return strings.TrimSpace(header[len(prefix):])
}

func loggerFrom(c *gin.Context) *slog.Logger {
	if logger, ok := c.Get(loggerKey); ok {
		if l, ok := logger.(*slog.Logger); ok {
			return l
		}
	}
	return slog.Default()
}
