package httpx

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/redis/go-redis/v9"
	metrics "github.com/slok/go-http-metrics/metrics/prometheus"
	"github.com/slok/go-http-metrics/middleware"
	ginmetrics "github.com/slok/go-http-metrics/middleware/gin"

	"mojing-backend/internal/config"
)

// Deps 封装初始化 HTTP 引擎与健康检查所需的全部进程级依赖。
type Deps struct {
	Config config.Config
	Logger *slog.Logger
	DB     *pgxpool.Pool
	Redis  *redis.Client
}

// Groups are the mount points feature packages register on.
// Groups 暴露给各业务模块挂载路由的标准路由分组，通过分组隔离认证策略与响应信封约定。
type Groups struct {
	// Agent is /internal/agent/*, guarded by the shared projection secret.
	// Agent 组挂载于 /internal/agent，内置 AgentProjection Bearer Token 中间件，仅供 mojing_agent 内部回调。
	Agent *gin.RouterGroup
	// API is /api/*, the mini program surface. User auth is a middleware the
	// caller adds per group, because a few endpoints (login) are public.
	// API 组挂载于 /api，供业务层按需派生 public（如登录）或受保护（挂 authn.Require）子组。
	API *gin.RouterGroup
}

// httpMetrics is shared by every engine in the process: the recorder
// registers its collectors once on the default registry.
// httpMetrics 为包级单例 Prometheus HTTP 指标记录器（prefix="mojing"），
// 避免单元测试多次调用 NewEngine 时向默认 Prometheus Registry 重复注册同名指标引发 panic。
var httpMetrics = middleware.New(middleware.Config{
	Recorder:     metrics.NewRecorder(metrics.Config{Prefix: "mojing"}),
	IgnoredPaths: []string{"/health", "/healthz", "/readyz", "/metrics"},
})

func trustedProxyCIDRs() []string {
	if raw := strings.TrimSpace(os.Getenv("MOJING_TRUSTED_PROXIES")); raw != "" {
		parts := strings.Split(raw, ",")
		out := make([]string, 0, len(parts))
		for _, p := range parts {
			if trimmed := strings.TrimSpace(p); trimmed != "" {
				out = append(out, trimmed)
			}
		}
		if len(out) > 0 {
			return out
		}
	}
	return []string{"127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"}
}

// NewEngine applies the shared middleware chain in a fixed order: trace first
// so every later log line has it, recovery before anything that can panic.
// Metrics are labelled with the route template, never the raw path.
// NewEngine 创建并配置 Gin 引擎与标准中间件流水线，同时注册 /health、/healthz、/readyz、/metrics 以及 Agent/API 两大路由组：
//   - ContextWithFallback=true：使 gin.Context 兼容标准 context.Context 值/取消信号检索；
//   - SetTrustedProxies(trustedProxyCIDRs())：信任显式配置或内网代理 CIDR；
//   - 中间件顺序：Trace -> CustomRecovery -> Prometheus Metrics（按路由模板聚合防高基数爆炸）-> AccessLog -> CORS -> Timeout。
func NewEngine(d Deps) (*gin.Engine, Groups) {
	engine := gin.New()
	engine.ContextWithFallback = true
	if err := engine.SetTrustedProxies(trustedProxyCIDRs()); err != nil && d.Logger != nil {
		d.Logger.Warn("httpx.trusted_proxies_invalid", "err", err)
	}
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
	engine.GET("/healthz", liveness())
	engine.GET("/readyz", health(d))
	engine.GET("/health", health(d))
	engine.GET("/metrics", gin.WrapH(promhttp.Handler()))
	return engine, Groups{
		Agent: engine.Group("/internal/agent", AgentProjection(d.Config.Auth.AgentProjectionToken, AgentJSON)),
		API:   engine.Group("/api"),
	}
}

func liveness() gin.HandlerFunc {
	return func(c *gin.Context) {
		JSON(c, gin.H{"status": "alive"}, nil)
	}
}

// health 构造深度就绪探针（Readiness）处理器：依次探活 Postgres 与 Redis，
// 任一依赖不可达时通过 Unavailable(...) 返回 HTTP 503，方便 K8s/负载均衡及时摘除故障实例。
func health(d Deps) gin.HandlerFunc {
	return func(c *gin.Context) {
		ctx, cancel := context.WithTimeout(c.Request.Context(), 3*time.Second)
		defer cancel()
		pgState := "not_configured"
		if d.DB != nil {
			if err := d.DB.Ping(ctx); err != nil {
				JSON(c, nil, Unavailable("POSTGRES_UNAVAILABLE"))
				return
			}
			pgState = "up"
		}
		redisState := "not_configured"
		if d.Redis != nil {
			if err := d.Redis.Ping(ctx).Err(); err != nil {
				JSON(c, nil, Unavailable("REDIS_UNAVAILABLE"))
				return
			}
			redisState = "up"
		}
		JSON(c, gin.H{"postgres": pgState, "redis": redisState}, nil)
	}
}
