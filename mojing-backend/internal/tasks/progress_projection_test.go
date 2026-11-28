package tasks

import (
	"bytes"
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/push"
)

func TestInternalAgentTaskProgressRouteValidation(t *testing.T) {
	gin.SetMode(gin.TestMode)
	svc := New(nil, nil, nil, nil, nil)
	engine := gin.New()
	svc.RegisterAgent(engine.Group("/internal/agent"))

	// Empty / invalid progress_percent (< 0) must return 400
	req := httptest.NewRequest(http.MethodPost, "/internal/agent/tasks/task-1/progress", bytes.NewBufferString(`{"status":"progress","stage":"deep_content","progress_percent":-5}`))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	engine.ServeHTTP(w, req)
	if w.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for negative progress_percent, got %d (%s)", w.Code, w.Body.String())
	}

	// Missing db pool on valid request must return 503/500 instead of silent 200
	req2 := httptest.NewRequest(http.MethodPost, "/internal/agent/tasks/task-1/progress", bytes.NewBufferString(`{"status":"progress","stage":"deep_content","progress_percent":55}`))
	req2.Header.Set("Content-Type", "application/json")
	w2 := httptest.NewRecorder()
	engine.ServeHTTP(w2, req2)
	if w2.Code == http.StatusOK || w2.Code == http.StatusNotFound {
		t.Fatalf("expected error status when db is nil, got %d (%s)", w2.Code, w2.Body.String())
	}
}

type spyPublisher struct {
	events int
}

func (p *spyPublisher) Publish(_ context.Context, _ push.Message) error {
	p.events++
	return nil
}

func TestInternalAgentTaskProgressProjectsTerminalContentAndCard(t *testing.T) {
	dsn := os.Getenv("MOJING_TEST_DATABASE_URL")
	if dsn == "" {
		dsn = os.Getenv("DATABASE_URL")
	}
	if dsn == "" {
		t.Skip("MOJING_TEST_DATABASE_URL / DATABASE_URL not set")
	}
	pool, err := pgxpool.New(context.Background(), dsn)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	ctx := context.Background()
	userID := "00000000-0000-0000-0000-000000000921"
	taskID := "task-proj-terminal-921"
	t.Cleanup(func() {
		if _, err := pool.Exec(ctx, `DELETE FROM backend.backend_tasks WHERE task_id IN ($1, $2)`, taskID, taskID+"-fail"); err != nil {
			t.Errorf("cleanup backend_tasks: %v", err)
		}
	})
	if _, err := pool.Exec(ctx, `DELETE FROM backend.backend_tasks WHERE task_id IN ($1, $2)`, taskID, taskID+"-fail"); err != nil {
		t.Fatal(err)
	}

	staleCard := `{"schema_version":"1","card_id":"task:task-proj-terminal-921","card_kind":"task","source_kind":"deep_report","variant":"default","title":"深度报告","body":"正在生成深度报告","primary_action":{"action_type":"view_progress","label":"查看具体过程","task_id":"task-proj-terminal-921"},"secondary_action":{"action_type":"cancel","label":"取消","task_id":"task-proj-terminal-921"},"task":{"task_id":"task-proj-terminal-921","status":"active","progress_percent":0,"retryable":true},"revision":1}`
	if _, err := pool.Exec(ctx, `INSERT INTO backend.backend_tasks (id, task_id, user_id, session_id, service_domain, task_type, status, title, progress_percent, retryable, card_json, created_at, updated_at, deleted)
		VALUES (gen_random_uuid(), $1, $2::uuid, 's-1', 'deep_research', 'deep_research', 'requested', '深度报告', 0, true, $3::jsonb, now(), now(), false)`, taskID, userID, staleCard); err != nil {
		t.Fatal(err)
	}

	pub := &spyPublisher{}
	svc := New(pool, nil, pub, nil, nil)
	engine := gin.New()
	svc.RegisterAgent(engine.Group("/internal/agent"))

	payload := `{"status":"completed","stage":"formatting","progress_percent":100,"content_id":"rep-final-921","result_summary":"深度报告已就绪"}`
	req := httptest.NewRequest(http.MethodPost, "/internal/agent/tasks/"+taskID+"/progress", bytes.NewBufferString(payload))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	engine.ServeHTTP(w, req)
	if w.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d (%s)", w.Code, w.Body.String())
	}

	var gotStatus, gotContentID, gotSummary, gotCardKind string
	var gotProgress int
	if err := pool.QueryRow(ctx, `SELECT status, progress_percent, coalesce(content_id, ''), coalesce(result_summary, ''), coalesce(card_json->>'card_kind', '') FROM backend.backend_tasks WHERE task_id = $1`, taskID).
		Scan(&gotStatus, &gotProgress, &gotContentID, &gotSummary, &gotCardKind); err != nil {
		t.Fatal(err)
	}
	if gotStatus != "completed" || gotProgress != 100 || gotContentID != "rep-final-921" || gotSummary != "深度报告已就绪" || gotCardKind != "result" {
		t.Fatalf("terminal projection mismatch: status=%s progress=%d content_id=%q summary=%q card_kind=%q", gotStatus, gotProgress, gotContentID, gotSummary, gotCardKind)
	}
	if pub.events == 0 {
		t.Fatalf("expected task.changed push event on progress projection")
	}
}
