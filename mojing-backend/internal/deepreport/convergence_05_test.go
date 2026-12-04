package deepreport

import (
	"context"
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
	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/upstream"
)

func TestRegenerateNeverCallsAgentAndUsesExternalEngineQueued(t *testing.T) {
	gin.SetMode(gin.TestMode)
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)
	ctx := context.Background()
	reportID := "dr_" + pgtest.NewUUID()
	analysisID := "sa_" + pgtest.NewUUID()
	if _, err := pool.Exec(ctx, `
		INSERT INTO backend.deep_reports (report_id, user_id, summary, content_markdown, payload_json)
		VALUES ($1, $2::uuid, 'summary', '# md', '{"skinImageUrl":"https://example.com/face.jpg"}'::jsonb)`,
		reportID, uid,
	); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `
		INSERT INTO backend.skin_analyses (analysis_id, user_id, image_url, payload_json)
		VALUES ($1, $2::uuid, 'https://example.com/face.jpg', '{}'::jsonb)`,
		analysisID, uid,
	); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_, _ = pool.Exec(context.Background(), `DELETE FROM backend.deep_reports WHERE report_id = $1`, reportID)
		_, _ = pool.Exec(context.Background(), `DELETE FROM backend.skin_analyses WHERE analysis_id = $1`, analysisID)
	})

	var agentHits atomic.Int32
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		agentHits.Add(1)
		http.Error(w, "agent regenerate must not be called", http.StatusGone)
	}))
	t.Cleanup(agentSrv.Close)

	var extGenerateHits atomic.Int32
	researchSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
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
		pool,
		upstream.New("deep_research", "DEEP_RESEARCH", researchSrv.URL, 2*time.Second, nil),
		media.NewStable(pool),
		nil,
	)

	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(
		http.MethodPost,
		"/deep-reports/"+reportID+"/regenerate",
		strings.NewReader(`{"focusTags":["屏障修护"]}`),
	)
	c.Request.Header.Set("Content-Type", "application/json")
	c.Params = gin.Params{{Key: "report_id", Value: reportID}}
	c.Set("auth.user", auth.User{UserID: uid})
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
