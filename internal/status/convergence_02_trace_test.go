package status

import (
	"bytes"
	"context"
	"strings"
	"testing"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/config"
	"mojing-backend/internal/platform"
)

type noopRec struct{}

func (noopRec) Record(context.Context, Record) error { return nil }

type capProd struct{ msgs []kafka.Message }

func (c *capProd) Write(_ context.Context, m kafka.Message) error {
	c.msgs = append(c.msgs, m)
	return nil
}

func TestStatusWorkerLogsVerbatimUpstreamTraceIDAndSendFailedHeaders(t *testing.T) {
	var logBuf bytes.Buffer
	logger := platform.NewLogger(&logBuf)
	prod := &capProd{}

	w := NewWorker(config.StatusConsumer{
		ConsumerName:  "deep_research_test",
		Topic:         "deep_research",
		EventPrefix:   "deep_research.",
		Events:        []string{"accepted", "failed"},
		ServiceDomain: "deep_research",
	}, Deps{
		Logger:   logger,
		Producer: prod,
	})
	w.recorder = noopRec{}
	w.failures = &fakeFailures{}

	const wantTrace = "trace-g-data-03-kafka-status-01"
	payload := []byte(`{
		"schema_version":"1.0",
		"msg_id":"m-101",
		"task_id":"task-101",
		"idempotency_key":"idem-101",
		"trace_id":"` + wantTrace + `",
		"timestamp":"2026-11-24T12:00:00Z",
		"producer":"deep_research",
		"event_type":"deep_research.accepted",
		"user_id":"11111111-1111-1111-1111-111111111111",
		"session_id":"main:s1",
		"payload":{"task_id":"task-101","status":"accepted"}
	}`)

	err := w.Handle(context.Background(), kafka.Message{
		Topic:     "deep_research",
		Partition: 0,
		Offset:    9,
		Key:       []byte("task-101"),
		Value:     payload,
		Headers: []kafka.Header{
			{Key: "event_type", Value: []byte("deep_research.accepted")},
			{Key: "task_id", Value: []byte("task-101")},
			{Key: "X-Trace-Id", Value: []byte(wantTrace)},
		},
	})
	if err != nil {
		t.Fatalf("Handle returned error: %v", err)
	}
	logged := logBuf.String()
	if !strings.Contains(logged, `"trace_id":"`+wantTrace+`"`) {
		t.Fatalf("expected worker log to contain verbatim trace_id %q, got:\n%s", wantTrace, logged)
	}

	// Verify sendFailed also preserves trace_id and X-Trace-Id in Kafka headers
	ctx := platform.WithTraceID(context.Background(), wantTrace)
	if err := w.sendFailed(ctx, "task-101", payload); err != nil {
		t.Fatalf("sendFailed returned error: %v", err)
	}
	if len(prod.msgs) != 1 {
		t.Fatalf("expected 1 failed message, got %d", len(prod.msgs))
	}
	hdrs := map[string]string{}
	for _, h := range prod.msgs[0].Headers {
		hdrs[h.Key] = string(h.Value)
	}
	if hdrs["trace_id"] != wantTrace || hdrs["X-Trace-Id"] != wantTrace {
		t.Fatalf("expected sendFailed headers to preserve trace_id %q, got %+v", wantTrace, hdrs)
	}
}
