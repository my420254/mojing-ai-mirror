// Package dialogue forwards hardware dialogue events from mojing_agent to the
// device owner's realtime channel, after checking the device is still bound
// to that user.
package dialogue

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/push"
)

const (
	changedEvent = "hardware_dialogue.changed"
	chunkEvent   = "hardware_dialogue.chunk"
	syncPath     = "/api/mojing/messages/sync"
)

type envelope struct {
	MsgID       string `json:"msg_id"`
	TraceID     string `json:"trace_id"`
	Timestamp   string `json:"timestamp"`
	EventType   string `json:"event_type"`
	UserID      string `json:"user_id"`
	SessionID   string `json:"session_id"`
	MessageID   string `json:"message_id"`
	OwnerUserID string `json:"owner_user_id"`
	BindingID   string `json:"binding_id"`
	Payload     struct {
		UserID      string `json:"user_id"`
		SessionID   string `json:"session_id"`
		DeviceID    string `json:"device_id"`
		MessageID   string `json:"message_id"`
		UpdatedAt   string `json:"updated_at"`
		Text        string `json:"text"`
		UserText    string `json:"user_text"`
		Final       bool   `json:"final"`
		Persisted   *bool  `json:"persisted"`
		IngressID   string `json:"ingress_id"`
		Seq         int64  `json:"seq"`
		OwnerUserID string `json:"owner_user_id"`
		BindingID   string `json:"binding_id"`
	} `json:"payload"`
}

type Owner struct {
	DeviceID  string
	UserID    string
	BindingID string
}

type OwnerResolver interface {
	// CurrentOwner returns nil when the session is not a device main session
	// or the device has no active binding.
	CurrentOwner(ctx context.Context, deviceID, sessionID string) (*Owner, error)
}

type PostgresOwners struct{ DB *pgxpool.Pool }

func (p PostgresOwners) CurrentOwner(ctx context.Context, deviceID, sessionID string) (*Owner, error) {
	deviceID, sessionID = strings.TrimSpace(deviceID), strings.TrimSpace(sessionID)
	if deviceID == "" && strings.HasPrefix(sessionID, "main:") {
		deviceID = strings.TrimSpace(strings.TrimPrefix(sessionID, "main:"))
	}
	if deviceID == "" || sessionID != "main:"+deviceID {
		return nil, nil
	}
	var o Owner
	err := p.DB.QueryRow(ctx, `
select b.device_id::text, b.user_id::text, b.id::text
from backend.user_device_bindings b
where b.device_id::text = $1
  and b.status = 'active'
  and b.deleted = false
  and exists (
    select 1 from agent.agent_sessions s
    where s.session_id = $2 and s.deleted = false
  )
order by b.bound_at desc
limit 1`, deviceID, sessionID).Scan(&o.DeviceID, &o.UserID, &o.BindingID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &o, nil
}

type Worker struct {
	Owners    OwnerResolver
	Publisher push.Publisher
	Logger    *slog.Logger
}

// Handle returns an error only for malformed records or a failed lookup or
// push; stale or unowned events are dropped and committed.
func (w *Worker) Handle(ctx context.Context, message kafka.Message) error {
	var env envelope
	if err := json.Unmarshal(message.Value, &env); err != nil {
		return err
	}
	eventType := strings.TrimSpace(env.EventType)
	if eventType != changedEvent && eventType != chunkEvent {
		return fmt.Errorf("unsupported event_type: %s", env.EventType)
	}
	eventUserID := first(env.UserID, env.Payload.UserID)
	sessionID := first(env.SessionID, env.Payload.SessionID)
	if sessionID == "" || strings.TrimSpace(env.MsgID) == "" {
		return fmt.Errorf("msg_id and session_id are required")
	}
	owner, err := w.Owners.CurrentOwner(ctx, env.Payload.DeviceID, sessionID)
	if err != nil {
		return err
	}
	if owner == nil {
		w.Logger.WarnContext(ctx, "hardware dialogue ignored: no active device owner",
			"event_type", eventType, "event_user", eventUserID, "device", env.Payload.DeviceID, "session", sessionID)
		return nil
	}
	eventOwner := first(env.OwnerUserID, env.Payload.OwnerUserID, eventUserID)
	eventBinding := first(env.BindingID, env.Payload.BindingID)
	if eventOwner != owner.UserID || (eventBinding != "" && eventBinding != owner.BindingID) {
		w.Logger.WarnContext(ctx, "hardware dialogue ignored: stale ownership",
			"event_type", eventType, "event_owner", eventOwner, "event_binding", eventBinding,
			"current_owner", owner.UserID, "current_binding", owner.BindingID)
		return nil
	}
	if w.Publisher == nil {
		return nil
	}
	at := first(env.Payload.UpdatedAt, env.Timestamp)
	if at == "" {
		at = time.Now().UTC().Format(time.RFC3339Nano)
	}
	data := map[string]any{
		"session_id": sessionID,
		"device_id":  owner.DeviceID,
		"message_id": first(env.MessageID, env.Payload.MessageID),
		"sync_path":  syncPath,
	}
	realtimeType := "messages.changed"
	data["action"] = "hardware_dialogue_changed"
	if eventType == chunkEvent {
		realtimeType = "messages.chunk"
		data["action"] = "hardware_dialogue_chunk"
		data["text"] = env.Payload.Text
		data["user_text"] = env.Payload.UserText
		data["final"] = env.Payload.Final
		data["ingress_id"] = env.Payload.IngressID
		data["seq"] = env.Payload.Seq
		if env.Payload.Persisted != nil {
			data["persisted"] = *env.Payload.Persisted
		}
	}
	return w.Publisher.Publish(ctx, push.NewUserEvent(owner.UserID, "messages", push.Event{
		EventID:    env.MsgID,
		EventType:  realtimeType,
		SourceType: "chat_session",
		SourceID:   sessionID,
		TraceID:    env.TraceID,
		OccurredAt: at,
		Data:       data,
	}))
}

func first(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
