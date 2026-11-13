package behavior

import (
	"encoding/json"
	"errors"
	"testing"
	"time"

	"mojing-backend/internal/httpx"
)

func TestBatchRejectsEmptyAndOversized(t *testing.T) {
	svc := &Service{now: time.Now}
	_, err := svc.Batch(t.Context(), "user-1", "", nil)
	if err == nil {
		t.Fatal("expected empty batch error")
	}
	var e *httpx.Error
	if !errors.As(err, &e) || e.Code != "BEHAVIOR_EVENT_BATCH_EMPTY" {
		t.Fatalf("err = %v", err)
	}
	tooMany := make([]json.RawMessage, maxBatchSize+1)
	for i := range tooMany {
		tooMany[i] = json.RawMessage(`{}`)
	}
	_, err = svc.Batch(t.Context(), "user-1", "", tooMany)
	if err == nil || !errors.As(err, &e) || e.Code != "BEHAVIOR_EVENT_BATCH_TOO_LARGE" {
		t.Fatalf("err = %v", err)
	}
}

func TestBatchRejectsInvalidEvents(t *testing.T) {
	svc := &Service{now: func() time.Time { return time.Date(2025, 6, 1, 12, 0, 0, 0, time.UTC) }}
	invalid := json.RawMessage(`{"schema_version":1,"event_id":"evt_bad","mini_session_id":"sess1","page_id":"page.home","event_type":"action","trigger_id":"home.tap","occurred_at":1735689600000,"app_version":"1.0.0"}`)
	result, err := svc.Batch(t.Context(), "user-1", "", []json.RawMessage{invalid})
	if err != nil {
		t.Fatal(err)
	}
	if result.AcceptedCount != 0 || len(result.Rejected) != 1 || result.Rejected[0].Reason != "page_view_id_required" {
		t.Fatalf("result = %+v", result)
	}
}
