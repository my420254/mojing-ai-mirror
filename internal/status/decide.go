package status

import (
	"encoding/json"
	"fmt"
	"mojing-backend/internal/dbutil"
	"strings"
	"time"

	"mojing-backend/internal/card"
)

// normalize 校验必填字段、解析时间与 JSON 快照，并生成服务端统一的投影卡片，返回待落库行结构。
func (s *Store) normalize(record Record) (row, error) {
	for field, value := range map[string]string{"msg_id": record.MsgID, "user_id": record.UserID, "task_id": record.TaskID} {
		if strings.TrimSpace(value) == "" {
			return row{}, fmt.Errorf("%s is required", field)
		}
	}
	record.MsgID = strings.TrimSpace(record.MsgID)
	record.UserID = strings.TrimSpace(record.UserID)
	record.TaskID = strings.TrimSpace(record.TaskID)
	contentID := optional(dbutil.FirstText(record.ContentID, extraString(record.Extra, "content_id"), record.BusinessRefID, extraString(record.Extra, "business_ref_id")))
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
		RenderViewID:    optional(dbutil.FirstText(record.RenderViewID, extraString(record.Extra, "render_view_id"))),
		DetailURL:       optional(dbutil.FirstText(record.DetailURL, extraString(record.Extra, "detail_url"))),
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

// decide keeps a task from moving backwards: terminal tasks stay terminal,
// requested/accepted never downgrade a later status, and progress needs a
// newer sequence.
// decide 执行状态机单调性校验，防止乱序到达的消息把任务状态回退：
// 1. 终态任务（completed/failed/cancelled）不可再变更；
// 2. requested/accepted 不得覆盖更靠后的状态；
// 3. progress 事件若携带 Sequence，必须严格大于已记录的 Sequence。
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

// persistedStatus 校验 completed 事件是否真正携带了结果引用。
// 若上游宣称 completed 但缺少任何 content_id / business_ref_id / result_id，
// 则降级持久化为 failed（RESULT_REF_MISSING，且允许用户重试），避免前端点开空白结果页。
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

// sourceKinds 将内部 ServiceDomain 映射为前端卡片所需的 source_kind 标识。
var sourceKinds = map[string]string{
	"deep_research":    "deep_report",
	"skin_diary":       "skin_diary",
	"skinvault":        "skincare_cabinet",
	"skincare_cabinet": "skincare_cabinet",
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
