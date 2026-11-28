package status

import (
	"context"
	"fmt"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
)

// testPool connects to a migrated throwaway database (scripts/test_integration.sh).
func testPool(t *testing.T) *pgxpool.Pool {
	t.Helper()
	url := os.Getenv("MOJING_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("MOJING_TEST_DATABASE_URL not set")
	}
	pool, err := pgxpool.New(context.Background(), url)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)
	return pool
}

func event(userID, taskID, status, key string, extra string) []byte {
	return []byte(fmt.Sprintf(`{"schema_version":"1.0","msg_id":%q,"idempotency_key":%q,"trace_id":"trace-%s",
		"timestamp":"2026-11-12T08:00:00Z","producer":"deepresearch","event_type":"deep_research.%s",
		"user_id":%q,"session_id":"s-1","payload":{"task_id":%q,"status":%q%s}}`,
		uuid.NewString(), key, taskID, status, userID, taskID, status, extra))
}

type taskRow struct {
	Status   string
	Progress *int
	Sequence *int64
	Card     *string
	Failure  *string
}

func readTask(t *testing.T, pool *pgxpool.Pool, taskID string) taskRow {
	t.Helper()
	var r taskRow
	err := pool.QueryRow(context.Background(), `select status, progress_percent, last_event_sequence, card_json::text, failure_code
		from backend.backend_tasks where task_id = $1`, taskID).Scan(&r.Status, &r.Progress, &r.Sequence, &r.Card, &r.Failure)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func count(t *testing.T, pool *pgxpool.Pool, sql string, args ...any) int {
	t.Helper()
	var n int
	if err := pool.QueryRow(context.Background(), sql, args...).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

func TestPostgresRecordLifecycle(t *testing.T) {
	pool := testPool(t)
	ctx := context.Background()
	store := &Store{DB: pool, ConsumerName: "test-deepresearch-" + uuid.NewString()[:8], ConsumerGroup: "g-local",
		ServiceDomain: "deep_research", TaskType: "deep_report", DisplayName: "DeepResearch"}
	userID, taskID := uuid.NewString(), "task-"+uuid.NewString()[:8]
	record := func(status, key, extra string) {
		t.Helper()
		r, err := ParseRecord(event(userID, taskID, status, key, extra), "deep_research.", "kafka:deep_research:0:1")
		if err != nil {
			t.Fatal(err)
		}
		if err := store.Record(ctx, r); err != nil {
			t.Fatalf("%s: %v", status, err)
		}
	}

	record("requested", "k-req", "")
	record("accepted", "k-acc", `,"accepted_at":"2026-11-12T08:00:01Z"`)
	record("progress", "k-p2", `,"stage":"search","message":"searching","sequence":2,"progress_percent":40,"updated_at":"2026-11-12T08:00:02Z"`)
	row := readTask(t, pool, taskID)
	if row.Status != "progress" || *row.Progress != 40 || *row.Sequence != 2 {
		t.Fatalf("after progress: %+v", row)
	}

	record("progress", "k-p1", `,"stage":"search","message":"late","sequence":1,"progress_percent":10,"updated_at":"2026-11-12T08:00:03Z"`)
	record("accepted", "k-acc-late", "")
	if row = readTask(t, pool, taskID); row.Status != "progress" || *row.Progress != 40 {
		t.Fatalf("stale events changed the task: %+v", row)
	}

	record("completed", "k-done", `,"content_id":"report-1","result_summary":"done","completed_at":"2026-11-12T08:00:04Z"`)
	record("completed", "k-done", `,"content_id":"report-1"`) // replay of the same idempotency key
	record("failed", "k-fail-after", `,"error_code":"X"`)
	row = readTask(t, pool, taskID)
	if row.Status != "completed" || *row.Progress != 100 || row.Failure != nil {
		t.Fatalf("after completed: %+v", row)
	}
	if row.Card == nil {
		t.Fatal("no card")
	}
	if n := count(t, pool, `select count(*) from backend.notifications where source_id = (select id::text from backend.backend_tasks where task_id=$1)`, taskID); n != 1 {
		t.Fatalf("notifications = %d", n)
	}
	var attempts int
	var claim string
	if err := pool.QueryRow(ctx, `select consume_attempts, status from backend.mq_consumed_messages where consumer_name=$1 and idempotency_key='k-done'`,
		store.ConsumerName).Scan(&attempts, &claim); err != nil {
		t.Fatal(err)
	}
	if attempts != 2 || claim != "succeeded" {
		t.Fatalf("replay claim attempts=%d status=%s", attempts, claim)
	}
	ignored := count(t, pool, `select count(*) from backend.mq_consumed_messages where consumer_name=$1 and status='ignored'`, store.ConsumerName)
	if ignored != 3 {
		t.Fatalf("ignored claims = %d, want 3 (stale progress, late accepted, failed after completed)", ignored)
	}

	requested, err := store.LatestRequested(ctx, taskID)
	if err != nil || len(requested) == 0 {
		t.Fatalf("latest requested: %s %v", requested, err)
	}
}

func TestPostgresFailureStateAndSilence(t *testing.T) {
	pool := testPool(t)
	ctx := context.Background()
	store := &Store{DB: pool, ConsumerName: "test-" + uuid.NewString()[:8], ServiceDomain: "deep_research", DisplayName: "DeepResearch"}
	userID, taskID := uuid.NewString(), "task-"+uuid.NewString()[:8]

	if _, found, err := store.ServiceState(ctx, taskID); err != nil || found {
		t.Fatalf("fresh task found=%v err=%v", found, err)
	}
	if err := store.RememberNextState(ctx, userID, taskID, stateRunning, stateRetry1); err != nil {
		t.Fatal(err)
	}
	next := nextRetryTaskID(userID, taskID, retryKey(taskID, stateRunning))
	if state, found, err := store.ServiceState(ctx, next); err != nil || !found || state != stateRetry1 {
		t.Fatalf("follow-up state=%s found=%v err=%v", state, found, err)
	}

	r, err := ParseRecord(event(userID, taskID, "accepted", "k1", ""), "deep_research.", "")
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Record(ctx, r); err != nil {
		t.Fatal(err)
	}
	if err := store.SilenceFailure(ctx, taskID, "DEEP_RESEARCH_UNAVAILABLE", "down"); err != nil {
		t.Fatal(err)
	}
	row := readTask(t, pool, taskID)
	if row.Status != "failed" || row.Card == nil || *row.Card != `{"dismissed": true}` {
		t.Fatalf("silenced: %+v card=%v", row, *row.Card)
	}

	if _, err := store.ListStuckTasks(ctx, time.Hour); err != nil {
		t.Fatalf("stuck query: %v", err)
	}
	if got := store.DeviceID(ctx, userID, "s-1"); got != "" {
		t.Fatalf("device = %s", got)
	}
}

func TestPostgresStuckScanFindsOnlyOldInFlightTasks(t *testing.T) {
	pool := testPool(t)
	ctx := context.Background()
	domain := "stuck_" + uuid.NewString()[:8]
	store := &Store{DB: pool, ConsumerName: "test-" + domain, ServiceDomain: domain, DisplayName: "DeepResearch"}
	userID := uuid.NewString()
	ids := map[string]string{}
	for _, status := range []string{"requested", "accepted", "progress", "completed", "failed"} {
		taskID := domain + "-" + status
		ids[status] = taskID
		stage := ""
		if status == "progress" {
			stage = `,"stage":"s","message":"m","updated_at":"2026-11-12T08:00:00Z"`
		}
		if status == "completed" {
			stage = `,"content_id":"c"`
		}
		r, err := ParseRecord(event(userID, taskID, status, "k-"+taskID, stage), "deep_research.", "")
		if err != nil {
			t.Fatal(err)
		}
		if err := store.Record(ctx, r); err != nil {
			t.Fatal(err)
		}
	}
	fresh := domain + "-fresh"
	r, _ := ParseRecord(event(userID, fresh, "accepted", "k-"+fresh, ""), "deep_research.", "")
	if err := store.Record(ctx, r); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `update backend.backend_tasks set status_changed_at = now() - interval '2 hours'
		where service_domain = $1 and task_id <> $2`, domain, fresh); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `update backend.backend_tasks set status_changed_at = now() where task_id = $1`, fresh); err != nil {
		t.Fatal(err)
	}

	stuck, err := store.ListStuckTasks(ctx, time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]bool{}
	for _, s := range stuck {
		got[s.TaskID] = true
		if s.UserID != userID || s.SessionID != "s-1" {
			t.Fatalf("row = %+v", s)
		}
	}
	if len(got) != 3 || !got[ids["requested"]] || !got[ids["accepted"]] || !got[ids["progress"]] {
		t.Fatalf("stuck = %v", got)
	}

	if err := store.SilenceFailure(ctx, ids["accepted"], "DEEP_RESEARCH_TIMEOUT", "超时"); err != nil {
		t.Fatal(err)
	}
	if stuck, _ = store.ListStuckTasks(ctx, time.Hour); len(stuck) != 2 {
		t.Fatalf("silenced task still reported: %v", stuck)
	}
}

func TestPostgresRejectsNonUUIDUser(t *testing.T) {
	pool := testPool(t)
	store := &Store{DB: pool, ConsumerName: "test-" + uuid.NewString()[:8], ServiceDomain: "deep_research"}
	r, err := ParseRecord(event("10086", "task-x", "accepted", "k", ""), "deep_research.", "")
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Record(context.Background(), r); err == nil {
		t.Fatal("non-uuid user id stored; it must go to the DLQ like in HotGo")
	}
}
