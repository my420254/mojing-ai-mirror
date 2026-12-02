// 本文件（agent_message_projection.go）实现 mojing_agent 业务消息与事件卡片向 Go 聊天域的投影落库：
//  1. projectAgentMessage: 校验 Agent 投影请求（支持纯文本、标准化 card、或 business_event 三种形态），落库并在新建时推送 messages.changed；
//  2. appendAgentMessageWithCard: 在事务内加行锁（chat_sessions FOR UPDATE），联动任务卡片同步（syncTaskCardOnAgentMessage），
//     并处理决策卡片（decision）的重新推卡（reoffer）与幂等去重；
//  3. syncTaskCardOnAgentMessage: 当卡片关联 backend_tasks 时，幂等插入/锁行同步任务状态，尊重用户已关闭（dismissed）状态避免状态回退。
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

// agentMessageReq 表示 Agent 内部投影接口（/chat-messages）及流中业务事件的输入载荷。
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

// projectAgentMessage 校验并投影一条来自 Agent 的消息或事件卡片。
// 支持互斥的两种结构化输入：
//   - Event: 原始业务事件，由 card.FromBusinessEvent 转为标准卡片并自动提取 eventID 作为幂等键、设置 source_type="business_event"；
//   - Card: 已构造卡片，由 card.Normalize 规范化；两者不可同时传（否则返回 AGENT_MESSAGE_AMBIGUOUS）。
//
// 仅当实际创建了新消息（created == true）时，才通过 Centrifuge 推送 agent_message_projected 通知，避免幂等重试触发重复推送。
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
	// 解析可选的 business_event，若存在则覆盖 idempotencyKey 与 sourceType。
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
	// 解析可选的直接传入卡片，不可与 Event 同时出现。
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

// appendAgentMessageWithCard 在单个数据库事务中完成：
//  1. business_event 的幂等键自动拼接 sessionID 前缀（避免跨会话复用 eventID 时冲突）；
//  2. 锁定 chat_sessions 目标行获取设备 ID 并串行化 message_seq；
//  3. 同步关联的 backend_tasks 任务卡片状态（syncTaskCardOnAgentMessage）；
//  4. 按 (user_id, idempotency_key) 检查是否已投递；若既有消息是已完成（done）的决策卡片，而新卡片是新的未决策卡，
//     则先查找该 session 是否已有未决策的 pending 副本（有则直接复用），否则追加 `:reoffer:<uuid>` 后缀重新投递一张新卡片！
//  5. 生成确定性 message_id（"chat_message_" + hashShort(sessionID+idempotencyKey)）落库并更新会话摘要。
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

	// 若卡片关联后台异步任务（card.task.task_id），先同步/对齐 backend.backend_tasks 的状态与卡片版本。
	messageCard, cardValue, err = h.syncTaskCardOnAgentMessage(ctx, tx, userID, sessionID, messageCard, cardValue, traceID)
	if err != nil {
		return nil, false, err
	}

	var out map[string]any
	created := false

	// 幂等检查：是否已存在同 user_id + idempotency_key 的投影消息。
	existing, found, err := h.loadAgentMessageByIdempotency(ctx, tx, userID, idempotencyKey)
	if err != nil {
		return nil, false, err
	}
	if found {
		// 特殊业务状态机：用户此前已经确认过一次该决策卡片（done），但业务事件再次推来一个待选择（pending）卡片时，
		// 允许重开一张新的决策卡片（reoffer）；若当前会话已经存在待选择的同 card_id 卡片则直接返回该 pending 消息。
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
			idempotencyKey = idempotencyKey + ":reoffer:" + uuid.Must(uuid.NewV7()).String()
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
	`, uuid.Must(uuid.NewV7()).String(), messageID, sessionID, messageSeq, userID, nullText(device), content,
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

// syncTaskCardOnAgentMessage 将聊天卡片中附带的任务（task.task_id）与 backend.backend_tasks 表双向对齐：
// 1. 若任务尚不存在，以 ON CONFLICT (task_id) DO NOTHING 幂等建单（"active"/"" 归一为 "requested"，"deep_report" 映射为 "deep_research"）；
// 2. FOR UPDATE 锁定任务行并校验任务归属 userID，防止越权挂载他人任务卡；
// 3. 若任务未被用户关闭（!dismissed）、数据库仍是非终态而新卡片已是终态（completed/failed/cancelled），则推进任务状态并原子递增 card_json.revision；
// 4. 若用户已手动关闭（dismissed）任务卡片且新卡片不是最终 "result" 卡，则剥离卡片只保留文本（return nil, nil, nil）；
// 5. 否则回填数据库中的权威 card_json（保证消息卡片与任务中心展示一致）。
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
		uuid.Must(uuid.NewV7()).String(), taskID, userID, sessionID, domain, taskType, title, cardValue, traceID, initialStatus, retryable)
	if err != nil {
		return nil, nil, err
	}
	var ownerUser, ownerStatus, ownerContentID string
	var ownerCard []byte
	err = tx.QueryRow(ctx, `
		SELECT user_id::text, status, coalesce(content_id, ''), card_json
		FROM backend.backend_tasks WHERE task_id=$1 AND deleted=false FOR UPDATE
	`, taskID).Scan(&ownerUser, &ownerStatus, &ownerContentID, &ownerCard)
	if err != nil {
		return nil, nil, err
	}
	if ownerUser != userID {
		return nil, nil, httpx.NotAuthorized("TASK_FORBIDDEN")
	}
	incomingKind, _ := messageCard["card_kind"].(string)
	var incomingContentID string
	if resMap, ok := messageCard["result"].(map[string]any); ok && resMap != nil {
		incomingContentID, _ = resMap["content_id"].(string)
		if strings.TrimSpace(incomingContentID) == "" {
			incomingContentID, _ = resMap["result_id"].(string)
		}
		incomingContentID = strings.TrimSpace(incomingContentID)
	}
	var ownerCardMap map[string]any
	ownerCardKind := ""
	if len(ownerCard) > 0 && json.Unmarshal(ownerCard, &ownerCardMap) == nil && ownerCardMap != nil {
		ownerCardKind, _ = ownerCardMap["card_kind"].(string)
	}
	dismissed := card.Dismissed(string(ownerCard))
	ownerNonTerminal := ownerStatus != "completed" && ownerStatus != "failed" && ownerStatus != "cancelled"
	incomingTerminal := initialStatus == "completed" || initialStatus == "failed" || initialStatus == "cancelled" || incomingKind == "result"
	needsResultPromotion := incomingKind == "result" && incomingContentID != "" && (ownerContentID == "" || ownerCardKind != "result")
	if !dismissed && ((ownerNonTerminal && incomingTerminal) || needsResultPromotion) {
		targetStatus := initialStatus
		if incomingKind == "result" {
			targetStatus = "completed"
		}
		var updated []byte
		if err := tx.QueryRow(ctx, `
			UPDATE backend.backend_tasks
			SET status=$2,
			    content_id=coalesce(nullif($5, ''), content_id),
			    progress_percent=case when $2 = 'completed' then 100 else progress_percent end,
			    card_json=jsonb_set(CAST($3 AS jsonb),'{revision}',to_jsonb(coalesce((card_json->>'revision')::bigint,0)+1)),
			    retryable=$4,
			    updated_at=now(),
			    status_changed_at=now()
			WHERE task_id=$1 RETURNING card_json
		`, taskID, targetStatus, cardValue, retryable, incomingContentID).Scan(&updated); err != nil {
			return nil, nil, err
		}
		ownerCard = updated
		ownerCardMap = nil
		if err := json.Unmarshal(ownerCard, &ownerCardMap); err == nil && ownerCardMap != nil {
			ownerCardKind, _ = ownerCardMap["card_kind"].(string)
		}
	}
	if dismissed && incomingKind != "result" {
		return nil, nil, nil
	}
	if !dismissed && ownerCardMap != nil {
		// 严禁用滞后的 task 卡反向覆盖新送达的终态 result 卡
		if !(incomingKind == "result" && ownerCardKind == "task") {
			messageCard = ownerCardMap
			cardValue = string(ownerCard)
		}
	}
	return messageCard, cardValue, nil
}

// loadAgentMessageByIdempotency 按 (user_id, idempotency_key) 在当前事务内查询已存在的未删除消息。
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

// loadPendingDecisionMessage 在同一会话内查找仍处于未决策状态的同 card_id 最新卡片消息，防止同一张待选卡重复投递多份。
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

// agentRowScanner 抽象 pgx.Row.Scan 接口以复用行扫描逻辑。
type agentRowScanner interface {
	Scan(dest ...any) error
}

// scanAgentMessageRow 将查询出的单行聊天消息扫描并格式化为标准返回字典（含内部字段 _created_at 供更新会话时间）。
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

// completedDecisionNeedsReoffer 判断是否需要为已完成决策的旧卡片重发一张新的待决策卡片：
// 仅当新推卡片是未选、未完成（pending）的 decision 卡片，且数据库已有同幂等键记录的卡片已经选过或为 done 时返回 true。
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
