// Command mojing-server is mojing-backend's HTTP process: mini program, agent
// callbacks, and later the device MQTT subscriber. Schema changes
// run as cmd/mojing-migrate, and Kafka consumption runs as cmd/mojing-worker so a
// deploy of the API cannot rebalance consumers.
//
// 【架构定位】
// mojing-server 是 3 端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror/硬件魔镜）中的
// 核心在线 HTTP 网关与业务服务进程：
// 1. 对小程序暴露 `/api/mojing/*`（含认证、设备、任务、测肤、聊天 SSE、Centrifugo 实时推送代理等）；
// 2. 对 mojing_agent 暴露受共享密钥保护的 `/internal/agent/*`（设备状态查询、聊天回调与投影）；
// 3. 对内部设施暴露 `/internal/*`（硬件对话、License/RTC 凭证）及公网回调（Volc RTC、Agent Forward）；
// 4. 在后台协程中挂载设备 MQTT 订阅器（devices.StartMQTTSubscriber），与 HTTP 服务共同优雅停机。
package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
	_ "time/tzdata" // MOJING_TIME_ZONE must load on images without /usr/share/zoneinfo（将时区数据库内嵌进二进制，避免精简容器缺少 tzdata 报错）

	"github.com/IBM/pgxpoolprometheus"
	"github.com/gin-gonic/gin"
	"github.com/prometheus/client_golang/prometheus"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/agentforward"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/behavior"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/chat"
	"mojing-backend/internal/config"
	"mojing-backend/internal/deepreport"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/license"
	"mojing-backend/internal/media"
	"mojing-backend/internal/personaldocs"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
	"mojing-backend/internal/ratelimit"
	"mojing-backend/internal/realtime"
	"mojing-backend/internal/rtc"
	"mojing-backend/internal/skinanalysis"
	"mojing-backend/internal/skincarecabinet"
	"mojing-backend/internal/skindiary"
	"mojing-backend/internal/skinphoto"
	"mojing-backend/internal/tasks"
	"mojing-backend/internal/upstream"
	"mojing-backend/internal/vendor"
	"mojing-backend/internal/volcrtc"
)

// main 初始化结构化 JSON 日志器并将其设为 slog 全局默认日志器，随后启动 HTTP 服务生命周期。
// 若 run 返回非预期错误，记录错误日志并以退出码 1 终止进程。
func main() {
	logger := platform.NewLogger(os.Stdout)
	slog.SetDefault(logger)
	if err := run(logger); err != nil {
		logger.Error("exit", "err", err)
		os.Exit(1)
	}
}

// run 完成整个 mojing-server 的依赖装配（Composition Root）、路由注册、后台 MQTT 启动与优雅停机编排。
// 参数：
//   - logger: 已绑定 trace_id 上下文提取能力的结构化 JSON 日志器。
//
// 返回：
//   - error: 配置校验失败、DB/Redis 初始化失败或 HTTP 服务异常退出时返回错误；收到 SIGINT/SIGTERM 正常关闭则返回 nil（或 server.Shutdown 的错误）。
func run(logger *slog.Logger) error {
	// 1. 加载 YAML 与环境变量覆盖配置并校验必填项。
	cfg, err := config.Load()
	if err != nil {
		return err
	}
	// 默认将 Gin 设为 ReleaseMode，避免生产日志输出大量调试路由信息；本地可通过 GIN_MODE=debug 覆盖。
	if os.Getenv("GIN_MODE") == "" {
		gin.SetMode(gin.ReleaseMode)
	}
	// 监听 SIGINT（Ctrl+C）与 SIGTERM（K8s Pod 终止信号），触发时取消根 ctx 驱动服务优雅下线。
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	// 2. 初始化基础设施连接池（Postgres + Redis）与监控指标采集。
	db, err := platform.NewPostgres(ctx, cfg.Postgres)
	if err != nil {
		return err
	}
	defer db.Close()
	// 将 pgxpool 连接池状态（活跃/空闲连接数、等待耗时等）注册到 Prometheus 默认指标集。
	prometheus.MustRegister(pgxpoolprometheus.NewCollector(db, map[string]string{"app": "mojing-server"}))
	rdb, err := platform.NewRedis(ctx, cfg.Redis)
	if err != nil {
		return err
	}
	defer func() { _ = rdb.Close() }()

	// 基于 Postgres DSN 派生隔离的 Redis Key 命名空间前缀（例如区分共享同 Redis 的不同库/测试环境）。
	ns := cache.NamespaceFromDSN(cfg.Postgres.URL)
	cacheStore := cache.New(rdb, ns)
	rateLimiter := ratelimit.New(rdb, "mojing:rl:"+ns)

	// 3. 构建 Gin 引擎与基础中间件链（Trace -> Recovery -> Metrics -> AccessLog -> CORS -> Timeout），
	// 返回的 groups 包含受 AgentProjection 保护的 Agent 组（/internal/agent）与 API 组（/api）。
	engine, groups := httpx.NewEngine(httpx.Deps{Config: cfg, Logger: logger, DB: db, Redis: rdb})

	// 4. 装配核心业务模块（设备、License、RTC、内部路由与 Agent 路由）。
	devices := device.NewHandler(db).WithCache(cacheStore)
	licenses := license.New(db, devices)
	rtcHandler := rtc.New(db, devices)
	// 注册供内部服务/虚拟镜调用的 /internal/* 接口，通过闭包适配器解耦 device 与 license/rtc 包。
	devices.RegisterInternal(engine, device.InternalDeps{
		LicenseCredential: func(c *gin.Context, deviceID, provider string) (any, error) {
			return licenses.LicenseCredential(c.Request.Context(), deviceID, provider)
		},
		LicenseActivate: func(c *gin.Context, deviceID, provider string, req map[string]any) (any, error) {
			return licenses.ActivateLicense(c.Request.Context(), deviceID, provider, req)
		},
		RTCCredential: func(c *gin.Context, req map[string]any, meta device.RequestMeta) (any, error) {
			return rtcHandler.GetCredential(c.Request.Context(), req, meta)
		},
	})
	groups.Agent.POST("/device-status", devices.Status)
	devices.RegisterAgent(groups.Agent)

	// 5. 装配实时推送客户端（Centrifugo）；未启用时降级为仅记录日志的 LogPublisher。
	var publisher push.Publisher = &push.LogPublisher{Logger: logger}
	if cfg.Centrifuge.Enabled {
		publisher = push.NewHTTPPublisher(cfg.Centrifuge.APIURL, cfg.Centrifuge.APIKey, cfg.Centrifuge.Timeout, 2)
	}
	if cfg.AgentBaseURL == "" {
		logger.Warn("mojing.agent.baseUrl is empty: task retry/cancel will answer TASK_ACTION_AUTH_UNCONFIGURED")
	}

	// 6. 装配媒体服务与认证模块，划分公开路由（public）与需登录态路由（app / authedAPI）。
	mediaHandler := media.NewHandler(db, cfg)
	// 通过 capturePreparerAdapter 将 mediaHandler 的硬件抓拍预签名上传能力注入设备模块。
	devices.WithCapturePreparer(&capturePreparerAdapter{media: mediaHandler})
	agentClient := agent.NewClient(cfg.AgentBaseURL, cfg.Auth.AgentProjectionToken)
	authn := auth.NewAuthenticator(db, cfg.Auth, mediaHandler).
		WithInfra(cacheStore, rateLimiter).
		WithAgentWiper(agentClient)
	// /api/mojing 公开接口组：挂载 120 req/min 滑动窗口限流中间件，防止登录/验证码接口被暴力刷取。
	public := groups.API.Group("/mojing", ratelimit.Middleware(rateLimiter, "auth_public", 120, time.Minute, nil))
	authn.RegisterPublic(public)
	// /api/mojing 受保护接口组：要求携带有效用户凭证，失败时按 httpx.AppJSON 格式返回 61（未授权）。
	app := groups.API.Group("/mojing", authn.Require(httpx.AppJSON))
	authn.RegisterProtected(app)
	devices.RegisterApp(app)
	licenses.Register(app)
	fw := firmware.New(db, devices, cfg)
	fw.Register(app)
	fw.RegisterPublic(engine)
	// /api 根路径下的受保护组（例如行为埋点、Journey 接口）。
	authedAPI := groups.API.Group("", authn.Require(httpx.AppJSON))
	behavior.Register(authedAPI, behavior.NewService(db))
	taskSvc := tasks.New(db, agentClient,
		publisher, cfg.Location, logger)
	taskSvc.Register(app)
	taskSvc.RegisterJourney(authedAPI)
	taskSvc.RegisterAgent(groups.Agent)

	// 7. 装配外部内容/算法上游代理（测肤、肌肤日记、深度报告、护肤品库、拍照处理等）。
	ext := cfg.External
	processor := upstream.New("skin_processor", "SKIN_PROCESSOR", ext.SkinProcessor.BaseURL, ext.SkinProcessor.Timeout, logger)
	skinanalysis.New(processor).WithStore(db).Register(app)
	skindiary.New(upstream.New("skin_diary", "SKIN_DIARY", ext.SkinDiary.BaseURL, ext.SkinDiary.Timeout, logger), media.NewStable(db)).WithStore(db).Register(app)
	deepreport.New(
		upstream.New("deep_research", "DEEP_RESEARCH", ext.DeepResearch.BaseURL, ext.DeepResearch.Timeout, logger),
		processor, media.NewStable(db), cfg.AgentBaseURL, logger,
	).WithInternalToken(cfg.Auth.AgentProjectionToken).WithStore(db).Register(app)
	skincarecabinet.NewWithRecognizeBase(
		upstream.New("skin_vault", "SKIN_VAULT", ext.SkinVault.BaseURL, ext.SkinVault.Timeout, logger),
		upstream.New("skin_diary", "SKIN_DIARY", ext.SkinDiary.BaseURL, ext.SkinDiary.Timeout, logger),
		cfg.Location, ext.SkinVault.BaseURL,
	).WithStore(db).WithCache(cacheStore).WithAgentBase(cfg.AgentBaseURL).WithAgentAuth(cfg.Auth.AgentProjectionToken).Register(app)
	mediaHandler.Register(app)
	mediaHandler.RegisterPublic(engine)
	personaldocs.New(cfg.AgentBaseURL).WithInternalToken(cfg.Auth.AgentProjectionToken).Register(app)

	// 8. 注册实时通信代理、公网回调（AgentForward/VolcRTC/Vendor）及聊天 SSE 模块。
	realtime.New(cfg.Centrifuge).Register(app)
	realtime.RegisterWebSocketProxy(engine, cfg.Centrifuge)
	forwardRoutes := engine.Group("", ratelimit.Middleware(rateLimiter, "agent_forward", 120, time.Minute, nil))
	agentforward.New(cfg).WithDevices(devices).Register(forwardRoutes, cfg.Public.AgentForwardPath)
	volcrtc.New(db, cfg).Register(engine, cfg.Public.VolcCallbackPath)
	vendor.New(db, fw, devices, cfg).Register(engine)
	skinphoto.New(upstream.New("skin_photo_processor", "SKIN_PHOTO", ext.SkinPhotoProcessor.BaseURL, ext.SkinPhotoProcessor.Timeout, logger)).Register(app)
	// 聊天模块对 mojing_agent Ingress 使用长达 10 分钟的流式超时，以承载多轮推理/工具调用 SSE 输出。
	chatHandler := chat.New(db, devices, mediaHandler, agent.NewIngressClient(cfg.AgentBaseURL, 10*time.Minute).WithInternalToken(cfg.Auth.AgentProjectionToken), publisher, logger)
	chatHandler.Register(app)
	chatHandler.RegisterAgent(groups.Agent)
	engine.POST("/internal/hardware-dialogues", chatHandler.DeviceHardwareDialogue)

	// 9. 配置标准库 http.Server 防慢速攻击与长连接参数：
	// - ReadHeaderTimeout: 5s 防止 Slowloris 请求头慢速攻击耗尽连接。
	// - ReadTimeout: 15s 限制读取完整请求体的最大耗时。
	// - WriteTimeout: 11m 专门放大以覆盖最长约 10 分钟的聊天 SSE 流式响应，避免流未结束被服务端强行切断。
	// - IdleTimeout: 60s 复用 Keep-Alive 空闲连接超时时间。
	server := &http.Server{
		Addr:              cfg.HTTP.Addr,
		Handler:           engine,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		// Chat SSE can stream for up to the agent ingress timeout (~10m).
		WriteTimeout: 11 * time.Minute,
		IdleTimeout:  60 * time.Second,
	}

	// 10. 启动设备 MQTT 订阅后台协程，内置 panic 恢复与 mqttDone 通道通知以便停机等待。
	mqttDone := make(chan struct{})
	go func() {
		defer close(mqttDone)
		defer func() {
			if r := recover(); r != nil {
				logger.Error("device.mqtt.subscriber.panic", "panic", r)
			}
		}()
		if subErr := devices.StartMQTTSubscriber(ctx); subErr != nil {
			logger.Warn("device.mqtt.subscriber", "err", subErr)
		}
	}()

	// 11. 异步启动 HTTP 监听，并通过 select 同时等待服务异常退出或 OS 停机信号。
	errCh := make(chan error, 1)
	go func() {
		logger.Info("listen", "addr", cfg.HTTP.Addr)
		errCh <- server.ListenAndServe()
	}()
	select {
	case err := <-errCh:
		// 若尚未收到信号即退出（如端口被占用），非 ErrServerClosed 时直接返回错误。
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	case <-ctx.Done():
	}

	// 12. 收到停机信号后执行优雅关闭：
	// 给在途 HTTP 请求留出 10 秒排空窗口（server.Shutdown），并最多额外等待 1 秒让 MQTT 订阅协程收尾。
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	logger.Info("shutdown")
	shutdownErr := server.Shutdown(shutdownCtx)
	select {
	case <-mqttDone:
	case <-time.After(10 * time.Second):
	}
	return shutdownErr
}

// capturePreparerAdapter 是 device.CapturePreparer 接口的适配器，
// 将 device 包的硬件抓拍上传编排请求桥接到 media.Handler 的实际实现，避免两包产生循环依赖。
type capturePreparerAdapter struct {
	media *media.Handler
}

// UploadConfigured 报告对象存储上传通道是否已配置就绪。
func (a *capturePreparerAdapter) UploadConfigured() bool {
	return a.media != nil && a.media.UploadConfigured()
}

// PrepareCaptureUpload 为指定设备抓拍指令生成资产记录与预签名上传计划。
func (a *capturePreparerAdapter) PrepareCaptureUpload(ctx context.Context, userID, deviceID, commandUUID, commandID string) (*device.CaptureUploadPlan, error) {
	prep, err := a.media.PrepareHardwareCapture(ctx, userID, deviceID, commandUUID, commandID)
	if err != nil {
		return nil, err
	}
	return &device.CaptureUploadPlan{
		AssetID:      prep.AssetID,
		ObjectKey:    prep.ObjectKey,
		UploadURL:    prep.UploadURL,
		UploadMethod: prep.UploadMethod,
		ContentType:  prep.ContentType,
	}, nil
}

// PresignCapturePut 根据对象键与 MIME 类型重新生成单次 PUT 预签名直传 URL。
func (a *capturePreparerAdapter) PresignCapturePut(objectKey, contentType string) (string, error) {
	return a.media.PresignCapturePut(objectKey, contentType)
}

// MarkCaptureUploaded 在硬件或固件确认上传完成后回写媒体资产大小与已上传状态。
func (a *capturePreparerAdapter) MarkCaptureUploaded(ctx context.Context, commandUUID, assetID string, byteSize int64) error {
	return a.media.MarkCaptureUploaded(ctx, commandUUID, assetID, byteSize)
}
