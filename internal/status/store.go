package status

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/card"
)

// Store writes one service's events. ConsumerName, ServiceDomain, TaskType
// and DisplayName come from config.StatusConsumer.
type Store struct {
	DB            *pgxpool.Pool
	ConsumerName  string
	ConsumerGroup string
	ServiceDomain string
	TaskType      string
	DisplayName   string
}

// row is a Record with the database-ready values derived from it.
type row struct {
	Record
	SessionID       any
	MessageID       any
	ContentID       any
	ProgressPercent any
	CardJSON        any
	RenderViewID    any
	DetailURL       any
	EventTime       time.Time
	Sequence        any
	Snapshot        string
	ActionParams    string
}

type existingTask struct {
	ID       string
	Status   string
	Sequence *int64
}

type decision struct {
	Project      bool
	Notify       bool
	IgnoreReason string
}

// Record claims the message, applies the projection rules and writes task,
// notification and claim status in one transaction. A replay of an already
// succeeded or ignored idempotency key is a no-op.
func (s *Store) Record(ctx context.Context, record Record) error {
	r, err := s.normalize(record)
	if err != nil {
		return err
	}
	return pgx.BeginFunc(ctx, s.DB, func(tx pgx.Tx) error {
		claimID, claimStatus, err := s.claim(ctx, tx, r)
		if err != nil {
			return err
		}
		if claimStatus == "succeeded" || claimStatus == "ignored" {
			return nil
		}
		existing, err := lockTask(ctx, tx, r.TaskID)
		if err != nil {
			return err
		}
		d := decide(record, existing)
		if !d.Project {
			return finish(ctx, tx, claimID, "ignored", d.IgnoreReason)
		}
		taskRowID := ""
		if existing == nil {
			taskRowID, err = s.insertTask(ctx, tx, r)
		} else {
			taskRowID = existing.ID
			err = s.updateTask(ctx, tx, r, existing.ID)
		}
		if err != nil {
			return err
		}
		if d.Notify {
			if err := s.insertNotification(ctx, tx, r, taskRowID); err != nil {
				return err
			}
		}
		return finish(ctx, tx, claimID, "succeeded", "")
	})
}

func (s *Store) normalize(record Record) (row, error) {
	for field, value := range map[string]string{"msg_id": record.MsgID, "user_id": record.UserID, "task_id": record.TaskID} {
		if strings.TrimSpace(value) == "" {
			return row{}, fmt.Errorf("%s is required", field)
		}
	}
	record.MsgID = strings.TrimSpace(record.MsgID)
	record.UserID = strings.TrimSpace(record.UserID)
	record.TaskID = strings.TrimSpace(record.TaskID)
	contentID := optional(firstNonEmpty(record.ContentID, extraString(record.Extra, "content_id"), record.BusinessRefID, extraString(record.Extra, "business_ref_id")))
	eventTime, err := eventTime(record)
	if err != nil {
		return row{}, err
	}
	snapshot, err := jsonObject(record.EnvelopeSnapshot)
	if err != nil {
		return row{}, err
	}
	actionParams, err := json.Marshal(map[string]any{
		"task_id": record.TaskID, "service_domain": s.ServiceDomain, "status": record.Status,
	})
	if err != nil {
		return row{}, err
	}
	projected := record
	// Known task domains use this service's card builder regardless of the
	// upstream layout.
	if generated := s.fallbackCard(record, contentID); generated != nil {
		projected.Card = generated
		projected.Card["revision"] = 1
	}
	cardJSON, err := card.JSON(projected.Card)
	if err != nil {
		return row{}, err
	}
	if strings.TrimSpace(projected.SchemaVersion) == "" {
		projected.SchemaVersion = "1.0"
	}
	r := row{
		Record:          projected,
		SessionID:       optional(record.SessionID),
		MessageID:       optional(record.MessageID),
		ContentID:       contentID,
		ProgressPercent: progress(record),
		RenderViewID:    optional(firstNonEmpty(record.RenderViewID, extraString(record.Extra, "render_view_id"))),
		DetailURL:       optional(firstNonEmpty(record.DetailURL, extraString(record.Extra, "detail_url"))),
		EventTime:       eventTime,
		Snapshot:        snapshot,
		ActionParams:    string(actionParams),
	}
	if len(cardJSON) > 0 {
		r.CardJSON = string(cardJSON)
	}
	if record.Sequence > 0 {
		r.Sequence = int64(record.Sequence)
	}
	return r, nil
}

func (s *Store) claim(ctx context.Context, tx pgx.Tx, r row) (id, status string, err error) {
	err = tx.QueryRow(ctx, `
insert into backend.mq_consumed_messages (
  id, consumer_name, consumer_group, msg_id, broker_message_id, schema_version,
  idempotency_key, trace_id, event_type, producer_name, user_id, session_id, task_id,
  status, consume_attempts, started_at, envelope_snapshot, created_at, updated_at, deleted
) values (
  $1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::uuid, $12, $13,
  'processing', 1, now(), $14::jsonb, now(), now(), false
)
on conflict (consumer_name, idempotency_key) where deleted = false do update set
  consume_attempts = backend.mq_consumed_messages.consume_attempts + 1,
  status = case
    when backend.mq_consumed_messages.status in ('succeeded','ignored') then backend.mq_consumed_messages.status
    else 'processing'
  end,
  started_at = case
    when backend.mq_consumed_messages.status in ('succeeded','ignored') then backend.mq_consumed_messages.started_at
    else now()
  end,
  updated_at = now(),
  last_error_code = null,
  last_error_message = null
returning id::text, status`,
		uuid.NewString(), s.ConsumerName, s.ConsumerGroup, r.MsgID, optional(r.BrokerMessageID), r.SchemaVersion,
		r.IdempotencyKey, r.TraceID, r.EventType, optional(r.Producer), r.UserID, r.SessionID, r.TaskID,
		r.Snapshot,
	).Scan(&id, &status)
	return id, status, err
}

func lockTask(ctx context.Context, tx pgx.Tx, taskID string) (*existingTask, error) {
	var t existingTask
	err := tx.QueryRow(ctx, `
select id::text, status, last_event_sequence
from backend.backend_tasks
where task_id = $1 and deleted = false
for update`, taskID).Scan(&t.ID, &t.Status, &t.Sequence)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &t, nil
}

func (s *Store) insertTask(ctx context.Context, tx pgx.Tx, r row) (string, error) {
	id := uuid.NewString()
	status, failureCode, failureMessage, retryable := persistedStatus(r)
	_, err := tx.Exec(ctx, `
insert into backend.backend_tasks (
  id, task_id, external_task_id, user_id, session_id, message_id, service_domain, task_type,
  status, stage, progress_percent, status_changed_at, title, result_summary, card_json, content_id, render_view_id,
  detail_url, failure_code, failure_message, retryable, trace_id, last_event_type, last_event_msg_id,
  last_idempotency_key, last_event_at, last_event_sequence, created_at, updated_at, deleted
) values (
  $1::uuid, $2, $3, $4::uuid, $5, $6, $7, $8,
  $9, $10, $11, $12, $13, $14, $15::jsonb, $16, $17,
  $18, $19, $20, $21, $22, $23, $24,
  $25, $12, $26, now(), now(), false
)`,
		id, r.TaskID, optional(r.ExternalTaskID), r.UserID, r.SessionID, r.MessageID, s.ServiceDomain, s.TaskType,
		status, optional(r.Stage), r.ProgressPercent, r.EventTime, s.title(r.Record), resultSummary(r.Record), r.CardJSON, r.ContentID, r.RenderViewID,
		r.DetailURL, failureCode, failureMessage, retryable, r.TraceID, r.EventType, r.MsgID,
		r.IdempotencyKey, r.Sequence,
	)
	return id, err
}

func (s *Store) updateTask(ctx context.Context, tx pgx.Tx, r row, taskRowID string) error {
	status, failureCode, failureMessage, retryable := persistedStatus(r)
	_, err := tx.Exec(ctx, `
update backend.backend_tasks set
  status = $1,
  stage = $2,
  external_task_id = coalesce(nullif($3::text, ''), external_task_id),
  progress_percent = coalesce($4::integer, progress_percent),
  status_changed_at = $5,
  title = coalesce(nullif($6::text, ''), title),
  result_summary = $7,
  card_json = case
    when coalesce(card_json->>'dismissed', '') = 'true'
      and coalesce($8::jsonb->>'card_kind', '') <> 'result'
      then card_json
    when $8::jsonb is null then card_json
    else jsonb_set($8::jsonb, '{revision}', to_jsonb(coalesce((card_json->>'revision')::bigint, 0) + 1))
  end,
  content_id = coalesce(nullif($9::varchar, ''), content_id),
  render_view_id = coalesce(nullif($10::varchar, ''), render_view_id),
  detail_url = coalesce(nullif($11::text, ''), detail_url),
  failure_code = $12,
  failure_message = $13,
  retryable = $14,
  trace_id = $15,
  last_event_type = $16,
  last_event_msg_id = $17,
  last_idempotency_key = $18,
  last_event_at = $5,
  last_event_sequence = coalesce($19::bigint, last_event_sequence),
  updated_at = now()
where id = $20::uuid and deleted = false`,
		status, optional(r.Stage), optional(r.ExternalTaskID), r.ProgressPercent, r.EventTime,
		s.title(r.Record), resultSummary(r.Record), r.CardJSON,
		r.ContentID, r.RenderViewID, r.DetailURL, failureCode, failureMessage, retryable,
		r.TraceID, r.EventType, r.MsgID, r.IdempotencyKey, r.Sequence, taskRowID,
	)
	return err
}

func (s *Store) insertNotification(ctx context.Context, tx pgx.Tx, r row, taskRowID string) error {
	kind, level, title, body := s.notificationFields(r.Record)
	_, err := tx.Exec(ctx, `
insert into backend.notifications (
  id, user_id, notification_type, level, title, body, source_type, source_id,
  dedupe_key, action_type, action_params, created_at, updated_at, deleted
) values (
  $1::uuid, $2::uuid, $3, $4, $5, $6, 'backend_task', $7,
  $8, 'open_task', $9::jsonb, now(), now(), false
)
on conflict (user_id, dedupe_key) where deleted = false and dedupe_key is not null do nothing`,
		uuid.NewString(), r.UserID, kind, level, title, body, taskRowID,
		fmt.Sprintf("%s:%s:%s", s.ServiceDomain, r.TaskID, r.Status), r.ActionParams,
	)
	return err
}

func finish(ctx context.Context, tx pgx.Tx, claimID, status, reason string) error {
	_, err := tx.Exec(ctx, `
update backend.mq_consumed_messages set
  status = $1,
  finished_at = now(),
  updated_at = now(),
  last_error_code = nullif($2::text, ''),
  last_error_message = nullif($2::text, '')
where id = $3::uuid and deleted = false`, status, reason, claimID)
	return err
}

// decide keeps a task from moving backwards: terminal tasks stay terminal,
// requested/accepted never downgrade a later status, and progress needs a
// newer sequence.
func decide(record Record, existing *existingTask) decision {
	d := decision{Project: true, Notify: isTerminal(record.Status)}
	if existing == nil {
		return d
	}
	ignore := func(reason string) decision { return decision{IgnoreReason: reason} }
	switch {
	case isTerminal(existing.Status):
		return ignore("existing_task_terminal")
	case record.Status == "requested" && existing.Status != "" && existing.Status != "requested":
		return ignore("requested_would_downgrade_task")
	case record.Status == "accepted" && existing.Status != "" && existing.Status != "requested" && existing.Status != "accepted":
		return ignore("accepted_would_downgrade_task")
	case record.Status == "progress" && record.Sequence > 0 && existing.Sequence != nil && int64(record.Sequence) <= *existing.Sequence:
		return ignore("progress_sequence_not_newer")
	}
	return d
}

func persistedStatus(r row) (status string, failureCode, failureMessage any, retryable bool) {
	status = r.Status
	failureCode = optional(r.ErrorCode)
	failureMessage = failureText(r.Record)
	retryable = r.Status == "failed" && r.Retryable
	if r.Status == "completed" && r.ContentID == nil && strings.TrimSpace(r.BusinessRefID) == "" && extraString(r.Extra, "result_id") == "" {
		status = "failed"
		failureCode = "RESULT_REF_MISSING"
		if failureMessage == nil {
			failureMessage = "completed event missing result reference"
		}
		retryable = true
	}
	return
}

var sourceKinds = map[string]string{
	"deep_research":    "deep_report",
	"skin_diary":       "skin_diary",
	"skinvault":        "skincare_cabinet",
	"skincare_cabinet": "skincare_cabinet",
}

func (s *Store) fallbackCard(record Record, contentID any) map[string]any {
	sourceKind := sourceKinds[strings.TrimSpace(s.ServiceDomain)]
	taskID := strings.TrimSpace(record.TaskID)
	if sourceKind == "" || taskID == "" {
		return nil
	}
	content := text(contentID)
	resultID := firstNonEmpty(content, record.BusinessRefID, extraString(record.Extra, "result_id"))
	if record.Status == "completed" && resultID != "" {
		result, err := card.ResultCard("task:"+taskID, sourceKind, s.title(record),
			firstNonEmpty(record.ResultSummary, "任务已完成，可查看结果。"), taskID, resultID, content, record.DetailURL)
		if err == nil {
			return result
		}
	}
	status := record.Status
	if status == "requested" || status == "accepted" || status == "progress" {
		status = "active"
	}
	retryable := record.Retryable
	if status == "failed" && !userRetryDisabled(record) {
		retryable = true
	}
	task, err := card.TaskCard("task:"+taskID, sourceKind, s.title(record),
		firstNonEmpty(record.Message, "任务正在后台处理中。"), taskID, status, record.ProgressPercent, retryable)
	if err != nil {
		return nil
	}
	if record.Status == "completed" && resultID == "" {
		task["primary_action"] = nil
		task["secondary_action"] = nil
		task["body"] = "任务已完成，结果暂不可查看。"
	}
	return task
}

func userRetryDisabled(record Record) bool {
	allowed, ok := record.Extra["user_retry"].(bool)
	return ok && !allowed
}

func (s *Store) title(record Record) string {
	if title := extraString(record.Extra, "title"); title != "" {
		return title
	}
	return firstNonEmpty(strings.TrimSpace(s.DisplayName), "Skin analysis") + " task"
}

func (s *Store) notificationFields(record Record) (kind, level, title string, body any) {
	name := firstNonEmpty(strings.TrimSpace(s.DisplayName), "Skin analysis")
	switch record.Status {
	case "completed":
		return "task_completed", "success", name + " completed", resultSummary(record)
	case "failed":
		return "task_failed", "error", name + " failed", failureText(record)
	case "cancelled":
		return "task_cancelled", "warning", name + " cancelled", failureText(record)
	default:
		return "task_status", "info", name + " updated", resultSummary(record)
	}
}

func resultSummary(record Record) any {
	if v := strings.TrimSpace(record.ResultSummary); v != "" {
		return v
	}
	for _, key := range []string{"result_summary", "summary"} {
		if v := extraString(record.Extra, key); v != "" {
			return v
		}
	}
	return optional(record.Message)
}

func failureText(record Record) any {
	switch record.Status {
	case "failed":
		return optional(firstNonEmpty(strings.TrimSpace(record.Message), strings.TrimSpace(record.FailureStage)))
	case "cancelled":
		return optional(firstNonEmpty(strings.TrimSpace(record.CancelReason), strings.TrimSpace(record.Message)))
	}
	return nil
}

func progress(record Record) any {
	if record.Status == "completed" {
		return 100
	}
	return record.ProgressPercent
}

func eventTime(record Record) (time.Time, error) {
	var candidates []string
	switch record.Status {
	case "accepted":
		candidates = append(candidates, record.AcceptedAt)
	case "progress":
		candidates = append(candidates, record.UpdatedAt)
	case "completed":
		candidates = append(candidates, record.CompletedAt)
	case "failed":
		candidates = append(candidates, record.FailedAt)
	case "cancelled":
		candidates = append(candidates, record.CancelledAt)
	}
	for _, candidate := range append(candidates, record.UpdatedAt, record.Timestamp) {
		if candidate = strings.TrimSpace(candidate); candidate != "" {
			parsed, err := time.Parse(time.RFC3339Nano, candidate)
			if err != nil {
				return time.Time{}, err
			}
			return parsed.UTC(), nil
		}
	}
	return time.Now().UTC(), nil
}

func jsonObject(raw []byte) (string, error) {
	if len(raw) == 0 {
		return "{}", nil
	}
	var value any
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", err
	}
	if _, ok := value.(map[string]any); !ok {
		return "", fmt.Errorf("json snapshot must be an object")
	}
	return string(raw), nil
}

func extraString(extra map[string]any, key string) string {
	switch v := extra[key].(type) {
	case string:
		return strings.TrimSpace(v)
	case fmt.Stringer:
		return strings.TrimSpace(v.String())
	}
	return ""
}

func optional(value string) any {
	if value = strings.TrimSpace(value); value == "" {
		return nil
	}
	return value
}

func text(value any) string {
	if value == nil {
		return ""
	}
	return strings.TrimSpace(fmt.Sprint(value))
}

// stuckTask is a task the scanner reports as timed out.
type stuckTask struct {
	TaskID    string
	UserID    string
	SessionID string
}

// ServiceState returns the failure state stored for a task. found is false
// when no row exists; a query error is returned, not treated as "running".
func (s *Store) ServiceState(ctx context.Context, taskID string) (state serviceState, found bool, err error) {
	if strings.TrimSpace(taskID) == "" {
		return stateRunning, false, nil
	}
	var raw string
	err = s.DB.QueryRow(ctx, `select state from backend.service_call_states where task_id = $1`, taskID).Scan(&raw)
	if errors.Is(err, pgx.ErrNoRows) {
		return stateRunning, false, nil
	}
	if err != nil {
		return stateRunning, false, err
	}
	return parseServiceState(raw), true, nil
}

// RememberNextState stores the state under the follow-up task id the Agent
// derives for the silent retry, so that task's failure continues the count.
func (s *Store) RememberNextState(ctx context.Context, userID, taskID string, current, next serviceState) error {
	userID, taskID = strings.TrimSpace(userID), strings.TrimSpace(taskID)
	if userID == "" || taskID == "" {
		return fmt.Errorf("next service state is missing user or task")
	}
	nextID := nextRetryTaskID(userID, taskID, retryKey(taskID, current))
	_, err := s.DB.Exec(ctx, `
insert into backend.service_call_states (task_id, state) values ($1, $2)
on conflict (task_id) do update set state = excluded.state, updated_at = now()`, nextID, string(next))
	return err
}

func (s *Store) SilenceFailure(ctx context.Context, taskID, errorCode, message string) error {
	if strings.TrimSpace(taskID) == "" {
		return nil
	}
	_, err := s.DB.Exec(ctx, `
update backend.backend_tasks
set status = 'failed',
    failure_code = $1,
    failure_message = $2,
    card_json = '{"dismissed":true}'::jsonb,
    retryable = true,
    status_changed_at = now(),
    updated_at = now()
where task_id = $3 and deleted = false`, strings.TrimSpace(errorCode), strings.TrimSpace(message), taskID)
	return err
}

// DeviceID is used only for the failure log line.
func (s *Store) DeviceID(ctx context.Context, userID, sessionID string) string {
	if strings.TrimSpace(userID) == "" || strings.TrimSpace(sessionID) == "" {
		return ""
	}
	var deviceID *string
	err := s.DB.QueryRow(ctx, `
select device_id::text from backend.chat_sessions
where user_id = $1::uuid and session_id = $2 and deleted = false
limit 1`, userID, sessionID).Scan(&deviceID)
	if err != nil || deviceID == nil {
		return ""
	}
	return strings.TrimSpace(*deviceID)
}

// stuckStatuses are the in-flight statuses Record writes.
var stuckStatuses = []string{"requested", "accepted", "progress"}

// ListStuckTasks returns tasks of this service whose status has not changed
// for olderThan. Every timeout outcome (silent retry or shown failure) moves
// the task to failed, so a task is reported once per attempt.
func (s *Store) ListStuckTasks(ctx context.Context, olderThan time.Duration) ([]stuckTask, error) {
	rows, err := s.DB.Query(ctx, `
select task_id, user_id::text, coalesce(session_id, '')
from backend.backend_tasks
where service_domain = $1 and deleted = false
  and status = any($2)
  and now() - coalesce(status_changed_at, updated_at, created_at) >= make_interval(secs => $3)`,
		s.ServiceDomain, stuckStatuses, olderThan.Seconds())
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(r pgx.CollectableRow) (stuckTask, error) {
		var t stuckTask
		err := r.Scan(&t.TaskID, &t.UserID, &t.SessionID)
		return t, err
	})
}

func (s *Store) LatestRequested(ctx context.Context, taskID string) ([]byte, error) {
	var snapshot string
	err := s.DB.QueryRow(ctx, `
select envelope_snapshot::text
from backend.mq_consumed_messages
where task_id = $1 and deleted = false and event_type like '%.requested'
order by created_at desc
limit 1`, taskID).Scan(&snapshot)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return []byte(snapshot), err
}
