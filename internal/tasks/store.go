// Package tasks serves /api/mojing/tasks: the user's view of long-running
// Agent tasks (list, detail, result) and the retry/cancel/dismiss actions.
// Responses match HotGo's mojing/task logic field for field.
package tasks

import (
	"context"
	"errors"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/platform"
)

type record struct {
	TaskID, TaskType, ExternalTaskID, Status, Stage string
	ProgressPercent                                 int
	StatusChangedAt                                 *time.Time
	Title, ResultSummary, CardJSON                  string
	ContentID, RenderViewID, DetailURL              string
	FailureCode, FailureMessage                     string
	Retryable                                       bool
	TraceID                                         string
	CreatedAt, UpdatedAt                            time.Time
}

const projection = `
	task_id, task_type, coalesce(external_task_id, ''), status, coalesce(stage, ''),
	coalesce(progress_percent, 0), status_changed_at, coalesce(title, ''), coalesce(result_summary, ''),
	coalesce(card_json::text, ''), coalesce(content_id, ''), coalesce(render_view_id, ''),
	coalesce(detail_url, ''), coalesce(failure_code, ''), coalesce(failure_message, ''),
	retryable, coalesce(trace_id, ''), created_at, updated_at`

func scan(row pgx.Row) (record, error) {
	var r record
	err := row.Scan(&r.TaskID, &r.TaskType, &r.ExternalTaskID, &r.Status, &r.Stage,
		&r.ProgressPercent, &r.StatusChangedAt, &r.Title, &r.ResultSummary,
		&r.CardJSON, &r.ContentID, &r.RenderViewID,
		&r.DetailURL, &r.FailureCode, &r.FailureMessage,
		&r.Retryable, &r.TraceID, &r.CreatedAt, &r.UpdatedAt)
	return r, err
}

type store struct{ db *pgxpool.Pool }

type listFilter struct {
	UserID, TaskType, Status string
	Limit, Offset            int
}

func (s store) list(ctx context.Context, f listFilter) ([]record, int, error) {
	where := `user_id = $1 and deleted = false`
	args := []any{f.UserID}
	if t := strings.TrimSpace(f.TaskType); t != "" {
		if t == "deep_report" || t == "deep_research" {
			where += ` and task_type in ('deep_report', 'deep_research')`
		} else {
			args = append(args, t)
			where += ` and task_type = $2`
		}
	}
	if st := strings.TrimSpace(f.Status); st != "" {
		args = append(args, st)
		where += ` and status = $` + strconv.Itoa(len(args))
	}
	var total int
	if err := s.db.QueryRow(ctx, `select count(*) from backend.backend_tasks where `+where, args...).Scan(&total); err != nil {
		return nil, 0, err
	}
	args = append(args, f.Limit, f.Offset)
	rows, err := s.db.Query(ctx, `select `+projection+` from backend.backend_tasks where `+where+
		` order by updated_at desc, id desc limit $`+strconv.Itoa(len(args)-1)+` offset $`+strconv.Itoa(len(args)), args...)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()
	out := make([]record, 0, f.Limit)
	for rows.Next() {
		r, err := scan(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, r)
	}
	return out, total, rows.Err()
}

var errNotFound = errors.New("task not found")

func (s store) find(ctx context.Context, userID, taskID string) (record, error) {
	r, err := scan(s.db.QueryRow(ctx, `select `+projection+` from backend.backend_tasks
		where user_id = $1 and task_id = $2 and deleted = false`, userID, taskID))
	if errors.Is(err, pgx.ErrNoRows) {
		return record{}, errNotFound
	}
	return r, err
}

// markResultRead keeps the first read time. updated_at is left alone: the
// list is ordered by it, and opening a result must not move the task to the
// top. (HotGo meant to bump both, but its update never ran.)
func (s store) markResultRead(ctx context.Context, userID, taskID string) error {
	_, err := s.db.Exec(ctx, `update backend.backend_tasks
		set result_read_at = now()
		where user_id = $1 and task_id = $2 and deleted = false and result_read_at is null`, userID, taskID)
	return err
}

// dismissCard stores the "user closed this card" marker on the task and
// clears the copy of its task card in chat history, so neither history nor a
// later progress refresh brings the card back.
func dismissCard(ctx context.Context, tx pgx.Tx, userID, taskID string) error {
	if _, err := tx.Exec(ctx, `update backend.backend_tasks
		set card_json = '{"dismissed":true}'::jsonb, updated_at = now()
		where task_id = $1 and user_id = $2 and deleted = false`, taskID, userID); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, `update backend.chat_messages
		set card_json = null, updated_at = now()
		where user_id = $2::uuid and deleted = false
		  and card_json->>'card_kind' = 'task'
		  and (coalesce(card_json->'task'->>'task_id', '') = $1 or coalesce(task_id, '') = $1)`, taskID, userID)
	return err
}

func (s store) dismiss(ctx context.Context, userID, taskID string) error {
	return platform.InTx(ctx, s.db, func(tx pgx.Tx) error { return dismissCard(ctx, tx, userID, taskID) })
}

// cancel closes a running task and its card in one transaction; HotGo did
// these as two writes, so a failure between them left a cancelled task whose
// card still offered "cancel".
func (s store) cancel(ctx context.Context, userID, taskID string) error {
	return platform.InTx(ctx, s.db, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, `update backend.backend_tasks
			set status = 'cancelled', retryable = true, status_changed_at = now(), updated_at = now()
			where task_id = $1 and user_id = $2 and status not in ('completed', 'failed', 'cancelled') and deleted = false`,
			taskID, userID); err != nil {
			return err
		}
		return dismissCard(ctx, tx, userID, taskID)
	})
}

// insertRetry creates the follow-up row the Agent's requested event will
// fill in. The Agent derives the follow-up id from the idempotency key, so a
// repeated retry hits the conflict and changes nothing.
func (s store) insertRetry(ctx context.Context, userID, originalID, retryID string) error {
	_, err := s.db.Exec(ctx, `insert into backend.backend_tasks
			(id, task_id, user_id, session_id, service_domain, task_type, status, title, retryable, created_at, updated_at, deleted)
		select gen_random_uuid(), $1, user_id, session_id, service_domain, task_type, 'requested', title, true, now(), now(), false
		from backend.backend_tasks where task_id = $2 and user_id = $3 and deleted = false
		on conflict (task_id) do nothing`, retryID, originalID, userID)
	return err
}
