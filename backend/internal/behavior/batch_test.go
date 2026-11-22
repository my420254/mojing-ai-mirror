package behavior

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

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

func TestRegisterDoesNotPolluteSiblingRoutes(t *testing.T) {
	gin.SetMode(gin.TestMode)
	engine := gin.New()
	grp := engine.Group("/api")
	Register(grp, &Service{now: time.Now})
	grp.POST("/sibling-large", func(c *gin.Context) {
		c.Status(http.StatusNoContent)
	})

	oversized := bytes.Repeat([]byte("a"), int(appBehaviorMaxBodyBytes)+128)
	reqBehavior := httptest.NewRequest(http.MethodPost, "/api/v1/app-events/batch", bytes.NewReader(oversized))
	recBehavior := httptest.NewRecorder()
	engine.ServeHTTP(recBehavior, reqBehavior)
	if recBehavior.Code != http.StatusRequestEntityTooLarge {
		t.Fatalf("behavior batch status = %d, want 413", recBehavior.Code)
	}

	reqSibling := httptest.NewRequest(http.MethodPost, "/api/sibling-large", bytes.NewReader(oversized))
	recSibling := httptest.NewRecorder()
	engine.ServeHTTP(recSibling, reqSibling)
	if recSibling.Code != http.StatusNoContent {
		t.Fatalf("sibling route status = %d, want 204 (group middleware leaked)", recSibling.Code)
	}
}
