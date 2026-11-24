// Command mojing-worker runs the Kafka consumers: the four external-service
// status streams and the hardware dialogue stream. It is a separate process
// from mojing-server so an API deploy does not rebalance the consumer groups.
//
// It reuses HotGo's consumer group names and mq_consumed_messages consumer
// names. Stop HotGo's `queue` process before starting this one on the same
// groups; two members from different processes would split the partitions.
//
// 【架构定位】
// mojing-worker 是异步事件消费与后台任务状态机驱动进程：
//  1. 消费外部算法/内容服务（SkinAnalysis / SkinVault / DeepResearch / SkinDiary）回传的 4 条状态流，
//     更新任务状态、检测卡死任务（ScanStuck）、通知 mojing_agent 并通过 Centrifugo 实时推送给小程序；
//  2. 消费硬件魔镜对话流（HardwareDialogue），关联设备归属并广播给小程序端；
//  3. 支持 Primary（主消费）与 Shadow（只读影子旁路）双运行模式，支持死信队列（DLQ）与 `/metrics`、`/health` 运维端点。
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

	"github.com/IBM/pgxpoolprometheus"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/segmentio/kafka-go"
	"golang.org/x/sync/errgroup"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/config"
	"mojing-backend/internal/dialogue"
	"mojing-backend/internal/mq"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
	"mojing-backend/internal/status"
)

// main 初始化 JSON 结构化日志器并设为全局默认，随后运行 worker 主流程；出错则以退出码 1 退出。
func main() {
	logger := platform.NewLogger(os.Stdout)
	slog.SetDefault(logger)
	if err := run(logger); err != nil {
		logger.Error("exit", "err", err)
		os.Exit(1)
	}
}

// run 加载 Worker 配置，初始化 Postgres、Kafka 生产者/消费者、errgroup 并发编排及运维 HTTP 服务。
// 参数：
//   - logger: 结构化 JSON 日志器。
//
// 返回：
//   - error: 初始化失败或任一消费者协程返回非优雅退出错误时返回。
func run(logger *slog.Logger) error {
	// 1. 加载 Worker 专属配置（含 Kafka Broker、各消费流定义、ModePrimary/ModeShadow 与环境变量覆盖）。
	cfg, err := config.LoadWorker()
	if err != nil {
		return err
	}
	// 监听 SIGINT / SIGTERM 以实现消费者优雅退出（停止拉取并提交在途 Offset）。
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	// 2. 初始化共享 Postgres 连接池并注册 Prometheus 连接池指标。
	db, err := platform.NewPostgres(ctx, cfg.Postgres)
	if err != nil {
		return err
	}
	defer db.Close()
	prometheus.MustRegister(pgxpoolprometheus.NewCollector(db, map[string]string{"app": "mojing-worker"}))

	// 3. 构造 Kafka 公共连接配置（TLS/SASL/起始偏移量）及 Agent 回调客户端。
	kafkaSettings := mq.Settings(cfg.Kafka)
	agentClient := agent.NewClient(cfg.AgentBaseURL, cfg.AgentToken)
	// 记录所有创建的 Kafka Writer，进程退出时统一关闭以刷新缓冲并释放连接。
	var writers []*mq.Writer
	defer func() {
		for _, w := range writers {
			_ = w.Close()
		}
	}()
	newWriter := func(topic string) (*mq.Writer, error) {
		w, err := mq.NewWriter(kafkaSettings, topic)
		if err == nil {
			writers = append(writers, w)
		}
		return w, err
	}

	shadow := cfg.Shadow()
	// newDLQ returns nil in shadow mode: a poison record is logged and its
	// offset committed in the shadow group only, nothing is written back.
	// 在 Shadow（影子）模式下不向真实 *.dlq Topic 写入死信，防止污染线上环境的死信队列。
	newDLQ := func(topic string) (*mq.Writer, error) {
		if shadow {
			return nil, nil
		}
		return newWriter(topic + ".dlq")
	}
	logger.Info("worker mode", "mode", cfg.Mode, "brokers", len(cfg.Kafka.Brokers), "from_earliest", cfg.Kafka.FromEarliest)

	// 4. 使用 errgroup 管理所有消费者协程、卡死扫描协程和运维服务协程的生命周期：
	// 任一返回 error 的协程退出时，errgroup 会取消派生的 ctx，触发所有其他协程协同优雅退出。
	group, ctx := errgroup.WithContext(ctx)
	for _, spec := range cfg.Consumers {
		dlq, err := newDLQ(spec.Topic)
		if err != nil {
			return err
		}
		deps := status.Deps{
			Store: &status.Store{
				DB:            db,
				ConsumerName:  spec.ConsumerName,
				ConsumerGroup: spec.ConsumerGroup,
				ServiceDomain: spec.ServiceDomain,
				TaskType:      spec.TaskType,
				DisplayName:   spec.DisplayName,
			},
			Publisher:   publisher(cfg.Centrifuge, spec.PublishTries, logger),
			Logger:      logger,
			TaskTimeout: cfg.TaskTimeout,
			Shadow:      shadow,
		}
		// 仅 Primary 模式允许回写 Agent 回调与原 Topic（如重试/补偿消息）；Shadow 模式保持完全只读副作用。
		if !shadow {
			deps.Agent = agentClient
			if deps.Producer, err = newWriter(spec.Topic); err != nil {
				return err
			}
		}
		worker := status.NewWorker(spec, deps)
		consumer, err := newConsumer(kafkaSettings, spec.ConsumerGroup, spec.Topic, worker.Handle, dlq, logger)
		if err != nil {
			return err
		}
		// 启动 Kafka 消息主消费循环。
		group.Go(func() error { return consumer.Run(ctx) })
		// 启动定时卡死任务巡检（ScanStuck 内部吞掉瞬时错误并按 ctx 退出，因此直接返回 nil 避免拖垮整组）。
		group.Go(func() error { worker.ScanStuck(ctx); return nil })
		logger.Info("status consumer started", "topic", spec.Topic, "group", spec.ConsumerGroup, "events", spec.Events,
			"probe", spec.Watch.BaseURL != "", "task_timeout", cfg.TaskTimeout.String())
	}
	// 5. 若配置了硬件对话 Topic，则挂载硬件对话流消费者。
	if hd := cfg.HardwareDialogue; hd.Topic != "" {
		dlq, err := newDLQ(hd.Topic)
		if err != nil {
			return err
		}
		worker := &dialogue.Worker{
			Owners:    dialogue.PostgresOwners{DB: db},
			Publisher: publisher(cfg.Centrifuge, hd.PublishTries, logger),
			Logger:    logger.With("consumer", "hardware_dialogue", "topic", hd.Topic),
		}
		consumer, err := newConsumer(kafkaSettings, hd.ConsumerGroup, hd.Topic, worker.Handle, dlq, logger)
		if err != nil {
			return err
		}
		group.Go(func() error { return consumer.Run(ctx) })
		logger.Info("hardware dialogue consumer started", "topic", hd.Topic, "group", hd.ConsumerGroup)
	}
	// 6. 启动运维 HTTP 服务（/metrics 与 /health）并等待所有协程退出。
	group.Go(func() error { return serveOps(ctx, logger) })
	return group.Wait()
}

// newConsumer 构造带死信（DLQ）回调的 mq.Consumer 实例。
// 参数：
//   - settings: Kafka 连接与 TLS/SASL 配置。
//   - groupID: 消费者组 ID（Shadow 模式下已追加后缀）。
//   - topic: 订阅的 Kafka Topic 名称。
//   - handle: 业务消息处理函数。
//   - dlq: 死信 Topic Writer；为 nil（Shadow 模式）时仅记录告警日志并放行提交 Offset。
//   - logger: 日志器。
func newConsumer(settings mq.Settings, groupID, topic string, handle func(context.Context, kafka.Message) error, dlq *mq.Writer, logger *slog.Logger) (*mq.Consumer, error) {
	readerConfig, err := mq.ReaderConfig(settings, groupID, topic)
	if err != nil {
		return nil, err
	}
	log := logger.With("topic", topic, "group", groupID)
	return &mq.Consumer{
		Config: readerConfig,
		Handle: handle,
		Logger: log,
		DLQ: func(ctx context.Context, m kafka.Message, reason error) error {
			if tid := mq.Header(m, "X-Trace-Id"); tid != "" {
				ctx = platform.WithTraceID(ctx, tid)
			} else if tid := mq.Header(m, "trace_id"); tid != "" {
				ctx = platform.WithTraceID(ctx, tid)
			}
			if dlq == nil {
				log.WarnContext(ctx, "shadow: poison record skipped", "partition", m.Partition, "offset", m.Offset, "reason", reason)
				return nil
			}
			log.ErrorContext(ctx, "message sent to dlq", "partition", m.Partition, "offset", m.Offset, "reason", reason)
			return dlq.Write(ctx, mq.DLQMessage(m, reason, time.Now()))
		},
	}, nil
}

// publisher 根据 Centrifugo 开关构造实时推送器：未启用（含 Shadow 模式强关）时返回仅记日志的 LogPublisher。
func publisher(cfg config.Centrifuge, tries int, logger *slog.Logger) push.Publisher {
	if !cfg.Enabled {
		return &push.LogPublisher{Logger: logger}
	}
	return push.NewHTTPPublisher(cfg.APIURL, cfg.APIKey, cfg.Timeout, tries)
}

// serveOps exposes /metrics and /health for the orchestrator.
// serveOps 启动轻量级运维 HTTP 端点，默认监听 127.0.0.1:8012（可通过 MOJING_WORKER_ADDR 覆盖），
// 供 Prometheus 拉取 /metrics 及编排器（K8s Liveness/Readiness）探测 /health。
func serveOps(ctx context.Context, logger *slog.Logger) error {
	addr := os.Getenv("MOJING_WORKER_ADDR")
	if addr == "" {
		addr = "127.0.0.1:8012"
	}
	mux := http.NewServeMux()
	mux.Handle("/metrics", promhttp.Handler())
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	mux.HandleFunc("/readyz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	mux.HandleFunc("/health", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	// 配置 ReadHeaderTimeout 防慢速连接攻击。
	server := &http.Server{Addr: addr, Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	// 监听外部 ctx 取消信号，给予最多 5 秒完成运维接口的优雅停机。
	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdownCtx)
	}()
	logger.Info("ops listen", "addr", addr)
	if err := server.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}
