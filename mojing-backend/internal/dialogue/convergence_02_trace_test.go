package dialogue

import (
	"bytes"
	"context"
	"strings"
	"testing"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/platform"
)

type stubOwners struct{ owner *Owner }

func (s stubOwners) CurrentOwner(context.Context, string, string) (*Owner, error) {
	return s.owner, nil
}

func TestDialogueWorkerLogsVerbatimUpstreamTraceIDOnStaleOwnership(t *testing.T) {
	var logBuf bytes.Buffer
	logger := platform.NewLogger(&logBuf)

	w := &Worker{
		Owners: stubOwners{owner: &Owner{DeviceID: "dev-1", UserID: "owner-b", BindingID: "bind-b"}},
		Logger: logger,
	}

	const wantTrace = "trace-g-data-03-hd-worker-01"
	msg := kafka.Message{
		Topic: "hardware_dialogue",
		Value: []byte(`{
			"msg_id":"hd-1",
			"trace_id":"` + wantTrace + `",
			"event_type":"hardware_dialogue.chunk",
			"user_id":"owner-a",
			"owner_user_id":"owner-a",
			"binding_id":"bind-a",
			"session_id":"main:dev-1",
			"payload":{"device_id":"dev-1","text":"stale"}
		}`),
		Headers: []kafka.Header{
			{Key: "X-Trace-Id", Value: []byte(wantTrace)},
		},
	}

	if err := w.Handle(context.Background(), msg); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	logged := logBuf.String()
	if !strings.Contains(logged, "stale ownership") {
		t.Fatalf("expected stale ownership warning log, got:\n%s", logged)
	}
	if !strings.Contains(logged, `"trace_id":"`+wantTrace+`"`) {
		t.Fatalf("expected worker log to contain verbatim trace_id %q, got:\n%s", wantTrace, logged)
	}
}
