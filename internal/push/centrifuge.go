// Package push publishes realtime events to Centrifugo over its server HTTP
// API. The wire format matches what HotGo sends today, so the mini program
// sees the same channel names and payload shape.
package push

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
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
	taskID := stringFrom(event.Data, "task_id")
	if event.SourceType == "task" {
		taskID = event.SourceID
	}
	return Message{
		Channel:   UserChannel(userID, channelKind),
		TraceID:   event.TraceID,
		TaskID:    taskID,
		EventType: event.EventType,
		Status:    stringFrom(event.Data, "status"),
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
	url      string
	key      string
	client   *http.Client
	attempts int
}

func NewHTTPPublisher(url, key string, timeout time.Duration, attempts int) *HTTPPublisher {
	if timeout <= 0 {
		timeout = 3 * time.Second
	}
	return &HTTPPublisher{
		url:      strings.TrimSpace(url),
		key:      key,
		client:   &http.Client{Timeout: timeout},
		attempts: max(attempts, 1),
	}
}

func (p *HTTPPublisher) Publish(ctx context.Context, message Message) error {
	body, err := json.Marshal(map[string]any{
		"method": "publish",
		"params": map[string]any{"channel": message.Channel, "data": message.Data},
	})
	if err != nil {
		return err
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

func (p *HTTPPublisher) send(ctx context.Context, body []byte) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, p.url, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "apikey "+p.key)
	resp, err := p.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
		return fmt.Errorf("centrifuge api status: %s", resp.Status)
	}
	var reply struct {
		Error *struct {
			Code    int    `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&reply); err != nil {
		return err
	}
	if reply.Error != nil {
		return fmt.Errorf("centrifuge api error %d: %s", reply.Error.Code, reply.Error.Message)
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

func stringFrom(data map[string]any, key string) string {
	value, _ := data[key].(string)
	return value
}
