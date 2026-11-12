// Package status consumes the status streams of the external services
// (skin analysis, SkinVault, DeepResearch, SkinDiary), projects them into
// backend.backend_tasks and backend.notifications, and pushes the change to
// the user's realtime channel.
package status

import (
	"encoding/json"
	"fmt"
	"strings"

	"mojing-backend/internal/card"
)

var statuses = map[string]struct{}{
	"requested": {}, "accepted": {}, "progress": {}, "completed": {}, "failed": {}, "cancelled": {},
}

// Payload is the event payload every external service sends.
type Payload struct {
	TaskID          string         `json:"task_id"`
	ExternalTaskID  string         `json:"external_task_id,omitempty"`
	MessageID       string         `json:"message_id,omitempty"`
	Status          string         `json:"status"`
	Stage           string         `json:"stage,omitempty"`
	ProgressPercent int            `json:"progress_percent,omitempty"`
	Message         string         `json:"message,omitempty"`
	Sequence        int            `json:"sequence,omitempty"`
	UpdatedAt       string         `json:"updated_at,omitempty"`
	AcceptedAt      string         `json:"accepted_at,omitempty"`
	CompletedAt     string         `json:"completed_at,omitempty"`
	FailedAt        string         `json:"failed_at,omitempty"`
	CancelledAt     string         `json:"cancelled_at,omitempty"`
	ErrorCode       string         `json:"error_code,omitempty"`
	Retryable       bool           `json:"retryable,omitempty"`
	FailureStage    string         `json:"failure_stage,omitempty"`
	CancelReason    string         `json:"cancel_reason,omitempty"`
	ContentID       string         `json:"content_id,omitempty"`
	BusinessRefID   string         `json:"business_ref_id,omitempty"`
	RenderViewID    string         `json:"render_view_id,omitempty"`
	DetailURL       string         `json:"detail_url,omitempty"`
	ResultSummary   string         `json:"result_summary,omitempty"`
	Card            map[string]any `json:"card,omitempty"`
	Extra           map[string]any `json:"extra,omitempty"`
}

func ParsePayload(data []byte, serviceName string) (*Payload, error) {
	var payload Payload
	if err := json.Unmarshal(data, &payload); err != nil {
		return nil, err
	}
	if _, ok := statuses[payload.Status]; !ok {
		if serviceName == "" {
			serviceName = "service"
		}
		return nil, fmt.Errorf("unsupported %s status: %s", serviceName, payload.Status)
	}
	if payload.Extra == nil {
		payload.Extra = map[string]any{}
	}
	if payload.ProgressPercent < 0 || payload.ProgressPercent > 100 {
		return nil, fmt.Errorf("progress_percent must be between 0 and 100")
	}
	if payload.Card != nil {
		normalized, err := card.Normalize(payload.Card)
		if err != nil {
			return nil, fmt.Errorf("invalid card: %w", err)
		}
		payload.Card = normalized
	}
	if payload.Status == "progress" {
		switch {
		case payload.Stage == "":
			return nil, fmt.Errorf("stage is required for progress")
		case payload.Message == "":
			return nil, fmt.Errorf("message is required for progress")
		case payload.UpdatedAt == "":
			return nil, fmt.Errorf("updated_at is required for progress")
		}
	}
	return &payload, nil
}

type envelope struct {
	SchemaVersion  string          `json:"schema_version"`
	MsgID          string          `json:"msg_id"`
	IdempotencyKey string          `json:"idempotency_key"`
	TraceID        string          `json:"trace_id"`
	Timestamp      string          `json:"timestamp"`
	Producer       string          `json:"producer"`
	EventType      string          `json:"event_type"`
	UserID         string          `json:"user_id"`
	TaskID         string          `json:"task_id,omitempty"`
	MessageID      string          `json:"message_id,omitempty"`
	SessionID      string          `json:"session_id,omitempty"`
	Payload        json.RawMessage `json:"payload"`
}

// Record is one validated status event.
type Record struct {
	SchemaVersion    string
	MsgID            string
	BrokerMessageID  string
	IdempotencyKey   string
	TraceID          string
	Timestamp        string
	Producer         string
	EventType        string
	UserID           string
	SessionID        string
	MessageID        string
	TaskID           string
	ExternalTaskID   string
	Status           string
	Stage            string
	ProgressPercent  int
	Message          string
	Sequence         int
	UpdatedAt        string
	AcceptedAt       string
	CompletedAt      string
	FailedAt         string
	CancelledAt      string
	ErrorCode        string
	Retryable        bool
	FailureStage     string
	CancelReason     string
	ContentID        string
	BusinessRefID    string
	RenderViewID     string
	DetailURL        string
	ResultSummary    string
	Card             map[string]any
	Extra            map[string]any
	EnvelopeSnapshot []byte
}

// ParseRecord validates the envelope and payload. eventPrefix ends with a dot.
func ParseRecord(body []byte, eventPrefix, brokerMessageID string) (Record, error) {
	var env envelope
	if err := json.Unmarshal(body, &env); err != nil {
		return Record{}, err
	}
	switch {
	case env.MsgID == "":
		return Record{}, fmt.Errorf("msg_id is required")
	case env.TraceID == "":
		return Record{}, fmt.Errorf("trace_id is required")
	case env.IdempotencyKey == "":
		return Record{}, fmt.Errorf("idempotency_key is required")
	}
	status, ok := strings.CutPrefix(env.EventType, eventPrefix)
	if !ok || status == "" {
		return Record{}, fmt.Errorf("unsupported event_type: %s", env.EventType)
	}
	payloadBody, err := payloadWithStatus(env.Payload, status)
	if err != nil {
		return Record{}, err
	}
	p, err := ParsePayload(payloadBody, strings.TrimSuffix(eventPrefix, "."))
	if err != nil {
		return Record{}, err
	}
	if p.Status != status {
		return Record{}, fmt.Errorf("event_type %s does not match payload status %s", env.EventType, p.Status)
	}
	return Record{
		SchemaVersion:    env.SchemaVersion,
		MsgID:            env.MsgID,
		BrokerMessageID:  brokerMessageID,
		IdempotencyKey:   env.IdempotencyKey,
		TraceID:          env.TraceID,
		Timestamp:        env.Timestamp,
		Producer:         env.Producer,
		EventType:        env.EventType,
		UserID:           env.UserID,
		SessionID:        env.SessionID,
		MessageID:        firstNonEmpty(p.MessageID, env.MessageID),
		TaskID:           firstNonEmpty(p.TaskID, env.TaskID),
		ExternalTaskID:   p.ExternalTaskID,
		Status:           p.Status,
		Stage:            p.Stage,
		ProgressPercent:  p.ProgressPercent,
		Message:          p.Message,
		Sequence:         p.Sequence,
		UpdatedAt:        p.UpdatedAt,
		AcceptedAt:       p.AcceptedAt,
		CompletedAt:      p.CompletedAt,
		FailedAt:         p.FailedAt,
		CancelledAt:      p.CancelledAt,
		ErrorCode:        p.ErrorCode,
		Retryable:        p.Retryable,
		FailureStage:     p.FailureStage,
		CancelReason:     p.CancelReason,
		ContentID:        p.ContentID,
		BusinessRefID:    p.BusinessRefID,
		RenderViewID:     p.RenderViewID,
		DetailURL:        p.DetailURL,
		ResultSummary:    p.ResultSummary,
		Card:             p.Card,
		Extra:            p.Extra,
		EnvelopeSnapshot: append([]byte(nil), body...),
	}, nil
}

// payloadWithStatus fills payload.status from the event type when absent.
func payloadWithStatus(raw json.RawMessage, status string) ([]byte, error) {
	if len(raw) == 0 {
		raw = []byte(`{}`)
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		return raw, nil
	}
	if value, ok := payload["status"]; ok && strings.TrimSpace(fmt.Sprint(value)) != "" {
		return raw, nil
	}
	payload["status"] = status
	return json.Marshal(payload)
}

func isTerminal(status string) bool {
	return status == "completed" || status == "failed" || status == "cancelled"
}

func occurredAt(r Record) string {
	return firstNonEmpty(r.UpdatedAt, r.CompletedAt, r.FailedAt, r.CancelledAt, r.AcceptedAt, r.Timestamp)
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return v
		}
	}
	return ""
}
