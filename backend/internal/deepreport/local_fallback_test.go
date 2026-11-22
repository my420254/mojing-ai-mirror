package deepreport

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

func TestLocalPoolQueryErrorDoesNotCallResearch(t *testing.T) {
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "deep research must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	research := upstream.New("deep_research", "DEEP_RESEARCH", srv.URL, time.Second, nil)
	h := New(research, research, media.NewStable(nil), "", nil).WithStore(pool)
	_, err = h.listReports(ctx, "00000000-0000-0000-0000-000000000001", 20, 0)
	if err == nil {
		t.Fatal("expected local database error")
	}
	if hit {
		t.Fatal("deep research upstream was called after the local pool failed")
	}
}

func TestReportDetailAndGrowthDoNotCallResearch(t *testing.T) {
	gin.SetMode(gin.TestMode)
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "deep research must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	h := New(upstream.New("deep_research", "DEEP_RESEARCH", srv.URL, time.Second, nil), upstream.New("skin_processor", "SKIN_PROCESSOR", srv.URL, time.Second, nil), media.NewStable(nil), "", nil).WithStore(pool)
	user := auth.User{UserID: "00000000-0000-0000-0000-000000000001"}
	call := func(handler func(*gin.Context)) {
		t.Helper()
		rec := httptest.NewRecorder()
		c, _ := gin.CreateTestContext(rec)
		c.Request = httptest.NewRequestWithContext(ctx, http.MethodGet, "/deep-reports/r1", nil)
		c.Params = gin.Params{{Key: "report_id", Value: "r1"}}
		c.Set("auth.user", user)
		handler(c)
		if hit {
			t.Fatal("deep research upstream was called while the local pool is attached")
		}
		var body struct {
			Code int `json:"code"`
		}
		if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
			t.Fatal("response is not JSON")
		}
		if body.Code == 0 || body.Code == 51 {
			t.Fatalf("code=%d", body.Code)
		}
	}
	call(h.detail)
	call(h.growth)
	call(h.markRead)
}

func TestDetailPopulatesSkinImageURLAndOverviewSignal(t *testing.T) {
	gin.SetMode(gin.TestMode)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{
			"report_id": "rep-img-1",
			"summary": "肤况报告",
			"content": "# 个人护肤方案报告",
			"skin_image_url": "https://example.com/face.jpg",
			"overview_json": {
				"introText": "概览",
				"signal": {
					"count": 2,
					"tags": ["黑头", "闭口"]
				}
			}
		}`))
	}))
	t.Cleanup(srv.Close)

	h := New(
		upstream.New("deep_research", "DEEP_RESEARCH", srv.URL, time.Second, nil),
		upstream.New("skin_processor", "SKIN_PROCESSOR", "", time.Second, nil),
		media.NewStable(nil),
		"",
		nil,
	)
	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(http.MethodGet, "/deep-reports/rep-img-1", nil)
	c.Params = gin.Params{{Key: "report_id", Value: "rep-img-1"}}
	c.Set("auth.user", auth.User{UserID: "00000000-0000-0000-0000-000000000001"})
	h.detail(c)

	if rec.Code != http.StatusOK {
		t.Fatalf("status=%d body=%s", rec.Code, rec.Body.String())
	}
	var resp struct {
		Code int `json:"code"`
		Data struct {
			SkinImageURL string         `json:"skinImageUrl"`
			PageData     map[string]any `json:"pageData"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatal(err)
	}
	if resp.Code != 0 {
		t.Fatalf("code=%d", resp.Code)
	}
	if resp.Data.SkinImageURL != "https://example.com/face.jpg" {
		t.Fatalf("skinImageUrl=%q", resp.Data.SkinImageURL)
	}
	ov, _ := resp.Data.PageData["overview"].(map[string]any)
	sig, _ := ov["signal"].(map[string]any)
	if sig == nil || sig["imageUrl"] != "https://example.com/face.jpg" {
		t.Fatalf("overview.signal=%#v", sig)
	}
}
