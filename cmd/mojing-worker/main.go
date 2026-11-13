// Command mojing-worker runs the Kafka consumers: the four external-service
// status streams and the hardware dialogue stream. It is a separate process
// from mojing-server so an API deploy does not rebalance the consumer groups.
//
// It reuses HotGo's consumer group names and mq_consumed_messages consumer
// names. Stop HotGo's `queue` process before starting this one on the same
// groups; two members from different processes would split the partitions.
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

func main() {
	logger := platform.NewLogger(os.Stdout)
	slog.SetDefault(logger)
	if err := run(logger); err != nil {
		logger.Error("exit", "err", err)
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	cfg, err := config.LoadWorker()
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	db, err := platform.NewPostgres(ctx, cfg.Postgres)
	if err != nil {
		return err
	}
	defer db.Close()
	prometheus.MustRegister(pgxpoolprometheus.NewCollector(db, map[string]string{"app": "mojing-worker"}))

	kafkaSettings := mq.Settings(cfg.Kafka)
	agentClient := agent.NewClient(cfg.AgentBaseURL, cfg.AgentToken)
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
	newDLQ := func(topic string) (*mq.Writer, error) {
		if shadow {
			return nil, nil
		}
		return newWriter(topic + ".dlq")
	}
	logger.Info("worker mode", "mode", cfg.Mode, "brokers", len(cfg.Kafka.Brokers), "from_earliest", cfg.Kafka.FromEarliest)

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
		group.Go(func() error { return consumer.Run(ctx) })
		group.Go(func() error { worker.ScanStuck(ctx); return nil })
		logger.Info("status consumer started", "topic", spec.Topic, "group", spec.ConsumerGroup, "events", spec.Events,
			"probe", spec.Watch.BaseURL != "", "task_timeout", cfg.TaskTimeout.String())
	}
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
	group.Go(func() error { return serveOps(ctx, logger) })
	return group.Wait()
}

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
			if dlq == nil {
				log.WarnContext(ctx, "shadow: poison record skipped", "partition", m.Partition, "offset", m.Offset, "reason", reason)
				return nil
			}
			log.ErrorContext(ctx, "message sent to dlq", "partition", m.Partition, "offset", m.Offset, "reason", reason)
			return dlq.Write(ctx, mq.DLQMessage(m, reason, time.Now()))
		},
	}, nil
}

func publisher(cfg config.Centrifuge, tries int, logger *slog.Logger) push.Publisher {
	if !cfg.Enabled {
		return &push.LogPublisher{Logger: logger}
	}
	return push.NewHTTPPublisher(cfg.APIURL, cfg.APIKey, cfg.Timeout, tries)
}

// serveOps exposes /metrics and /health for the orchestrator.
func serveOps(ctx context.Context, logger *slog.Logger) error {
	addr := os.Getenv("MOJING_WORKER_ADDR")
	if addr == "" {
		addr = "127.0.0.1:8012"
	}
	mux := http.NewServeMux()
	mux.Handle("/metrics", promhttp.Handler())
	mux.HandleFunc("/health", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	server := &http.Server{Addr: addr, Handler: mux, ReadHeaderTimeout: 5 * time.Second}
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
