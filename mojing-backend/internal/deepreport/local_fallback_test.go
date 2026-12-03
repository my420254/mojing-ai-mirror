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
	"mojing-backend/internal/pgtest"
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
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)
	reportID := "rep-img-" + pgtest.NewUUID()
	t.Cleanup(func() {
		_, _ = pool.Exec(t.Context(), `DELETE FROM backend.deep_reports WHERE report_id = $1`, reportID)
	})
	if _, err := pool.Exec(t.Context(), `
		INSERT INTO backend.deep_reports (
			report_id, user_id, task_id, title, summary, content_markdown, read_status, payload_json, deleted
		) VALUES (
			$1, $2::uuid, $1, '个人护肤方案报告', '肤况报告', '# 个人护肤方案报告', 0,
			'{
				"report_id": "`+reportID+`",
				"summary": "肤况报告",
				"content": "# 个人护肤方案报告",
				"skin_image_url": "https://example.com/face.jpg",
				"overview_json": {
					"introText": "概览",
					"signal": {"count": 2, "tags": ["黑头", "闭口"]}
				}
			}'::jsonb,
			FALSE
		)
	`, reportID, uid); err != nil {
		t.Fatalf("seed deep_report: %v", err)
	}

	gin.SetMode(gin.TestMode)
	h := New(nil, nil, media.NewStable(pool), "", nil).WithStore(pool)
	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(http.MethodGet, "/deep-reports/"+reportID, nil)
	c.Params = gin.Params{{Key: "report_id", Value: reportID}}
	c.Set("auth.user", auth.User{UserID: uid})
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

func TestNormalizeLocalSimpleReportCleansMarkdownSummaryAndShanghaiTime(t *testing.T) {
	rawJSON := `{
		"report_id": "rep-md-1",
		"summary": "# 杨小镜个人护肤方案报告 ## 一、肤况总览 | 信号名称 | 分布区域 | 核心机制 | |:---|:---|:---| | 雀斑 | 鼻子、左面颊 | 遗传+紫外线协同 [^1][^2] |",
		"created_at": "2026-11-25T09:57:58.684749Z",
		"signal_names": ["雀斑", "PIH黑痘印", "摩擦暗沉"],
		"overview_json": {
			"introText": "魔镜已经记录下你的五维肌肤能量，整体状态稳稳在线。"
		}
	}`
	s := normalizeLocalSimpleReport("rep-md-1", rawJSON, "2026-11-25 17:59:51")
	if s.CreateTime != "2026-11-25 17:57:58" {
		t.Fatalf("CreateTime=%q, want 2026-11-25 17:57:58", s.CreateTime)
	}
	for _, bad := range []string{"#", "|", ":---", "[^1]", "信号名称"} {
		if contains := (len(s.Summary) > 0 && containsSubstr(s.Summary, bad)); contains {
			t.Fatalf("Summary still contains markdown noise %q: %q", bad, s.Summary)
		}
	}
	if !containsSubstr(s.Summary, "雀斑") {
		t.Fatalf("Summary should mention key signal, got %q", s.Summary)
	}
}

func containsSubstr(s, sub string) bool {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return true
		}
	}
	return false
}
