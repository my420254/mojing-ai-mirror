package chat

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/card"
	"mojing-backend/internal/httpx"
)

type agentMessageReq struct {
	UserID         string          `json:"user_id"`
	SessionID      string          `json:"session_id"`
	Content        string          `json:"content"`
	IdempotencyKey string          `json:"idempotency_key"`
	SourceType     string          `json:"source_type"`
	SourceID       string          `json:"source_id"`
	TraceID        string          `json:"trace_id"`
	Event          json.RawMessage `json:"event"`
	Card           json.RawMessage `json:"card"`
}

func (h *Handler) projectAgentMessage(ctx context.Context, req agentMessageReq, headerTraceID string) (map[string]any, error) {
	userID := strings.TrimSpace(req.UserID)
	sessionID := strings.TrimSpace(req.SessionID)
	content := strings.TrimSpace(req.Content)
	if _, err := uuid.Parse(userID); err != nil {
		return nil, httpx.InvalidParameter("AGENT_MESSAGE_USER_INVALID")
	}
	if sessionID == "" {
		return nil, httpx.InvalidParameter("AGENT_MESSAGE_SESSION_REQUIRED")
	}
	var messageCard map[string]any
	idempotencyKey := strings.TrimSpace(req.IdempotencyKey)
	sourceType := firstText(req.SourceType, "system_activation")
	sourceID := strings.TrimSpace(req.SourceID)
	if len(req.Event) > 0 && string(req.Event) != "null" {
		var raw any
		if json.Unmarshal(req.Event, &raw) != nil {
			return nil, httpx.InvalidParameter("AGENT_BUSINESS_EVENT_INVALID")
		}
		var eventID string
		var err error
		messageCard, eventID, err = card.FromBusinessEvent(raw)
		if err != nil {
			return nil, httpx.InvalidParameter("AGENT_BUSINESS_EVENT_INVALID")
		}
		idempotencyKey = eventID
		sourceType = "business_event"
	}
	if len(req.Card) > 0 && string(req.Card) != "null" {
		if messageCard != nil {
			return nil, httpx.InvalidParameter("AGENT_MESSAGE_AMBIGUOUS")
		}
		var raw any
		if json.Unmarshal(req.Card, &raw) != nil {
			return nil, httpx.InvalidParameter("AGENT_MESSAGE_CARD_INVALID")
		}
		var err error
		messageCard, err = card.Normalize(raw)
		if err != nil {
			return nil, httpx.InvalidParameter("AGENT_MESSAGE_CARD_INVALID")
		}
	}
	if content == "" && messageCard == nil {
		return nil, httpx.InvalidParameter("AGENT_MESSAGE_CONTENT_REQUIRED")
	}
	if idempotencyKey == "" {
		return nil, httpx.InvalidParameter("AGENT_MESSAGE_IDEMPOTENCY_KEY_REQUIRED")
	}
	traceID := firstText(req.TraceID, headerTraceID)
	message, created, err := h.appendAgentMessageWithCard(ctx, userID, sessionID, content, idempotencyKey, sourceType, sourceID, traceID, messageCard)
	if err != nil {
		return nil, err
	}
	message["created"] = created
	if created {
		messageID, _ := message["message_id"].(string)
		h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
			"action":               "agent_message_projected",
			"session_id":           sessionID,
			"assistant_message_id": messageID,
			"sync_path":            "/api/mojing/messages/sync",
		})
	}
	return message, nil
}

func (h *Handler) appendAgentMessageWithCard(
	ctx context.Context,
	userID, sessionID, content, idempotencyKey, sourceType, sourceID, traceID string,
	messageCard map[string]any,
) (map[string]any, bool, error) {
	if sourceType == "business_event" {
		idempotencyKey = sessionID + ":" + idempotencyKey
	}
	cardJSON, err := card.JSON(messageCard)
	if err != nil {
		return nil, false, httpx.InvalidParameter("AGENT_MESSAGE_CARD_INVALID")
	}
	var cardValue any
	if len(cardJSON) > 0 {
		cardValue = string(cardJSON)
	}
	tx, err := h.db.Begin(ctx)
	if err != nil {
		return nil, false, err
	}
	defer tx.Rollback(ctx)

	var deviceID *string
	err = tx.QueryRow(ctx, `
		select device_id::text
		from backend.chat_sessions
		where user_id = $1::uuid and session_id = $2 and status = 'active' and deleted = false
		for update
	`, userID, sessionID).Scan(&deviceID)
	if err == pgx.ErrNoRows {
		return nil, false, httpx.NotFound("CHAT_SESSION_NOT_FOUND")
	}
	if err != nil {
		return nil, false, err
	}
	device := ""
	if deviceID != nil {
		device = *deviceID
	}

	messageCard, cardValue, err = h.syncTaskCardOnAgentMessage(ctx, tx, userID, sessionID, messageCard, cardValue, traceID)
	if err != nil {
		return nil, false, err
	}

	var out map[string]any
	created := false

	existing, found, err := h.loadAgentMessageByIdempotency(ctx, tx, userID, idempotencyKey)
	if err != nil {
		return nil, false, err
	}
	if found {
		if completedDecisionNeedsReoffer(existing, messageCard) {
			cardID, _ := messageCard["card_id"].(string)
			pending, pendingFound, err := h.loadPendingDecisionMessage(ctx, tx, userID, sessionID, cardID)
			if err != nil {
				return nil, false, err
			}
			if pendingFound {
				out = pending
				if err := tx.Commit(ctx); err != nil {
					return nil, false, err
				}
				return out, false, nil
			}
			idempotencyKey = idempotencyKey + ":reoffer:" + uuid.NewString()
		} else {
			out = existing
			if err := tx.Commit(ctx); err != nil {
				return nil, false, err
			}
			return out, false, nil
		}
	}

	var messageSeq int64
	if err := tx.QueryRow(ctx, `
		select coalesce(max(message_seq), 0) + 1 from backend.chat_messages where session_id = $1 and deleted = false
	`, sessionID).Scan(&messageSeq); err != nil {
		return nil, false, err
	}
	messageID := "chat_message_" + hashShort(sessionID+idempotencyKey)
	row := tx.QueryRow(ctx, `
		insert into backend.chat_messages (
		  id, message_id, session_id, message_seq, user_id, device_id,
		  sender_type, message_type, content, task_id, trace_id,
		  source_type, source_id, idempotency_key, card_json,
		  created_at, updated_at, deleted
		) values (
		  $1::uuid, $2, $3, $4, $5::uuid, $6::uuid,
		  'assistant', 'text', $7, $8, $9,
		  $10, $11, $12, $13::jsonb,
		  now(), now(), false
		)
		returning message_id, session_id, message_seq, user_id::text, device_id::text,
		          sender_type, message_type, coalesce(content,''), coalesce(task_id,''), coalesce(trace_id,''),
		          card_json, created_at
	`, uuid.NewString(), messageID, sessionID, messageSeq, userID, nullText(device), content,
		nullText(sourceID), traceID, sourceType, nullText(sourceID), idempotencyKey, cardValue)

	out, err = scanAgentMessageRow(row)
	if err != nil {
		return nil, false, err
	}
	createdAt, _ := out["_created_at"].(time.Time)
	if _, err := tx.Exec(ctx, `
		update backend.chat_sessions
		set last_message_id = $2, last_message_at = $3, updated_at = now()
		where session_id = $1 and deleted = false
	`, sessionID, messageID, createdAt); err != nil {
		return nil, false, err
	}
	delete(out, "_created_at")
	if err := tx.Commit(ctx); err != nil {
		return nil, false, err
	}
	created = true
	return out, created, nil
}

func (h *Handler) syncTaskCardOnAgentMessage(
	ctx context.Context,
	tx pgx.Tx,
	userID, sessionID string,
	messageCard map[string]any,
	cardValue any,
	traceID string,
) (map[string]any, any, error) {
	if messageCard == nil {
		return messageCard, cardValue, nil
	}
	task, ok := messageCard["task"].(map[string]any)
	if !ok {
		return messageCard, cardValue, nil
	}
	taskID, _ := task["task_id"].(string)
	taskID = strings.TrimSpace(taskID)
	if taskID == "" {
		return messageCard, cardValue, nil
	}
	initialStatus, _ := task["status"].(string)
	if initialStatus == "active" || initialStatus == "" {
		initialStatus = "requested"
	}
	domain, _ := messageCard["source_kind"].(string)
	taskType := map[string]string{
		"skincare_cabinet": "cabinet_product_research",
		"skin_diary":       "skin_diary_generation",
		"deep_report":      "deep_research",
	}[domain]
	if domain == "deep_report" {
		domain = "deep_research"
	}
	title, _ := messageCard["title"].(string)
	retryable, _ := task["retryable"].(bool)
	_, err := tx.Exec(ctx, `INSERT INTO backend.backend_tasks
		(id,task_id,user_id,session_id,service_domain,task_type,status,title,progress_percent,retryable,card_json,trace_id,created_at,updated_at,deleted)
		VALUES ($1::uuid,$2,$3,$4,$5,$6,$10,$7,0,$11,CAST($8 AS jsonb),$9,now(),now(),false)
		ON CONFLICT (task_id) DO NOTHING`,
		uuid.NewString(), taskID, userID, sessionID, domain, taskType, title, cardValue, traceID, initialStatus, retryable)
	if err != nil {
		return nil, nil, err
	}
	var ownerUser, ownerStatus string
	var ownerCard []byte
	err = tx.QueryRow(ctx, `
		SELECT user_id::text, status, card_json
		FROM backend.backend_tasks WHERE task_id=$1 AND deleted=false FOR UPDATE
	`, taskID).Scan(&ownerUser, &ownerStatus, &ownerCard)
	if err != nil {
		return nil, nil, err
	}
	if ownerUser != userID {
		return nil, nil, httpx.NotAuthorized("TASK_FORBIDDEN")
	}
	dismissed := card.Dismissed(string(ownerCard))
	if !dismissed && ownerStatus != "completed" && ownerStatus != "failed" && ownerStatus != "cancelled" &&
		(initialStatus == "completed" || initialStatus == "failed" || initialStatus == "cancelled") {
		var updated []byte
		if err := tx.QueryRow(ctx, `
			UPDATE backend.backend_tasks SET status=$2,card_json=jsonb_set(CAST($3 AS jsonb),'{revision}',to_jsonb(coalesce((card_json->>'revision')::bigint,0)+1)),retryable=$4,updated_at=now(),status_changed_at=now()
			WHERE task_id=$1 RETURNING card_json
		`, taskID, initialStatus, cardValue, retryable).Scan(&updated); err != nil {
			return nil, nil, err
		}
		ownerCard = updated
	}
	incomingKind, _ := messageCard["card_kind"].(string)
	if dismissed && incomingKind != "result" {
		return nil, nil, nil
	}
	if !dismissed {
		var current map[string]any
		if json.Unmarshal(ownerCard, &current) == nil && current != nil {
			messageCard = current
			cardValue = string(ownerCard)
		}
	}
	return messageCard, cardValue, nil
}

func (h *Handler) loadAgentMessageByIdempotency(ctx context.Context, tx pgx.Tx, userID, idempotencyKey string) (map[string]any, bool, error) {
	row := tx.QueryRow(ctx, `
		select message_id, session_id, message_seq, user_id::text, device_id::text,
		       sender_type, message_type, coalesce(content,''), coalesce(task_id,''), coalesce(trace_id,''),
		       card_json, created_at
		from backend.chat_messages
		where user_id = $1::uuid and idempotency_key = $2 and deleted = false
		limit 1
	`, userID, idempotencyKey)
	out, err := scanAgentMessageRow(row)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return out, true, nil
}

func (h *Handler) loadPendingDecisionMessage(ctx context.Context, tx pgx.Tx, userID, sessionID, cardID string) (map[string]any, bool, error) {
	row := tx.QueryRow(ctx, `
		select message_id, session_id, message_seq, user_id::text, device_id::text,
		       sender_type, message_type, coalesce(content,''), coalesce(task_id,''), coalesce(trace_id,''),
		       card_json, created_at
		from backend.chat_messages
		where user_id = $1::uuid and session_id = $2 and deleted = false
		  and card_json->>'card_id' = $3
		  and coalesce(card_json->>'selected_option_id', '') = ''
		  and coalesce(card_json->>'decision_status', 'pending') <> 'done'
		order by message_seq desc
		limit 1
	`, userID, sessionID, cardID)
	out, err := scanAgentMessageRow(row)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return out, true, nil
}

type agentRowScanner interface {
	Scan(dest ...any) error
}

func scanAgentMessageRow(row agentRowScanner) (map[string]any, error) {
	var (
		messageID, sessionID, userID, sender, msgType, content, taskID, traceID string
		cardRaw                                                                 []byte
		seq                                                                     int64
		createdAt                                                               time.Time
	)
	var devicePtr *string
	if err := row.Scan(&messageID, &sessionID, &seq, &userID, &devicePtr, &sender, &msgType, &content, &taskID, &traceID, &cardRaw, &createdAt); err != nil {
		return nil, err
	}
	device := ""
	if devicePtr != nil {
		device = *devicePtr
	}
	result := map[string]any{
		"message_id": messageID, "session_id": sessionID, "message_seq": seq,
		"user_id": userID, "device_id": device, "sender_type": sender, "message_type": msgType,
		"content": content, "task_id": taskID, "trace_id": traceID, "created_at": isoTime(createdAt),
		"_created_at": createdAt,
	}
	if raw := strings.TrimSpace(string(cardRaw)); raw != "" && raw != "null" {
		var messageCard map[string]any
		if json.Unmarshal([]byte(raw), &messageCard) == nil && messageCard != nil {
			result["card"] = messageCard
		}
	}
	return result, nil
}

func completedDecisionNeedsReoffer(existing map[string]any, incoming map[string]any) bool {
	if incoming == nil {
		return false
	}
	if kind, _ := incoming["card_kind"].(string); kind != "decision" {
		return false
	}
	if sel, _ := incoming["selected_option_id"].(string); strings.TrimSpace(sel) != "" {
		return false
	}
	if st, _ := incoming["decision_status"].(string); st == "done" {
		return false
	}
	stored, ok := existing["card"].(map[string]any)
	if !ok {
		return false
	}
	if kind, _ := stored["card_kind"].(string); kind != "decision" {
		return false
	}
	sel, _ := stored["selected_option_id"].(string)
	st, _ := stored["decision_status"].(string)
	return strings.TrimSpace(sel) != "" || st == "done"
}
