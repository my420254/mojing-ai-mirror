package tasks

import (
	"encoding/json"
	"strings"
	"time"

	"mojing-backend/internal/card"
)

// timeLayout is the "Y-m-d H:i:s" format the mini program parses.
const timeLayout = "2006-01-02 15:04:05"

type taskModel struct {
	TaskID          string         `json:"task_id"`
	TaskType        string         `json:"task_type"`
	ExternalTaskID  string         `json:"external_task_id,omitempty"`
	Status          string         `json:"status"`
	Stage           string         `json:"stage,omitempty"`
	ProgressPercent int            `json:"progress_percent"`
	StageLabel      string         `json:"stage_label,omitempty"`
	StatusLabel     string         `json:"status_label"`
	Title           string         `json:"title,omitempty"`
	Message         string         `json:"message,omitempty"`
	ContentID       string         `json:"content_id,omitempty"`
	RenderViewID    string         `json:"render_view_id,omitempty"`
	FailureCode     string         `json:"failure_code,omitempty"`
	FailureMessage  string         `json:"failure_message,omitempty"`
	Retryable       bool           `json:"retryable"`
	TraceID         string         `json:"trace_id,omitempty"`
	StatusChangedAt string         `json:"status_changed_at"`
	UpdatedAt       string         `json:"updated_at"`
	CreatedAt       string         `json:"created_at"`
	Card            map[string]any `json:"card,omitempty"`
	CardDismissed   bool           `json:"card_dismissed,omitempty"`
}

type resultModel struct {
	TaskID       string         `json:"task_id"`
	ContentID    string         `json:"content_id"`
	RenderViewID string         `json:"render_view_id,omitempty"`
	DetailURL    string         `json:"detail_url"`
	Title        string         `json:"title,omitempty"`
	Summary      string         `json:"summary,omitempty"`
	TraceID      string         `json:"trace_id,omitempty"`
	Card         map[string]any `json:"card,omitempty"`
}

type listModel struct {
	Tasks  []taskModel `json:"tasks"`
	Limit  int         `json:"limit"`
	Offset int         `json:"offset"`
	Total  int         `json:"total"`
}

type actionModel struct {
	TaskID string `json:"task_id"`
	Status string `json:"status"`
}

func (s *Service) model(r record) taskModel {
	dismissed := card.Dismissed(r.CardJSON)
	m := taskModel{
		TaskID:          r.TaskID,
		TaskType:        r.TaskType,
		ExternalTaskID:  r.ExternalTaskID,
		Status:          r.Status,
		Stage:           r.Stage,
		ProgressPercent: r.ProgressPercent,
		StageLabel:      label(r.Stage),
		StatusLabel:     label(r.Status),
		Title:           r.Title,
		Message:         r.ResultSummary,
		ContentID:       r.ContentID,
		RenderViewID:    r.RenderViewID,
		FailureCode:     r.FailureCode,
		FailureMessage:  r.FailureMessage,
		Retryable:       r.Retryable,
		TraceID:         r.TraceID,
		StatusChangedAt: s.format(r.StatusChangedAt),
		CreatedAt:       s.format(&r.CreatedAt),
		UpdatedAt:       s.format(&r.UpdatedAt),
		CardDismissed:   dismissed,
	}
	if failure := strings.TrimSpace(r.FailureMessage); failure != "" {
		m.Message = failure
	}
	if !dismissed {
		m.Card = storedCard(r.CardJSON)
	}
	return m
}

func (s *Service) format(t *time.Time) string {
	if t == nil {
		return ""
	}
	return t.In(s.loc).Format(timeLayout)
}

// storedCard drops cards that no longer pass the card contract instead of
// failing the whole list.
func storedCard(raw string) map[string]any {
	raw = strings.TrimSpace(raw)
	if raw == "" || raw == "null" {
		return nil
	}
	var value map[string]any
	if json.Unmarshal([]byte(raw), &value) != nil {
		return nil
	}
	normalized, err := card.Normalize(value)
	if err != nil {
		return nil
	}
	return normalized
}

// canDismiss allows closing failed or cancelled task cards, including a
// completed task whose stored card still shows the failure.
func canDismiss(status, cardJSON string) bool {
	if card.Dismissed(cardJSON) || status == "failed" || status == "cancelled" {
		return true
	}
	if status != "completed" {
		return false
	}
	var c struct {
		CardKind string `json:"card_kind"`
		Task     *struct {
			Status string `json:"status"`
		} `json:"task"`
	}
	if json.Unmarshal([]byte(strings.TrimSpace(cardJSON)), &c) != nil || c.CardKind != "task" || c.Task == nil {
		return false
	}
	return c.Task.Status == "failed" || c.Task.Status == "cancelled"
}

func label(value string) string {
	return strings.ReplaceAll(strings.TrimSpace(value), "_", " ")
}

func firstText(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
