// Package push publishes realtime events to Centrifugo over its server HTTP
// API (resty). The wire format matches what HotGo sends today, so the mini
// program sees the same channel names and payload shape.
package push

import (
	"context"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/tidwall/gjson"
)

type Message struct {
	Channel   string
	TraceID   string
	TaskID    string
	EventType string
	Status    string
	Data      map[string]any
}

type Event struct {
	EventID    string
	EventType  string
	UserID     string
	SourceType string
	SourceID   string
	TraceID    string
	OccurredAt string
	Data       map[string]any
}

type Publisher interface {
	Publish(ctx context.Context, message Message) error
}

var publishTotal = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "mojing_centrifuge_publish_attempts_total",
	Help: "Centrifugo publish attempts by result.",
}, []string{"result"})

// UserChannel is the per-user channel the mini program subscribes to.
func UserChannel(userID, kind string) string {
	return "user:" + strings.TrimSpace(userID) + ":" + strings.TrimSpace(kind)
}

func NewUserEvent(userID, channelKind string, event Event) Message {
	userID = strings.TrimSpace(userID)
	if strings.TrimSpace(event.UserID) == "" {
		event.UserID = userID
	}
	if event.Data == nil {
		event.Data = map[string]any{}
	}
	taskID, _ := event.Data["task_id"].(string)
	if event.SourceType == "task" {
		taskID = event.SourceID
	}
	status, _ := event.Data["status"].(string)
	return Message{
		Channel:   UserChannel(userID, channelKind),
		TraceID:   event.TraceID,
		TaskID:    taskID,
		EventType: event.EventType,
		Status:    status,
		Data: map[string]any{
			"event_id":    event.EventID,
			"event_type":  event.EventType,
			"user_id":     event.UserID,
			"source_type": event.SourceType,
			"source_id":   event.SourceID,
			"trace_id":    event.TraceID,
			"occurred_at": event.OccurredAt,
			"data":        event.Data,
		},
	}
}

type HTTPPublisher struct {
	rest     *resty.Client
	attempts int
}

func NewHTTPPublisher(apiURL, key string, timeout time.Duration, attempts int) *HTTPPublisher {
	if timeout <= 0 {
		timeout = 3 * time.Second
	}
	return &HTTPPublisher{
		rest: resty.New().
			SetBaseURL(strings.TrimSpace(apiURL)).
			SetTimeout(timeout).
			SetHeader("Content-Type", "application/json").
			SetHeader("Authorization", "apikey "+key).
			SetResponseBodyLimit(1 << 20),
		attempts: max(attempts, 1),
	}
}

func (p *HTTPPublisher) Publish(ctx context.Context, message Message) error {
	body := map[string]any{
		"method": "publish",
		"params": map[string]any{"channel": message.Channel, "data": message.Data},
	}
	var lastErr error
	for attempt := 1; attempt <= p.attempts; attempt++ {
		if attempt > 1 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(time.Duration(attempt-1) * 200 * time.Millisecond):
			}
		}
		if lastErr = p.send(ctx, body); lastErr == nil {
			publishTotal.WithLabelValues("ok").Inc()
			return nil
		}
		publishTotal.WithLabelValues("error").Inc()
	}
	return fmt.Errorf("centrifuge publish failed after %d attempts: %w", p.attempts, lastErr)
}

func (p *HTTPPublisher) send(ctx context.Context, body map[string]any) error {
	resp, err := p.rest.R().SetContext(ctx).SetBody(body).Post("")
	if err != nil {
		return err
	}
	if resp.IsError() {
		return fmt.Errorf("centrifuge api status: %s", resp.Status())
	}
	if errNode := gjson.GetBytes(resp.Body(), "error"); errNode.Exists() {
		return fmt.Errorf("centrifuge api error %d: %s", errNode.Get("code").Int(), errNode.Get("message").String())
	}
	return nil
}

// LogPublisher is used when Centrifugo is disabled. It keeps every message
// so tests can assert on them.
type LogPublisher struct {
	Logger *slog.Logger

	mu        sync.Mutex
	published []Message
}

func (p *LogPublisher) Publish(ctx context.Context, message Message) error {
	p.mu.Lock()
	p.published = append(p.published, message)
	p.mu.Unlock()
	if p.Logger != nil {
		p.Logger.DebugContext(ctx, "centrifuge disabled, event not sent",
			"channel", message.Channel, "event_type", message.EventType, "task_id", message.TaskID)
	}
	return nil
}

func (p *LogPublisher) Published() []Message {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]Message(nil), p.published...)
}
