package chat

import (
	"context"
	"encoding/json"
	"os"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestSyncTaskCardOnAgentMessagePromotesResultCardEvenWhenAlreadyCompleted(t *testing.T) {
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
	userID := "00000000-0000-0000-0000-000000000922"
	taskID := "task-sync-race-922"
	t.Cleanup(func() {
		if _, err := pool.Exec(ctx, `DELETE FROM backend.backend_tasks WHERE task_id = $1`, taskID); err != nil {
			t.Errorf("cleanup backend_tasks: %v", err)
		}
	})
	if _, err := pool.Exec(ctx, `DELETE FROM backend.backend_tasks WHERE task_id = $1`, taskID); err != nil {
		t.Fatal(err)
	}

	// Simulate race state: status already became 'completed', but content_id is NULL and card_json is still 0% task card.
	staleTaskCard := `{"schema_version":"1","card_id":"task:task-sync-race-922","card_kind":"task","source_kind":"deep_report","variant":"default","title":"深度报告","body":"正在生成深度报告","primary_action":{"action_type":"view_progress","label":"查看具体过程","task_id":"task-sync-race-922"},"secondary_action":{"action_type":"cancel","label":"取消","task_id":"task-sync-race-922"},"task":{"task_id":"task-sync-race-922","status":"active","progress_percent":0,"retryable":true},"revision":1}`
	if _, err := pool.Exec(ctx, `INSERT INTO backend.backend_tasks (id, task_id, user_id, session_id, service_domain, task_type, status, title, progress_percent, retryable, card_json, created_at, updated_at, deleted)
		VALUES (gen_random_uuid(), $1, $2::uuid, 's-922', 'deep_research', 'deep_research', 'completed', '深度报告', 100, true, $3::jsonb, now(), now(), false)`, taskID, userID, staleTaskCard); err != nil {
		t.Fatal(err)
	}

	incomingResultCardJSON := `{"schema_version":"1","card_id":"deep_report:result:task-sync-race-922","card_kind":"result","source_kind":"deep_report","variant":"summary_collapsed","title":"深度报告","body":"深度报告已生成","primary_action":{"action_type":"view_result","label":"查看"},"task":{"task_id":"task-sync-race-922","status":"completed"},"result":{"result_id":"rep-922","content_id":"rep-922"},"revision":1}`
	var incomingMap map[string]any
	if err := json.Unmarshal([]byte(incomingResultCardJSON), &incomingMap); err != nil {
		t.Fatal(err)
	}

	h := &Handler{db: pool}
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tx.Rollback(ctx) }()

	outMap, _, err := h.syncTaskCardOnAgentMessage(ctx, tx, userID, "s-922", incomingMap, incomingResultCardJSON, "tr-922")
	if err != nil {
		t.Fatalf("syncTaskCardOnAgentMessage error: %v", err)
	}
	if err := tx.Commit(ctx); err != nil {
		t.Fatal(err)
	}

	if outMap == nil || outMap["card_kind"] != "result" {
		t.Fatalf("expected incoming result card to be preserved, got %#v", outMap)
	}

	var dbContentID, dbCardKind string
	if err := pool.QueryRow(ctx, `SELECT coalesce(content_id, ''), coalesce(card_json->>'card_kind', '') FROM backend.backend_tasks WHERE task_id = $1`, taskID).
		Scan(&dbContentID, &dbCardKind); err != nil {
		t.Fatal(err)
	}
	if dbContentID != "rep-922" || dbCardKind != "result" {
		t.Fatalf("expected backend_tasks content_id='rep-922' & card_kind='result', got content_id=%q card_kind=%q", dbContentID, dbCardKind)
	}
}
