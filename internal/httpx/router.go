package httpx

import (
	"log/slog"
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/redis/go-redis/v9"
	metrics "github.com/slok/go-http-metrics/metrics/prometheus"
	"github.com/slok/go-http-metrics/middleware"
	ginmetrics "github.com/slok/go-http-metrics/middleware/gin"

	"mojing-backend/internal/config"
)

type Deps struct {
	Config config.Config
	Logger *slog.Logger
	DB     *pgxpool.Pool
	Redis  *redis.Client
}

// Groups are the mount points feature packages register on.
type Groups struct {
	// Agent is /internal/agent/*, guarded by the shared projection secret.
	Agent *gin.RouterGroup
	// API is /api/*, the mini program surface. User auth is a middleware the
	// caller adds per group, because a few endpoints (login) are public.
	API *gin.RouterGroup
}

// httpMetrics is shared by every engine in the process: the recorder
// registers its collectors once on the default registry.
var httpMetrics = middleware.New(middleware.Config{
	Recorder:     metrics.NewRecorder(metrics.Config{Prefix: "mojing"}),
	IgnoredPaths: []string{"/health", "/metrics"},
})

// NewEngine applies the shared middleware chain in a fixed order: trace first
// so every later log line has it, recovery before anything that can panic.
// Metrics are labelled with the route template, never the raw path.
func NewEngine(d Deps) (*gin.Engine, Groups) {
	engine := gin.New()
	engine.ContextWithFallback = true
	_ = engine.SetTrustedProxies(nil)
	engine.Use(
		Trace(d.Logger),
		gin.CustomRecovery(func(c *gin.Context, recovered any) {
			loggerFrom(c).ErrorContext(c.Request.Context(), "panic", "path", c.FullPath(), "recovered", recovered)
			c.AbortWithStatus(http.StatusInternalServerError)
		}),
		ginmetrics.Handler("", httpMetrics),
		AccessLog(d.Logger),
		CORS(d.Config.HTTP.CORSOrigins),
		Timeout(d.Config.HTTP.RequestTimeout),
	)
	engine.GET("/health", health(d))
	engine.GET("/metrics", gin.WrapH(promhttp.Handler()))
	return engine, Groups{
		Agent: engine.Group("/internal/agent", AgentProjection(d.Config.Auth.AgentProjectionToken, AgentJSON)),
		API:   engine.Group("/api"),
	}
}

func health(d Deps) gin.HandlerFunc {
	return func(c *gin.Context) {
		ctx := c.Request.Context()
		if err := d.DB.Ping(ctx); err != nil {
			JSON(c, nil, Unavailable("POSTGRES_UNAVAILABLE"))
			return
		}
		if d.Redis != nil {
			if err := d.Redis.Ping(ctx).Err(); err != nil {
				JSON(c, nil, Unavailable("REDIS_UNAVAILABLE"))
				return
			}
		}
		JSON(c, gin.H{"postgres": "up", "redis": "up"}, nil)
	}
}
