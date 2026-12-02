// 本文件（hardware_dialogue_project.go）实现硬件魔镜对话轮次向 backend.chat_sessions / backend.chat_messages 的投影入口：
// 1. projectHardwareDialogue: 由 Agent 内部投影接口或设备直连上报接口共同调用，解析设备绑定用户并按顺序写入用户文本、图片、助手文本，最后推送 messages.changed；
// 2. hardwareDialogueSession: 通过 backend.hardware_dialogue_session_links 建立 session_key <-> chat_session_id 的持久化映射；
// 3. DeviceHardwareDialogue: 面向硬件端直连的设备鉴权 HTTP Handler（验证设备令牌后复用投影逻辑）。
package chat

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// hardwareDialogueReq 描述一轮硬件对话投影的输入参数（支持由 Agent 或硬件直接上报）。
type hardwareDialogueReq struct {
	DeviceID         string `json:"device_id"`
	DeviceCode       string `json:"device_code"`
	UserID           string `json:"user_id"`
	OwnerUserID      string `json:"owner_user_id"`
	BindingID        string `json:"binding_id"`
	SessionKey       string `json:"session_key"`
	OriginSessionKey string `json:"origin_session_key"`
	UserText         string `json:"user_text"`
	AssistantText    string `json:"assistant_text"`
	PhotoAssetID     string `json:"photo_asset_id"`
	PhotoURL         string `json:"photo_url"`
	TraceID          string `json:"trace_id"`
}

// projectHardwareDialogue 将一轮硬件端人机交互（用户语音转写文本 + 拍照图片 + 助手回复）投影写入 Go 侧聊天表并触发实时推送。
func (h *Handler) projectHardwareDialogue(ctx context.Context, req hardwareDialogueReq, headerTraceID string) (gin.H, error) {
	// 1. 通过 device_id 或 device_code 解析规范化的设备 UUID。
	deviceID, err := h.devices.ResolveDeviceID(ctx, req.DeviceID, req.DeviceCode)
	if err != nil {
		return nil, err
	}
	// 2. 查询该设备当前处于 active 绑定状态的归属用户与绑定 ID；未绑定或归属漂移（stale ownership）立即拒绝投影（G-SEC-01）。
	userID, activeBindingID, err := h.devices.ActiveDeviceBinding(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if userID == "" {
		return nil, httpx.NotFound("DEVICE_NOT_BOUND")
	}
	claimedOwner := firstText(req.OwnerUserID, req.UserID)
	claimedBinding := strings.TrimSpace(req.BindingID)
	if device.IsStaleDeviceOwnership(userID, activeBindingID, claimedOwner, claimedBinding) {
		return nil, &httpx.Error{
			Kind: "Business Validation Failed",
			Code: "DEVICE_OWNERSHIP_STALE",
			HTTP: http.StatusConflict,
		}
	}
	traceID := firstText(req.TraceID, headerTraceID)
	// 3. 解析或首次创建硬件 session_key 对应的 chat_session_id。
	sessionID, err := h.hardwareDialogueSession(ctx, userID, deviceID, req.SessionKey, req.OriginSessionKey, traceID)
	if err != nil {
		return nil, err
	}
	messageCount := 0
	// 4. 若包含用户文本，先追加一条 sender_type="user", message_type="text" 的消息。
	if userText := strings.TrimSpace(req.UserText); userText != "" {
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "user", "text", userText, "", "", "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	}
	// 5. 若包含拍照图片，优先校验 photo_asset_id 的属主权限并取其 media_url；否则回退使用直传 photo_url。
	if photoAssetID := strings.TrimSpace(req.PhotoAssetID); photoAssetID != "" {
		asset, err := h.media.Asset(ctx, photoAssetID)
		if err != nil {
			return nil, err
		}
		// 越权防护：禁止把其他用户的媒体资产关联到当前设备绑定用户。
		if owner, _ := asset["user_id"].(string); owner != "" && owner != userID {
			return nil, httpx.NotAuthorized("MEDIA_FORBIDDEN")
		}
		mediaURL, _ := asset["media_url"].(string)
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "user", "image", "", photoAssetID, mediaURL, "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	} else if photoURL := strings.TrimSpace(req.PhotoURL); photoURL != "" {
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "user", "image", "", "", photoURL, "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	}
	// 6. 若包含助手回复文本，追加一条 sender_type="assistant", message_type="text" 的消息。
	if assistantText := strings.TrimSpace(req.AssistantText); assistantText != "" {
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "assistant", "text", assistantText, "", "", "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	}
	// 7. 通过 Centrifuge 向小程序端推送 messages.changed 事件，驱动客户端调用 /messages/sync 拉取增量消息。
	h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
		"action": "hardware_dialogue_projected", "session_id": sessionID, "device_id": deviceID,
		"message_count": messageCount, "sync_path": "/api/mojing/messages/sync",
	})
	return gin.H{"session_id": sessionID, "device_id": deviceID, "user_id": userID, "message_count": messageCount}, nil
}

// hardwareDialogueSession 查找或幂等创建硬件 session_key 与 backend.chat_sessions 的绑定关系。
func (h *Handler) hardwareDialogueSession(ctx context.Context, userID, deviceID, sessionKey, originSessionKey, traceID string) (string, error) {
	sessionKey = strings.TrimSpace(sessionKey)
	if sessionKey == "" {
		sessionKey = "device:" + deviceID
	}
	var chatSessionID string
	err := h.db.QueryRow(ctx, `
		select chat_session_id from backend.hardware_dialogue_session_links
		where session_key = $1 and user_id = $2::uuid and deleted = false
	`, sessionKey, userID).Scan(&chatSessionID)
	if err == nil && chatSessionID != "" {
		return chatSessionID, nil
	}
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return "", err
	}
	// 若存在上一任绑定用户遗留的未软删映射行，先将其软删，确保新主人获得完全独立的 chat_session。
	if _, err := h.db.Exec(ctx, `
		update backend.hardware_dialogue_session_links
		set deleted = true, updated_at = now()
		where session_key = $1 and user_id <> $2::uuid and deleted = false
	`, sessionKey, userID); err != nil {
		return "", err
	}
	// 若尚无映射，新建一个类型为 "hardware_dialogue" 的 chat_session 并通过部分唯一索引防并发重复插入。
	session, err := h.createChatSession(ctx, userID, deviceID, "hardware_dialogue", "Hardware dialogue", traceID)
	if err != nil {
		return "", err
	}
	chatSessionID, _ = session["session_id"].(string)
	_, err = h.db.Exec(ctx, `
		insert into backend.hardware_dialogue_session_links (
		  id, session_key, origin_session_key, device_id, user_id, chat_session_id, trace_id,
		  created_at, updated_at, deleted
		) values (
		  $1::uuid, $2, $3, $4::uuid, $5::uuid, $6, $7, now(), now(), false
		)
		on conflict (session_key) where deleted = false do update set
		  origin_session_key = coalesce(nullif($3, ''), backend.hardware_dialogue_session_links.origin_session_key),
		  updated_at = now()
	`, uuid.Must(uuid.NewV7()).String(), sessionKey, originSessionKey, deviceID, userID, chatSessionID, traceID)
	return chatSessionID, err
}

// DeviceHardwareDialogue 供硬件设备直连调用的对话投影 HTTP Handler。
// 先通过设备凭证鉴权（AuthenticateDevice）覆写可信的 DeviceID / DeviceCode，再执行投影逻辑。
func (h *Handler) DeviceHardwareDialogue(c *gin.Context) {
	var req hardwareDialogueReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	meta := device.RequestMeta{
		Authorization: c.GetHeader("Authorization"),
		TraceID:       platform.TraceID(c.Request.Context()),
	}
	authCtx, err := h.devices.AuthenticateDevice(c.Request.Context(), map[string]any{
		"device_id": req.DeviceID, "device_code": req.DeviceCode,
	}, meta)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	// 使用鉴权后的权威设备标识覆盖请求体传入值，防止设备伪造他人 device_id。
	req.DeviceID = authCtx.DeviceID
	req.DeviceCode = authCtx.DeviceCode
	data, err := h.projectHardwareDialogue(c.Request.Context(), req, platform.TraceID(c.Request.Context()))
	httpx.JSON(c, data, err)
}
