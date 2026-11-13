package chat

import (
	"context"
	"errors"
	"io"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

type hardwareDialogueReq struct {
	DeviceID         string `json:"device_id"`
	DeviceCode       string `json:"device_code"`
	SessionKey       string `json:"session_key"`
	OriginSessionKey string `json:"origin_session_key"`
	UserText         string `json:"user_text"`
	AssistantText    string `json:"assistant_text"`
	PhotoAssetID     string `json:"photo_asset_id"`
	PhotoURL         string `json:"photo_url"`
	TraceID          string `json:"trace_id"`
}

func (h *Handler) projectHardwareDialogue(ctx context.Context, req hardwareDialogueReq, headerTraceID string) (gin.H, error) {
	deviceID, err := h.devices.ResolveDeviceID(ctx, req.DeviceID, req.DeviceCode)
	if err != nil {
		return nil, err
	}
	userID, err := h.devices.ActiveBindingOwner(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if userID == "" {
		return nil, httpx.NotFound("DEVICE_NOT_BOUND")
	}
	traceID := firstText(req.TraceID, headerTraceID)
	sessionID, err := h.hardwareDialogueSession(ctx, userID, deviceID, req.SessionKey, req.OriginSessionKey, traceID)
	if err != nil {
		return nil, err
	}
	messageCount := 0
	if userText := strings.TrimSpace(req.UserText); userText != "" {
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "user", "text", userText, "", "", "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	}
	if photoAssetID := strings.TrimSpace(req.PhotoAssetID); photoAssetID != "" {
		asset, err := h.media.Asset(ctx, photoAssetID)
		if err != nil {
			return nil, err
		}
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
	if assistantText := strings.TrimSpace(req.AssistantText); assistantText != "" {
		if _, err := h.appendChatMessageFull(ctx, userID, sessionID, "assistant", "text", assistantText, "", "", "", "", traceID, "", nil); err != nil {
			return nil, err
		}
		messageCount++
	}
	h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
		"action": "hardware_dialogue_projected", "session_id": sessionID, "device_id": deviceID,
		"message_count": messageCount, "sync_path": "/api/mojing/messages/sync",
	})
	return gin.H{"session_id": sessionID, "device_id": deviceID, "user_id": userID, "message_count": messageCount}, nil
}

func (h *Handler) hardwareDialogueSession(ctx context.Context, userID, deviceID, sessionKey, originSessionKey, traceID string) (string, error) {
	sessionKey = strings.TrimSpace(sessionKey)
	if sessionKey == "" {
		sessionKey = "device:" + deviceID
	}
	var chatSessionID string
	err := h.db.QueryRow(ctx, `
		select chat_session_id from backend.hardware_dialogue_session_links
		where session_key = $1 and deleted = false
	`, sessionKey).Scan(&chatSessionID)
	if err == nil && chatSessionID != "" {
		return chatSessionID, nil
	}
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return "", err
	}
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
	`, uuid.NewString(), sessionKey, originSessionKey, deviceID, userID, chatSessionID, traceID)
	return chatSessionID, err
}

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
	req.DeviceID = authCtx.DeviceID
	req.DeviceCode = authCtx.DeviceCode
	data, err := h.projectHardwareDialogue(c.Request.Context(), req, platform.TraceID(c.Request.Context()))
	httpx.JSON(c, data, err)
}
