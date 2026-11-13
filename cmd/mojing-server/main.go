// Command mojing-server is mojing-backend's HTTP process: mini program, agent
// callbacks, and later the device MQTT subscriber. Schema changes
// run as cmd/mojing-migrate, and Kafka consumption runs as cmd/mojing-worker so a
// deploy of the API cannot rebalance consumers.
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
	_ "time/tzdata" // MOJING_TIME_ZONE must load on images without /usr/share/zoneinfo

	"github.com/IBM/pgxpoolprometheus"
	"github.com/gin-gonic/gin"
	"github.com/prometheus/client_golang/prometheus"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/agentforward"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/behavior"
	"mojing-backend/internal/chat"
	"mojing-backend/internal/config"
	"mojing-backend/internal/deepreport"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/license"
	"mojing-backend/internal/media"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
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

func main() {
	logger := platform.NewLogger(os.Stdout)
	slog.SetDefault(logger)
	if err := run(logger); err != nil {
		logger.Error("exit", "err", err)
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	cfg, err := config.Load()
	if err != nil {
		return err
	}
	if os.Getenv("GIN_MODE") == "" {
		gin.SetMode(gin.ReleaseMode)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	db, err := platform.NewPostgres(ctx, cfg.Postgres)
	if err != nil {
		return err
	}
	defer db.Close()
	prometheus.MustRegister(pgxpoolprometheus.NewCollector(db, map[string]string{"app": "mojing-server"}))
	rdb, err := platform.NewRedis(ctx, cfg.Redis)
	if err != nil {
		return err
	}
	defer func() { _ = rdb.Close() }()

	engine, groups := httpx.NewEngine(httpx.Deps{Config: cfg, Logger: logger, DB: db, Redis: rdb})
	devices := device.NewHandler(db)
	licenses := license.New(db, devices)
	rtcHandler := rtc.New(db, devices)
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

	var publisher push.Publisher = &push.LogPublisher{Logger: logger}
	if cfg.Centrifuge.Enabled {
		publisher = push.NewHTTPPublisher(cfg.Centrifuge.APIURL, cfg.Centrifuge.APIKey, cfg.Centrifuge.Timeout, 2)
	}
	if cfg.AgentBaseURL == "" {
		logger.Warn("mojing.agent.baseUrl is empty: task retry/cancel will answer TASK_ACTION_AUTH_UNCONFIGURED")
	}
	mediaHandler := media.NewHandler(db, cfg)
	authn := auth.NewAuthenticator(db, cfg.Auth, mediaHandler)
	public := groups.API.Group("/mojing")
	authn.RegisterPublic(public)
	app := groups.API.Group("/mojing", authn.Require(httpx.AppJSON))
	authn.RegisterProtected(app)
	devices.RegisterApp(app)
	licenses.Register(app)
	fw := firmware.New(db, devices, cfg)
	fw.Register(app)
	fw.RegisterPublic(engine)
	behavior.Register(groups.API.Group("", authn.Require(httpx.AppJSON)), behavior.NewService(db))
	tasks.New(db, agent.NewClient(cfg.AgentBaseURL, cfg.Auth.AgentProjectionToken),
		publisher, cfg.Location, logger).Register(app)
	ext := cfg.External
	processor := upstream.New("skin_processor", "SKIN_PROCESSOR", ext.SkinProcessor.BaseURL, ext.SkinProcessor.Timeout, logger)
	skinanalysis.New(processor).Register(app)
	skindiary.New(upstream.New("skin_diary", "SKIN_DIARY", ext.SkinDiary.BaseURL, ext.SkinDiary.Timeout, logger), media.NewStable(db)).Register(app)
	deepreport.New(
		upstream.New("deep_research", "DEEP_RESEARCH", ext.DeepResearch.BaseURL, ext.DeepResearch.Timeout, logger),
		processor, media.NewStable(db), cfg.AgentBaseURL, logger,
	).Register(app)
	skincarecabinet.NewWithRecognizeBase(
		upstream.New("skin_vault", "SKIN_VAULT", ext.SkinVault.BaseURL, ext.SkinVault.Timeout, logger),
		upstream.New("skin_diary", "SKIN_DIARY", ext.SkinDiary.BaseURL, ext.SkinDiary.Timeout, logger),
		cfg.Location, ext.SkinVault.BaseURL,
	).Register(app)
	mediaHandler.Register(app)
	mediaHandler.RegisterPublic(engine)
	realtime.New(cfg.Centrifuge).Register(app)
	realtime.RegisterWebSocketProxy(engine, cfg.Centrifuge)
	agentforward.New(cfg).Register(engine, cfg.Public.AgentForwardPath)
	volcrtc.New(db, cfg).Register(engine, cfg.Public.VolcCallbackPath)
	vendor.New(db, fw, devices, cfg).Register(engine)
	skinphoto.New(upstream.New("skin_photo_processor", "SKIN_PHOTO", ext.SkinPhotoProcessor.BaseURL, ext.SkinPhotoProcessor.Timeout, logger)).Register(app)
	chatHandler := chat.New(db, devices, mediaHandler, agent.NewIngressClient(cfg.AgentBaseURL, 10*time.Minute), publisher, logger)
	chatHandler.Register(app)
	chatHandler.RegisterAgent(groups.Agent)
	engine.POST("/internal/hardware-dialogues", chatHandler.DeviceHardwareDialogue)

	server := &http.Server{
		Addr:              cfg.HTTP.Addr,
		Handler:           engine,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		// Chat SSE can stream for up to the agent ingress timeout (~10m).
		WriteTimeout: 11 * time.Minute,
		IdleTimeout:  60 * time.Second,
	}
	errCh := make(chan error, 1)
	go func() {
		logger.Info("listen", "addr", cfg.HTTP.Addr)
		errCh <- server.ListenAndServe()
	}()
	select {
	case err := <-errCh:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	case <-ctx.Done():
	}
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	logger.Info("shutdown")
	return server.Shutdown(shutdownCtx)
}
