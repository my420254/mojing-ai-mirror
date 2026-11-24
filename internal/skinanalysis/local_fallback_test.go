package skinanalysis

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/upstream"
)

func TestLocalPoolQueryErrorDoesNotCallProcessor(t *testing.T) {
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "processor must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	h := New(upstream.New("skin_processor", "SKIN_PROCESSOR", srv.URL, time.Second, nil)).WithStore(pool)
	userID := "00000000-0000-0000-0000-000000000001"
	if _, err = h.cardByRequest(ctx, userID, byRequestQuery{TaskID: "task", SessionID: "session", MessageID: "message"}); err == nil {
		t.Fatal("expected local database error for by-request")
	}
	if _, err = h.cardByTask(ctx, userID, "task"); err == nil {
		t.Fatal("expected local database error for by-task")
	}
	if _, err = h.cardByID(ctx, userID, "analysis"); err == nil {
		t.Fatal("expected local database error for detail")
	}
	if hit {
		t.Fatal("skin processor was called after the local pool failed")
	}
}
