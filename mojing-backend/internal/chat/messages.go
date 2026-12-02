// 本文件（messages.go）负责消息历史查询、增量同步（messages/sync）、媒体稳定链接重写
// 以及基于 PostgreSQL 事务 + 行锁 + idempotency_key 部分唯一索引的幂等消息落库（appendChatMessageFull）。
package chat

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/card"
	"mojing-backend/internal/httpx"
)

// listMessagesQuery 绑定消息历史查询接口的分页条数参数。
type listMessagesQuery struct {
	PageSize int `form:"pageSize"`
}

// syncBody 表示多端增量同步接口（POST /api/mojing/messages/sync）的请求体。
type syncBody struct {
	// SessionID 目标会话 ID（非空）。
	SessionID string `json:"session_id" binding:"notblank"`
	// AfterSeq 客户端本地已拥有的最大消息序号，仅拉取 message_seq > AfterSeq 的增量消息。
	AfterSeq int64 `json:"after_seq"`
}

// listMessages 处理 GET /api/mojing/chat/sessions/:session_id/messages。
// 默认返回最近 50 条（上限 200），并对结果中的图片/语音 URL 执行稳定链接重写。
func (h *Handler) listMessages(c *gin.Context) {
	var uri sessionURI
	var q listMessagesQuery
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	limit := 50
	if q.PageSize > 0 {
		limit = q.PageSize
	}
	if limit > 200 {
		limit = 200
	}
	// chatMessages 内部已按时间正序（由旧到新）返回；此处按接口契约再次逆序或保持与既有客户端对齐。
	messages, err := h.chatMessages(c.Request.Context(), auth.Current(c).UserID, uri.SessionID, 0, limit)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	h.rewriteMessageURLs(c.Request.Context(), auth.Current(c).UserID, messages)
	// 注意：chatMessages 返回正序，此处调用 reverseMessages 将列表反转为倒序（最新在前），方便小程序倒排聊天列表渲染。
	httpx.AppJSON(c, gin.H{"messages": reverseMessages(messages)}, nil)
}

// syncMessages 处理 POST /api/mojing/messages/sync（通常在收到 Centrifuge messages.changed 事件后触发）。
// 按 after_seq 全量拉取新增消息，直接以时间正序（旧 -> 新）返回，便于客户端顺序追加到本地列表末尾。
func (h *Handler) syncMessages(c *gin.Context) {
	var body syncBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	messages, err := h.chatMessages(c.Request.Context(), auth.Current(c).UserID, body.SessionID, body.AfterSeq, 0)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	h.rewriteMessageURLs(c.Request.Context(), auth.Current(c).UserID, messages)
	httpx.AppJSON(c, gin.H{"messages": messages}, nil)
}

// rewriteMessageURLs 批量收集消息中的 image_url 与 voice_url，调用 media.Stable.Rewrite 一次重写为长期有效的稳定访问链接，
// 避免在循环内逐条查询数据库（消除 N+1 问题）。
func (h *Handler) rewriteMessageURLs(ctx context.Context, userID string, messages []map[string]any) {
	if h.stable == nil || len(messages) == 0 {
		return
	}
	urls := make([]string, 0, len(messages)*2)
	for _, m := range messages {
		if u, _ := m["image_url"].(string); u != "" {
			urls = append(urls, u)
		}
		if u, _ := m["voice_url"].(string); u != "" {
			urls = append(urls, u)
		}
	}
	if len(urls) == 0 {
		return
	}
	// 原地替换 urls 切片中的每个元素，再按收集顺序精确写回各条消息。
	h.stable.Rewrite(ctx, userID, urls)
	i := 0
	for _, m := range messages {
		if u, _ := m["image_url"].(string); u != "" {
			m["image_url"] = urls[i]
			i++
		}
		if u, _ := m["voice_url"].(string); u != "" {
			m["voice_url"] = urls[i]
			i++
		}
	}
}

// chatMessages 查询指定会话在 afterSeq 之后的消息列表（时间正序）。
// 路由分发逻辑：
//   - 首先尝试查询 agent.* 硬件主对话（main:{device_id}）；若命中归属权直接返回硬件消息投影；
//   - 否则校验 backend.chat_sessions 归属权并从 backend.chat_messages 读取 App 对话消息。
func (h *Handler) chatMessages(ctx context.Context, userID, sessionID string, afterSeq int64, limit int) ([]map[string]any, error) {
	if messages, found, err := h.agentHardwareMessages(ctx, userID, sessionID, afterSeq, limit); err != nil {
		return nil, err
	} else if found {
		return messages, nil
	}
	if err := h.ensureChatSessionOwner(ctx, userID, sessionID); err != nil {
		return nil, err
	}
	// 按 message_seq DESC 配合 LIMIT 取最新的 N 条，最后在内存中 reverseMessages 反转为时间正序。
	query := `
		select message_id, session_id, message_seq, user_id::text as user_id, coalesce(device_id::text, '') as device_id,
		       sender_type, message_type, coalesce(content,'') as content, coalesce(media_asset_id::text, '') as media_asset_id,
		       coalesce(image_url,'') as image_url, coalesce(voice_url,'') as voice_url, coalesce(task_id,'') as task_id,
		       coalesce(command_id,'') as command_id, coalesce(trace_id,'') as trace_id, card_json, created_at
		from backend.chat_messages
		where session_id = $1 and user_id = $2::uuid and message_seq > $3 and deleted = false
		order by message_seq desc`
	args := []any{sessionID, userID, afterSeq}
	if limit > 0 {
		query += ` limit $4`
		args = append(args, limit)
	}
	rows, err := h.db.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	messages := make([]map[string]any, 0)
	for rows.Next() {
		var (
			messageID, sid, uid, deviceID, sender, msgType string
			content, mediaID, imageURL, voiceURL           string
			taskID, commandID, traceID                     string
			cardRaw                                        []byte
			seq                                            int64
			createdAt                                      time.Time
		)
		if err := rows.Scan(&messageID, &sid, &seq, &uid, &deviceID, &sender, &msgType, &content, &mediaID,
			&imageURL, &voiceURL, &taskID, &commandID, &traceID, &cardRaw, &createdAt); err != nil {
			return nil, err
		}
		item := map[string]any{
			"message_id": messageID, "session_id": sid, "message_seq": seq, "user_id": uid,
			"device_id": deviceID, "sender_type": sender, "message_type": msgType, "content": content,
			"media_asset_id": mediaID, "image_url": imageURL, "voice_url": voiceURL,
			"task_id": taskID, "command_id": commandID, "trace_id": traceID, "created_at": isoTime(createdAt),
		}
		if raw := strings.TrimSpace(string(cardRaw)); raw != "" && raw != "null" {
			var messageCard map[string]any
			if json.Unmarshal([]byte(raw), &messageCard) == nil && messageCard != nil {
				item["card"] = messageCard
			}
		}
		messages = append(messages, item)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	ordered := reverseMessages(messages)
	h.syncMessageTaskCards(ctx, userID, ordered)
	return ordered, nil
}

// syncMessageTaskCards 用 backend.backend_tasks 权威进度与终态校准聊天消息中的未完结任务卡，
// 确保聊天气泡卡与“查看进度”页及任务中心实时一致（不回退为 0%）。
func (h *Handler) syncMessageTaskCards(ctx context.Context, userID string, messages []map[string]any) {
	if h.db == nil || len(messages) == 0 {
		return
	}
	idSet := map[string]struct{}{}
	var taskIDs []string
	for _, msg := range messages {
		cMap, _ := msg["card"].(map[string]any)
		if cMap == nil {
			continue
		}
		kind, _ := cMap["card_kind"].(string)
		if kind != "task" {
			continue
		}
		tid, _ := msg["task_id"].(string)
		if tid == "" {
			if tMap, ok := cMap["task"].(map[string]any); ok {
				tid, _ = tMap["task_id"].(string)
			}
		}
		tid = strings.TrimSpace(tid)
		if tid == "" {
			continue
		}
		if _, seen := idSet[tid]; !seen {
			idSet[tid] = struct{}{}
			taskIDs = append(taskIDs, tid)
		}
	}
	if len(taskIDs) == 0 {
		return
	}
	rows, err := h.db.Query(ctx, `
		SELECT task_id, status, COALESCE(stage, ''), COALESCE(progress_percent, 0),
		       COALESCE(content_id, ''), COALESCE(result_summary, ''),
		       COALESCE(failure_message, ''), retryable
		FROM backend.backend_tasks
		WHERE user_id = $1::uuid AND task_id = ANY($2::text[]) AND deleted = false`, userID, taskIDs)
	if err != nil {
		return
	}
	defer rows.Close()
	type taskState struct {
		status, stage, contentID, summary, failureMsg string
		progress                                      int
		retryable                                     bool
	}
	states := make(map[string]taskState, len(taskIDs))
	for rows.Next() {
		var tid string
		var st taskState
		if err := rows.Scan(&tid, &st.status, &st.stage, &st.progress, &st.contentID, &st.summary, &st.failureMsg, &st.retryable); err != nil {
			return
		}
		states[tid] = st
	}
	if len(states) == 0 {
		return
	}
	for _, msg := range messages {
		cMap, _ := msg["card"].(map[string]any)
		if cMap == nil {
			continue
		}
		tid, _ := msg["task_id"].(string)
		if tid == "" {
			if tMap, ok := cMap["task"].(map[string]any); ok {
				tid, _ = tMap["task_id"].(string)
			}
		}
		st, ok := states[strings.TrimSpace(tid)]
		if !ok {
			continue
		}
		msg["card"] = card.SyncWithTaskState(
			cMap,
			st.status,
			st.stage,
			tid,
			st.contentID,
			st.summary,
			st.failureMsg,
			st.progress,
			st.retryable,
		)
	}
}

// appendChatMessageFull 在单个数据库事务中幂等、串行安全地向会话追加一条聊天消息：
// 1. 对 backend.chat_sessions 目标行加 FOR UPDATE 行锁，串行化同一会话的序号计算，避免并发写入产生重复 message_seq；
// 2. 利用 (user_id, idempotency_key) WHERE (deleted = false AND idempotency_key IS NOT NULL) 部分唯一索引 + ON CONFLICT DO NOTHING 实现并发幂等去重；
// 3. 若发生幂等冲突（INSERT 未返回 created_at），回查已存在记录并校验 content 是否一致（防止同一 key 被复用发送不同文本）；
// 4. 若插入成功，同步更新 chat_sessions.last_message_id / last_message_at 以便会话列表快速展示摘要。
func (h *Handler) appendChatMessageFull(
	ctx context.Context,
	userID, sessionID, senderType, messageType, content, mediaAssetID, imageURL, voiceURL, commandID, traceID, idempotencyKey string,
	messageCard map[string]any,
) (map[string]any, error) {
	idempotencyKey = strings.TrimSpace(idempotencyKey)
	cardJSON, err := card.JSON(messageCard)
	if err != nil {
		return nil, httpx.InvalidParameter("CHAT_MESSAGE_CARD_INVALID")
	}
	tx, err := h.db.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(ctx)

	// 锁住会话行，防止并发请求读取到相同的 max(message_seq) 造成序号乱序或碰撞。
	var deviceID *string
	err = tx.QueryRow(ctx, `
		select device_id::text
		from backend.chat_sessions
		where user_id = $1::uuid and session_id = $2 and status = 'active' and deleted = false
		for update
	`, userID, sessionID).Scan(&deviceID)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("CHAT_SESSION_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	device := ""
	if deviceID != nil {
		device = *deviceID
	}

	var messageSeq int64
	if err := tx.QueryRow(ctx, `
		select coalesce(max(message_seq), 0) + 1 from backend.chat_messages where session_id = $1 and deleted = false
	`, sessionID).Scan(&messageSeq); err != nil {
		return nil, err
	}
	messageID := "chat_message_" + hashShort(sessionID+senderType+time.Now().String()+randomToken())
	var cardValue any
	if len(cardJSON) > 0 {
		cardValue = string(cardJSON)
	}
	var createdAt time.Time
	// 尝试插入：若 idempotency_key 冲突则静默跳过（Scan 返回 pgx.ErrNoRows）。
	err = tx.QueryRow(ctx, `
		insert into backend.chat_messages (
		  id, message_id, session_id, message_seq, user_id, device_id, sender_type,
		  message_type, content, media_asset_id, image_url, voice_url, command_id, trace_id, idempotency_key, card_json,
		  created_at, updated_at, deleted
		) values (
		  $1::uuid, $2, $3, $4, $5::uuid, $6::uuid, $7,
		  $8, $9, $10::uuid, $11, $12, $13, $14, $15, $16::jsonb, now(), now(), false
		)
		on conflict (user_id, idempotency_key) where (deleted = false and idempotency_key is not null) do nothing
		returning created_at
	`, uuid.Must(uuid.NewV7()).String(), messageID, sessionID, messageSeq, userID, nullText(device), senderType, messageType, content,
		nullText(mediaAssetID), nullText(imageURL), nullText(voiceURL), nullText(commandID), traceID, nullText(idempotencyKey), cardValue,
	).Scan(&createdAt)
	if err == pgx.ErrNoRows {
		// 命中幂等冲突：回查既有消息并校验载荷文本一致性，防止客户端误用相同 idempotency_key 发送不同内容。
		var (
			existingID, existingSession, existingSender, existingType, existingContent string
			existingDevice                                                             *string
			existingSeq                                                                int64
			existingCreated                                                            time.Time
		)
		err = tx.QueryRow(ctx, `
			select message_id, session_id, message_seq, device_id::text, sender_type, message_type, content, created_at
			from backend.chat_messages
			where user_id = $1::uuid and idempotency_key = $2 and deleted = false
			limit 1
		`, userID, idempotencyKey).Scan(&existingID, &existingSession, &existingSeq, &existingDevice, &existingSender, &existingType, &existingContent, &existingCreated)
		if err == pgx.ErrNoRows {
			return nil, httpx.Internal("CHAT_MESSAGE_CONFLICT_UNRESOLVED")
		}
		if err != nil {
			return nil, err
		}
		if existingContent != content {
			return nil, httpx.InvalidParameter("CHAT_IDEMPOTENCY_KEY_CONTENT_MISMATCH")
		}
		dev := ""
		if existingDevice != nil {
			dev = *existingDevice
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, err
		}
		return map[string]any{
			"message_id": existingID, "session_id": existingSession, "message_seq": existingSeq,
			"user_id": userID, "device_id": dev, "sender_type": existingSender, "message_type": existingType,
			"content": existingContent, "created_at": isoTime(existingCreated),
		}, nil
	}
	if err != nil {
		return nil, err
	}
	// 更新会话最新消息指针与活跃时间。
	if _, err := tx.Exec(ctx, `
		update backend.chat_sessions set last_message_id = $2, last_message_at = $3, updated_at = now()
		where session_id = $1 and deleted = false
	`, sessionID, messageID, createdAt); err != nil {
		return nil, err
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, err
	}
	out := map[string]any{
		"message_id": messageID, "session_id": sessionID, "message_seq": messageSeq,
		"user_id": userID, "device_id": device, "sender_type": senderType, "message_type": messageType,
		"content": content, "media_asset_id": mediaAssetID, "image_url": imageURL, "voice_url": voiceURL,
		"command_id": commandID, "trace_id": traceID, "created_at": isoTime(createdAt),
	}
	if len(cardJSON) > 0 {
		out["card"] = messageCard
	}
	return out, nil
}
