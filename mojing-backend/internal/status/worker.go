package status

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"strings"
	"time"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/config"
	"mojing-backend/internal/mq"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

// recorder 抽象状态事件事务持久化接口，便于在单测中注入桩实现。
type recorder interface {
	Record(ctx context.Context, record Record) error
}

// Worker 处理单一外部服务的 Kafka 状态 Topic：校验解析 -> 幂等事务落库 -> Centrifugo 推送 -> 服务宕机探测。
type Worker struct {
	eventPrefix string              // 事件类型前缀（以 "." 结尾，如 "deep_research."）。
	domain      string              // 服务域标识（剥离末尾点号后的前缀）。
	events      map[string]struct{} // 订阅白名单事件集合，空集合表示全量接收。
	recorder    recorder            // 状态记录持久化存储。
	failures    failureStore        // 失败静默计数与重试状态存储。
	publisher   push.Publisher      // Centrifugo 实时推送发布器。
	watch       *watch              // 上游健康探活与超时任务看门狗。
	logger      *slog.Logger        // 带 consumer/topic 上下文的日志器。
}

// Deps 封装构造 Worker 所需的外部依赖与超时/影子运行配置。
type Deps struct {
	Store     *Store
	Publisher push.Publisher
	Logger    *slog.Logger
	// Producer 用于在任务超时或上游探活失败时回写失败事件到对应服务 Topic；Agent 负责静默重试。
	Producer producer
	Agent    TaskAgent
	// TaskTimeout 限制任务停留在 requested/accepted/progress 的最长耗时，超时后触发失败收敛。0 表示默认 1 小时。
	TaskTimeout time.Duration
	// Shadow 为 true 时开启影子只读投影模式：仅写库不主动触发重试、取消、超时写回或探活，Producer/Agent 可为空。
	Shadow bool
}

// NewWorker 根据配置 spec 与依赖 deps 初始化单个领域的状态消费者 Worker。
func NewWorker(spec config.StatusConsumer, deps Deps) *Worker {
	w := &Worker{
		eventPrefix: spec.EventPrefix,
		// 实时推送负载中的 service_domain 与事件前缀保持一致（例如护肤柜为 skincare_cabinet 而非 DB 中的 skinvault），兼容历史前端协议。
		domain:    strings.TrimSuffix(spec.EventPrefix, "."),
		events:    map[string]struct{}{},
		recorder:  deps.Store,
		failures:  deps.Store,
		publisher: deps.Publisher,
		logger:    deps.Logger.With("consumer", spec.ConsumerName, "topic", spec.Topic),
	}
	for _, event := range spec.Events {
		if event = strings.TrimSpace(event); event == "" {
			continue
		}
		if !strings.Contains(event, ".") {
			event = spec.EventPrefix + event
		}
		w.events[event] = struct{}{}
	}
	w.watch = &watch{
		producer:        deps.Producer,
		agent:           deps.Agent,
		client:          platform.NewHTTPClient(spec.Watch.Timeout),
		requestedEvent:  spec.EventPrefix + "requested",
		failedEvent:     spec.EventPrefix + "failed",
		unavailableCode: spec.Watch.UnavailableCode,
		userMessage:     spec.Watch.UserMessage,
		stuckAfter:      deps.TaskTimeout,
		notReadyBackoff: []time.Duration{time.Second, 2 * time.Second},
		passive:         deps.Shadow,
	}
	if w.watch.stuckAfter <= 0 {
		w.watch.stuckAfter = time.Hour
	}
	if base := strings.TrimRight(strings.TrimSpace(spec.Watch.BaseURL), "/"); base != "" {
		w.watch.endpoint = base + spec.Watch.ProbeSuffix
	}
	// 强制确保 *.requested 事件在订阅白名单中，以便创建超时扫描所需的初始任务行。
	w.events[w.watch.requestedEvent] = struct{}{}
	return w
}

// Handle 消费单条 Kafka 状态消息。返回 error 会触发框架将该消息投递至 DLQ；返回 nil 则同步提交 offset。
func (w *Worker) Handle(ctx context.Context, message kafka.Message) error {
	eventType, taskID, traceID := meta(message)
	if traceID != "" {
		ctx = platform.WithTraceID(ctx, traceID)
	}
	if strings.TrimSpace(eventType) == "" {
		return fmt.Errorf("event_type header or envelope field is required")
	}
	if len(w.events) > 0 {
		if _, ok := w.events[eventType]; !ok {
			w.logger.DebugContext(ctx, "event ignored", "event_type", eventType, "task_id", taskID)
			return nil
		}
	}
	body := message.Value
	// 非影子模式下收到 failed 事件时，先检查是否命中静默重试次数窗口：若需要静默重试则改写或跳过对外曝光。
	if eventType == w.watch.failedEvent && !w.watch.passive {
		rewritten, skip, err := w.prepareFailure(ctx, body, taskID)
		if err != nil || skip {
			return err
		}
		body = rewritten
	}
	broker := fmt.Sprintf("kafka:%s:%d:%d", message.Topic, message.Partition, message.Offset)
	record, err := ParseRecord(body, w.eventPrefix, broker)
	if err != nil {
		return err
	}
	// 事务写入消费幂等表、任务投影表与终态通知表。
	if err := w.recorder.Record(ctx, record); err != nil {
		return err
	}
	// 落库成功后实时推送客户端；推送失败仅记日志不阻塞 Kafka offset 提交（前端通过 sync_path 补偿）。
	w.publish(ctx, record)
	w.logger.InfoContext(ctx, "status consumed", "partition", message.Partition, "offset", message.Offset,
		"event_type", eventType, "task_id", taskID)
	// 若刚收到 requested 事件，主动探活下游服务是否可用，不可用时快速产出失败通知而非干等 1 小时超时。
	if eventType == w.watch.requestedEvent {
		return w.publishIfServiceDown(ctx, message.Value)
	}
	return nil
}

// publish 通过 Centrifugo 向用户实时频道推送任务变更与终态通知。
// 由于数据库已事务提交且客户端断线重连会通过 sync_path 拉取最新态，推送失败仅打日志而不将有效事件送入 DLQ。
func (w *Worker) publish(ctx context.Context, record Record) {
	if w.publisher == nil {
		return
	}
	at := occurredAt(record)
	err := w.publisher.Publish(ctx, push.NewUserEvent(record.UserID, "tasks", push.Event{
		EventID:    record.MsgID,
		EventType:  "task.changed",
		SourceType: "task",
		SourceID:   record.TaskID,
		TraceID:    record.TraceID,
		OccurredAt: at,
		Data: map[string]any{
			"event_id":         record.MsgID,
			"resource":         "task",
			"action":           record.Status,
			"task_id":          record.TaskID,
			"external_task_id": record.ExternalTaskID,
			"service_domain":   w.domain,
			"status":           record.Status,
			"stage":            record.Stage,
			"progress_percent": record.ProgressPercent,
			"card":             record.Card,
			"error_code":       record.ErrorCode,
			"sync_path":        "/api/mojing/tasks/" + record.TaskID,
			"trace_id":         record.TraceID,
		},
	}))
	// 任务抵达终态（completed/failed/cancelled）时，额外向 notifications 频道推送一条系统通知事件。
	if err == nil && isTerminal(record.Status) {
		key := fmt.Sprintf("%s:%s:%s", w.domain, record.TaskID, record.Status)
		err = w.publisher.Publish(ctx, push.NewUserEvent(record.UserID, "notifications", push.Event{
			EventID:    record.MsgID + ":notification",
			EventType:  "notification.created",
			SourceType: "notification",
			SourceID:   key,
			TraceID:    record.TraceID,
			OccurredAt: at,
			Data: map[string]any{
				"resource":         "notification",
				"action":           "created",
				"notification_key": key,
				"source_type":      "backend_task",
				"source_id":        record.TaskID,
				"task_id":          record.TaskID,
				"service_domain":   w.domain,
				"status":           record.Status,
				"level":            notificationLevel(record.Status),
				"title":            w.domain + " " + record.Status,
				"sync_path":        "/api/mojing/notifications/sync",
				"trace_id":         record.TraceID,
			},
		}))
	}
	if err != nil {
		w.logger.ErrorContext(ctx, "realtime push failed", "task_id", record.TaskID, "status", record.Status, "err", err)
	}
}

// notificationLevel 将任务终态映射为前端通知级别（error / warning / info）。
func notificationLevel(status string) string {
	switch status {
	case "failed":
		return "error"
	case "cancelled":
		return "warning"
	}
	return "info"
}

// meta 提取 Kafka 消息的 event_type、task_id 与 trace_id，优先保留上游 X-Trace-Id / trace_id 请求头与信封字段。
func meta(message kafka.Message) (eventType, taskID, traceID string) {
	var env struct {
		EventType string `json:"event_type"`
		TaskID    string `json:"task_id"`
		TraceID   string `json:"trace_id"`
		Payload   struct {
			TaskID  string `json:"task_id"`
			TraceID string `json:"trace_id"`
		} `json:"payload"`
	}
	if json.Unmarshal(message.Value, &env) == nil {
		eventType = env.EventType
		taskID = dbutil.FirstText(env.TaskID, env.Payload.TaskID)
		traceID = dbutil.FirstText(env.TraceID, env.Payload.TraceID)
	}
	if v := mq.Header(message, "event_type"); v != "" {
		eventType = v
	}
	if v := mq.Header(message, "task_id"); v != "" {
		taskID = v
	}
	if v := dbutil.FirstText(mq.Header(message, "X-Trace-Id"), mq.Header(message, "trace_id")); v != "" {
		traceID = v
	}
	return eventType, taskID, strings.TrimSpace(traceID)
}
