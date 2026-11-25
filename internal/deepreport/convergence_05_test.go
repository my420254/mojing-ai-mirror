package deepreport

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

func TestRegenerateNeverCallsAgentAndUsesExternalEngineQueued(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var agentHits atomic.Int32
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		agentHits.Add(1)
		http.Error(w, "agent regenerate must not be called", http.StatusGone)
	}))
	t.Cleanup(agentSrv.Close)

	var extGenerateHits atomic.Int32
	researchSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method == http.MethodGet && strings.HasPrefix(r.URL.Path, "/api/deep-report/reports/") {
			_, _ = w.Write([]byte(`{"data":{"reportId":"dr-1","skinImageUrl":"https://example.com/face.jpg"}}`))
			return
		}
		if r.Method == http.MethodPost && r.URL.Path == "/api/deep-report/generate" {
			extGenerateHits.Add(1)
			w.WriteHeader(http.StatusAccepted)
			_, _ = w.Write([]byte(`{"report_id":"dr-regen-async-1","status":"queued"}`))
			return
		}
		http.NotFound(w, r)
	}))
	t.Cleanup(researchSrv.Close)

	h := New(
		upstream.New("deep_research", "DEEP_RESEARCH", researchSrv.URL, 2*time.Second, nil),
		upstream.New("skin_processor", "SKIN_PROCESSOR", "", 2*time.Second, nil),
		media.NewStable(nil),
		agentSrv.URL,
		nil,
	)

	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(
		http.MethodPost,
		"/deep-reports/dr-1/regenerate",
		strings.NewReader(`{"focusTags":["屏障修护"]}`),
	)
	c.Request.Header.Set("Content-Type", "application/json")
	c.Params = gin.Params{{Key: "report_id", Value: "dr-1"}}
	c.Set("auth.user", auth.User{UserID: "00000000-0000-0000-0000-000000000001"})
	h.regenerate(c)

	if agentHits.Load() != 0 {
		t.Fatalf("expected 0 hits to python /internal/deep-report/regenerate, got %d", agentHits.Load())
	}
	if extGenerateHits.Load() != 1 {
		t.Fatalf("expected 1 hit to external /api/deep-report/generate, got %d", extGenerateHits.Load())
	}
	var resp struct {
		Code int `json:"code"`
		Data struct {
			ReportID string `json:"reportId"`
			Status   string `json:"status"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("unmarshal response: %v body=%s", err, rec.Body.String())
	}
	if resp.Code != 0 {
		t.Fatalf("expected code=0, got %d body=%s", resp.Code, rec.Body.String())
	}
	if resp.Data.Status != "queued" {
		t.Fatalf("expected async status=queued, got %q", resp.Data.Status)
	}
	if resp.Data.ReportID != "dr-regen-async-1" {
		t.Fatalf("expected reportId=dr-regen-async-1, got %q", resp.Data.ReportID)
	}
}
