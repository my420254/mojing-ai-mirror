// 本文件（sessions.go）实现对话会话（chat_sessions）的完整生命周期管理及上下文边界控制：
// 1. 创建会话（createSession / createChatSession），支持关联已绑定硬件设备；
// 2. 分页查询会话列表（listSessions），根据 type 分流到 App 会话表或 Agent 硬件会话视图；
// 3. 软删除会话（deleteSession），并推送 chat_session_deleted 实时事件；
// 4. 重置 Agent 上下文边界（recordBoundary -> IngressClient.RecordBoundary）；
// 5. 会话归属校验（ensureChatSessionOwner）与 Centrifuge 实时消息变更触发（publishMessagesChanged）。
package chat

import (
	"context"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

// createSessionBody 表示创建新对话会话的请求载荷。
type createSessionBody struct {
	Title       string `json:"title"`
	DeviceID    string `json:"device_id"`
	SessionType string `json:"session_type"`
}

// listSessionsQuery 表示分页查询会话列表的 URL 查询参数。
type listSessionsQuery struct {
	PageNo   int `form:"pageNo"`
	PageSize int `form:"pageSize"`
	Type     int `form:"type"`
}

// createSession 处理 POST /api/mojing/chat/sessions，校验可选设备绑定关系后在 DB 创建 active 会话。
func (h *Handler) createSession(c *gin.Context) {
	var body createSessionBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 若会话关联了魔镜设备，先强校验设备已绑定给当前用户，防止越权挂载他人设备。
	if body.DeviceID != "" {
		if err := h.devices.EnsureBound(ctx, user.UserID, body.DeviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	session, err := h.createChatSession(ctx, user.UserID, body.DeviceID, body.SessionType, body.Title, platform.TraceID(ctx))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"session": session}, nil)
}

// listSessions 处理 GET /api/mojing/chat/sessions，规范化分页参数后按会话类型分流查询。
func (h *Handler) listSessions(c *gin.Context) {
	var q listSessionsQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	pageNo := q.PageNo
	if pageNo <= 0 {
		pageNo = 1
	}
	pageSize := q.PageSize
	if pageSize <= 0 {
		pageSize = 20
	}
	// 上限钳位为 100，防止单页过大引发慢查询或大包体传输。
	if pageSize > 100 {
		pageSize = 100
	}
	offset := (pageNo - 1) * pageSize
	userID := auth.Current(c).UserID
	sessionType := sessionTypeFromCode(q.Type)
	// 当 type=1（hardware_dialogue）时，直接查询 agent.* 硬件主对话视图。
	if sessionType == "hardware_dialogue" {
		out, err := h.listAgentHardwareSessions(c.Request.Context(), userID, pageNo, pageSize, offset)
		httpx.AppJSON(c, out, err)
		return
	}
	out, err := h.listAppSessions(c.Request.Context(), userID, sessionType, pageNo, pageSize, offset)
	httpx.AppJSON(c, out, err)
}

// listAppSessions 分页查询指定用户的 App 侧会话列表，并左连接最后一条有效消息作为摘要预览。
func (h *Handler) listAppSessions(ctx context.Context, userID, sessionType string, pageNo, pageSize, offset int) (gin.H, error) {
	var total int
	if err := h.db.QueryRow(ctx, `
		select count(1)
		from backend.chat_sessions
		where user_id = $1::uuid and session_type = $2 and status = 'active' and deleted = false
	`, userID, sessionType).Scan(&total); err != nil {
		return nil, err
	}
	rows, err := h.db.Query(ctx, `
		select s.session_id, coalesce(s.title, '') as title, coalesce(s.session_type, '') as session_type,
		       coalesce(s.status, '') as status, coalesce(s.device_id::text, '') as device_id,
		       s.created_at, s.updated_at, s.last_message_at,
		       coalesce(m.message_type, '') as last_message_type, coalesce(m.content, '') as last_message_content,
		       m.created_at as last_message_send_time
		from backend.chat_sessions s
		left join backend.chat_messages m
		  on m.message_id = s.last_message_id and m.deleted = false
		where s.user_id = $1::uuid and s.session_type = $2 and s.status = 'active' and s.deleted = false
		order by coalesce(s.last_message_at, s.updated_at, s.created_at) desc
		limit $3 offset $4
	`, userID, sessionType, pageSize, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := make([]map[string]any, 0)
	for rows.Next() {
		var (
			sessionID, title, stype, status, deviceID string
			createdAt, updatedAt                      time.Time
			lastMessageAt, lastSend                   *time.Time
			lastType, lastContent                     string
		)
		if err := rows.Scan(&sessionID, &title, &stype, &status, &deviceID, &createdAt, &updatedAt, &lastMessageAt,
			&lastType, &lastContent, &lastSend); err != nil {
			return nil, err
		}
		// 同时输出 snake_case 与 camelCase 键名，兼容历史 HotGo 小程序客户端与新版客户端。
		item := map[string]any{
			"session_id": sessionID, "sessionId": sessionID,
			"title": title, "session_type": stype, "type": sessionTypeCode(stype),
			"status": 0, "device_id": deviceID, "deviceId": deviceID,
			"created_at": isoTime(createdAt), "createTime": isoTime(createdAt),
			"updated_at": isoTime(updatedAt), "updateTime": isoTime(updatedAt),
		}
		if lastSend != nil {
			item["lastMessage"] = map[string]any{
				"content": lastContent, "messageType": lastType, "sendTime": isoTimePtr(lastSend),
			}
			item["last_message"] = item["lastMessage"]
		}
		list = append(list, item)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return gin.H{"list": list, "total": total, "pageNo": pageNo, "pageSize": pageSize}, nil
}

// deleteSession 处理 DELETE /api/mojing/chat/sessions/:session_id，执行逻辑软删除并推送多端同步事件。
func (h *Handler) deleteSession(c *gin.Context) {
	var uri sessionURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 通过 where user_id = $1 保证越权防护，且仅能删除处于 active 且未删除的会话。
	tag, err := h.db.Exec(ctx, `
		update backend.chat_sessions
		set status = 'deleted', deleted = true, updated_at = now()
		where user_id = $1::uuid and session_id = $2 and status = 'active' and deleted = false
	`, user.UserID, uri.SessionID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if tag.RowsAffected() == 0 {
		httpx.AppJSON(c, nil, httpx.NotFound("CHAT_SESSION_NOT_FOUND"))
		return
	}
	// 通知用户其他在线端刷新会话/消息状态。
	h.publishMessagesChanged(ctx, user.UserID, uri.SessionID, platform.TraceID(ctx), map[string]any{
		"action": "chat_session_deleted", "session_id": uri.SessionID, "sync_path": "/api/mojing/messages/sync",
	})
	httpx.AppJSON(c, gin.H{"deleted": true, "session_id": uri.SessionID}, nil)
}

// recordBoundary 处理 POST /api/mojing/chat/sessions/:session_id/boundary，
// 先校验会话归属权，再调用 Agent 边界接口清空该会话的短期记忆窗口。
func (h *Handler) recordBoundary(c *gin.Context) {
	var uri sessionURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.ensureChatSessionOwner(ctx, user.UserID, uri.SessionID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	res, err := h.ingress.RecordBoundary(ctx, agent.BoundaryReq{
		SessionID: uri.SessionID,
		UserID:    user.UserID,
		TraceID:   platform.TraceID(ctx),
	})
	if err != nil {
		httpx.AppJSON(c, nil, mapBoundaryErr(err))
		return
	}
	httpx.AppJSON(c, gin.H{"ok": true, "session_id": uri.SessionID, "boundary": res}, nil)
}

// mapBoundaryErr 将 agent.IngressClient 返回的文本错误映射为标准化 httpx.Business 错误码，方便前端提示。
func mapBoundaryErr(err error) error {
	msg := err.Error()
	switch {
	case strings.Contains(msg, "MOJING_AGENT_BASE_URL_REQUIRED"):
		return httpx.Business("MOJING_AGENT_BASE_URL_REQUIRED")
	case strings.Contains(msg, "AGENT_BOUNDARY_UNAVAILABLE"):
		return httpx.Business("AGENT_BOUNDARY_UNAVAILABLE")
	case strings.Contains(msg, "AGENT_BOUNDARY_REJECTED"):
		return httpx.Business("AGENT_BOUNDARY_REJECTED")
	case strings.Contains(msg, "AGENT_BOUNDARY_INVALID_RESPONSE"):
		return httpx.Business("AGENT_BOUNDARY_INVALID_RESPONSE")
	default:
		return err
	}
}

// createChatSession 在 backend.chat_sessions 插入一条新会话记录并返回统一视图字典。
func (h *Handler) createChatSession(ctx context.Context, userID, deviceID, sessionType, title, traceID string) (map[string]any, error) {
	sessionID := "chat_session_" + hashShort(userID+time.Now().String()+randomToken())
	sessionType = firstText(sessionType, "app_chat")
	title = firstText(title, "New chat")
	var createdAt time.Time
	err := h.db.QueryRow(ctx, `
		insert into backend.chat_sessions (
		  id, session_id, user_id, device_id, session_type, title, status, trace_id,
		  created_at, updated_at, deleted
		) values (
		  $1::uuid, $2, $3::uuid, $4::uuid, $5, $6, 'active', $7, now(), now(), false
		)
		returning created_at
	`, uuid.Must(uuid.NewV7()).String(), sessionID, userID, nullText(deviceID), sessionType, title, traceID).Scan(&createdAt)
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"session_id": sessionID, "user_id": userID, "device_id": nullText(deviceID),
		"session_type": sessionType, "title": title, "status": "active",
		"created_at": isoTime(createdAt), "trace_id": traceID,
	}, nil
}

// ensureChatSessionOwner 校验指定 session_id 确实属于 userID 且处于未删除的 active 状态，否则返回 404 CHAT_SESSION_NOT_FOUND。
func (h *Handler) ensureChatSessionOwner(ctx context.Context, userID, sessionID string) error {
	var exists bool
	err := h.db.QueryRow(ctx, `
		select exists(
		  select 1 from backend.chat_sessions
		  where user_id = $1::uuid and session_id = $2 and status = 'active' and deleted = false
		)
	`, userID, sessionID).Scan(&exists)
	if err != nil {
		return err
	}
	if !exists {
		return httpx.NotFound("CHAT_SESSION_NOT_FOUND")
	}
	return nil
}

// publishMessagesChanged 向 Centrifuge 用户私有频道（messages）广播 "messages.changed" 事件，
// 推送失败仅记录 Warning 日志，不回滚或阻断主请求链路（Best-Effort 通知）。
func (h *Handler) publishMessagesChanged(ctx context.Context, userID, sessionID, traceID string, data map[string]any) {
	if h.push == nil {
		return
	}
	eventID := "evt_" + uuid.Must(uuid.NewV7()).String()
	if strings.TrimSpace(traceID) == "" {
		traceID = "trace-" + eventID
	}
	msg := push.NewUserEvent(userID, "messages", push.Event{
		EventID:    eventID,
		EventType:  "messages.changed",
		SourceType: "chat_session",
		SourceID:   sessionID,
		TraceID:    traceID,
		OccurredAt: time.Now().UTC().Format(time.RFC3339Nano),
		Data:       data,
	})
	if err := h.push.Publish(ctx, msg); err != nil {
		h.logger.WarnContext(ctx, "messages.changed publish failed", "session_id", sessionID, "err", err)
	}
}
