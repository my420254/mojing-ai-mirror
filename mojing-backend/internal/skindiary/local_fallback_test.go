package skindiary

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

func TestLocalPoolQueryErrorDoesNotCallDiaryUpstream(t *testing.T) {
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "diary upstream must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	diary := upstream.New("skin_diary", "SKIN_DIARY", srv.URL, time.Second, nil)
	h := New(diary, media.NewStable(nil)).WithStore(pool)
	_, err = h.list(ctx, "00000000-0000-0000-0000-000000000001", 20, 0)
	if err == nil {
		t.Fatal("expected local database error")
	}
	if hit {
		t.Fatal("skin diary upstream was called after the local pool failed")
	}
}

func TestDiaryDetailAndByRequestDoNotCallUpstream(t *testing.T) {
	gin.SetMode(gin.TestMode)
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "diary upstream must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	h := New(upstream.New("skin_diary", "SKIN_DIARY", srv.URL, time.Second, nil), media.NewStable(nil)).WithStore(pool)
	user := auth.User{UserID: "00000000-0000-0000-0000-000000000001"}

	detailRec := httptest.NewRecorder()
	detailCtx, _ := gin.CreateTestContext(detailRec)
	detailCtx.Request = httptest.NewRequestWithContext(ctx, http.MethodGet, "/skin-diaries/d1", nil)
	detailCtx.Params = gin.Params{{Key: "diary_id", Value: "d1"}}
	detailCtx.Set("auth.user", user)
	h.detail(detailCtx)
	assertLocalFailure(t, detailRec, hit)

	byRequestRec := httptest.NewRecorder()
	byRequestCtx, _ := gin.CreateTestContext(byRequestRec)
	byRequestCtx.Request = httptest.NewRequestWithContext(ctx, http.MethodGet, "/skin-diaries/by-request?task_id=t&session_id=s&message_id=m", nil)
	byRequestCtx.Set("auth.user", user)
	h.byRequest(byRequestCtx)
	assertLocalFailure(t, byRequestRec, hit)
}

func assertLocalFailure(t *testing.T, rec *httptest.ResponseRecorder, upstreamHit bool) {
	t.Helper()
	if upstreamHit {
		t.Fatal("upstream was called while the local pool is attached")
	}
	var body struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal("response is not JSON")
	}
	if body.Code != -1 {
		t.Fatalf("code=%d, want -1 (INTERNAL_ERROR)", body.Code)
	}
}

func TestResolveLocalDiaryAnalyzedAtUpgradesDateOnlyToCreatedAt(t *testing.T) {
	if got := resolveLocalDiaryAnalyzedAt("2026-11-25", "2026-11-25 18:34:12"); got != "2026-11-25 18:34:12" {
		t.Fatalf("got %q, want 2026-11-25 18:34:12", got)
	}
	if got := resolveLocalDiaryAnalyzedAt("", "2026-11-25 18:34:12"); got != "2026-11-25 18:34:12" {
		t.Fatalf("got %q, want 2026-11-25 18:34:12", got)
	}
	if got := resolveLocalDiaryAnalyzedAt("2026-11-25 00:00:00", "2026-11-25 18:34:12"); got != "2026-11-25 18:34:12" {
		t.Fatalf("got %q, want 2026-11-25 18:34:12", got)
	}
	if got := resolveLocalDiaryAnalyzedAt("2026-11-25 09:15:30", "2026-11-25 18:34:12"); got != "2026-11-25 09:15:30" {
		t.Fatalf("got %q, want 2026-11-25 09:15:30", got)
	}
}
