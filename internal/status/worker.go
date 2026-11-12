package status

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"strings"
	"time"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/config"
	"mojing-backend/internal/mq"
	"mojing-backend/internal/push"
)

type recorder interface {
	Record(ctx context.Context, record Record) error
}

// Worker handles one service's status topic.
type Worker struct {
	eventPrefix string
	domain      string
	events      map[string]struct{}
	recorder    recorder
	failures    failureStore
	publisher   push.Publisher
	watch       *watch
	logger      *slog.Logger
}

type Deps struct {
	Store     *Store
	Publisher push.Publisher
	Logger    *slog.Logger
	// Producer writes timeout and service-down failures back to the service
	// topic; Agent performs the silent retry.
	Producer producer
	Agent    TaskAgent
	// TaskTimeout is how long a task may stay requested/accepted/progress
	// before a timeout failure is produced. Zero means one hour.
	TaskTimeout time.Duration
	// Shadow projects every event as received and never acts on it: no
	// silent retry, no cancel, no produced failure, no stuck-task scan.
	// Producer and Agent may then be nil.
	Shadow bool
}

func NewWorker(spec config.StatusConsumer, deps Deps) *Worker {
	w := &Worker{
		eventPrefix: spec.EventPrefix,
		// The realtime payload names the service by its event prefix
		// (skincare_cabinet), which differs from the table's service_domain
		// (skinvault) for SkinVault. Kept as HotGo sent it.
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
		client:          &http.Client{Timeout: spec.Watch.Timeout},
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
	// requested creates the task row the timeout scan needs.
	w.events[w.watch.requestedEvent] = struct{}{}
	return w
}

// Handle processes one Kafka record. A returned error sends the record to
// the DLQ; nil commits it.
func (w *Worker) Handle(ctx context.Context, message kafka.Message) error {
	eventType, taskID := meta(message)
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
	if err := w.recorder.Record(ctx, record); err != nil {
		return err
	}
	w.publish(ctx, record)
	w.logger.InfoContext(ctx, "status consumed", "partition", message.Partition, "offset", message.Offset,
		"event_type", eventType, "task_id", taskID)
	if eventType == w.watch.requestedEvent {
		return w.publishIfServiceDown(ctx, message.Value)
	}
	return nil
}

// publish pushes the change to the user. The row is already committed and the
// mini program re-syncs through sync_path, so a push failure is logged and
// counted instead of sending a valid, recorded event to the DLQ.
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

func notificationLevel(status string) string {
	switch status {
	case "failed":
		return "error"
	case "cancelled":
		return "warning"
	}
	return "info"
}

// meta reads event_type and task_id, preferring headers over the envelope.
func meta(message kafka.Message) (eventType, taskID string) {
	var env struct {
		EventType string `json:"event_type"`
		TaskID    string `json:"task_id"`
		Payload   struct {
			TaskID string `json:"task_id"`
		} `json:"payload"`
	}
	if json.Unmarshal(message.Value, &env) == nil {
		eventType, taskID = env.EventType, firstNonEmpty(env.TaskID, env.Payload.TaskID)
	}
	if v := mq.Header(message, "event_type"); v != "" {
		eventType = v
	}
	if v := mq.Header(message, "task_id"); v != "" {
		taskID = v
	}
	return eventType, taskID
}
