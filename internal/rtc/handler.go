// Package rtc serves device-facing Volc RTC credential routes.
package rtc

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
)

type Handler struct {
	pool    *pgxpool.Pool
	devices *device.Handler
}

func New(pool *pgxpool.Pool, devices *device.Handler) *Handler {
	return &Handler{pool: pool, devices: devices}
}

func (h *Handler) GetCredential(ctx context.Context, req map[string]any, meta device.RequestMeta) (map[string]any, error) {
	authCtx, err := h.devices.AuthenticateDevice(ctx, req, meta)
	if err != nil {
		return nil, err
	}
	appID := strings.TrimSpace(os.Getenv("MOJING_VOLC_RTC_APP_ID"))
	appKey := strings.TrimSpace(os.Getenv("MOJING_VOLC_RTC_APP_KEY"))
	if appID == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_APP_ID_REQUIRED")
	}
	if appKey == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_APP_KEY_REQUIRED")
	}
	owner, err := h.activeBindingOwner(ctx, authCtx.DeviceID)
	if err != nil {
		return nil, err
	}
	if owner == "" {
		return nil, httpx.NotFound("DEVICE_NOT_BOUND")
	}
	audioCodec := strings.ToUpper(firstText(stringField(req, "audio_codec"), "OPUS"))
	roomRecordID := uuid.NewString()
	roomID := "room_" + hashShort(authCtx.DeviceID) + "_" + strings.ToLower(audioCodec)
	rtcUserID := "user_" + hashShort(authCtx.DeviceID)
	botUserID := "bot_" + hashShort(authCtx.DeviceID)
	taskID := "task_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	token, err := generatePermanentRTCToken(appID, appKey, roomID, rtcUserID)
	if err != nil {
		return nil, err
	}
	session, reused, err := h.prepareCredentialSession(ctx, sessionCandidate{
		RecordID: roomRecordID, DeviceID: authCtx.DeviceID, UserID: owner,
		RoomID: roomID, TaskID: taskID, RTCUserID: rtcUserID, BotUserID: botUserID, Token: token,
	}, meta.TraceID)
	if err != nil {
		return nil, err
	}
	if reused {
		token, err = generatePermanentRTCToken(appID, appKey, session.RoomID, session.RTCUserID)
		if err != nil {
			return nil, err
		}
		_, _ = h.pool.Exec(ctx, `
			update backend.device_rtc_rooms
			set rtc_token_hash=$2, trace_id=coalesce($3,trace_id), updated_at=now()
			where id=$1 and room_status='active' and deleted=false
		`, session.RecordID, auth.HashSecret(token), nullText(meta.TraceID))
	}
	return map[string]any{
		"device_id": authCtx.DeviceID, "device_code": authCtx.DeviceCode, "user_id": session.UserID,
		"app_id": appID, "room_id": session.RoomID, "task_id": session.TaskID,
		"user_id_for_rtc": session.RTCUserID, "rtc_user_id": session.RTCUserID,
		"bot_user_id": session.BotUserID, "token": token,
		"room_duration_mode": "explicit_leave", "session_reused": reused, "session_recreated": false,
		"start_voice_chat": map[string]any{},
	}, nil
}

type sessionCandidate struct {
	RecordID, DeviceID, UserID, RoomID, TaskID, RTCUserID, BotUserID, Token string
}

func (h *Handler) prepareCredentialSession(ctx context.Context, candidate sessionCandidate, traceID string) (sessionCandidate, bool, error) {
	var activeID, roomID, taskID, rtcUser, botUser string
	err := h.pool.QueryRow(ctx, `
		select id::text, room_id, task_id, rtc_user_id, bot_user_id
		from backend.device_rtc_rooms
		where device_id=$1 and room_status='active' and deleted=false
		order by created_at desc limit 1
	`, candidate.DeviceID).Scan(&activeID, &roomID, &taskID, &rtcUser, &botUser)
	if err == nil {
		return sessionCandidate{
			RecordID: activeID, DeviceID: candidate.DeviceID, UserID: candidate.UserID,
			RoomID: roomID, TaskID: taskID, RTCUserID: rtcUser, BotUserID: botUser,
		}, true, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return candidate, false, err
	}
	_, err = h.pool.Exec(ctx, `
		insert into backend.device_rtc_rooms
		  (id, device_id, user_id, room_id, task_id, rtc_user_id, bot_user_id, rtc_token_hash,
		   room_status, start_status, start_request, start_response, trace_id)
		values ($1,$2,$3,$4,$5,$6,$7,$8,'active','pending','{}'::jsonb,'{}'::jsonb,$9)
	`, candidate.RecordID, candidate.DeviceID, candidate.UserID, candidate.RoomID, candidate.TaskID,
		candidate.RTCUserID, candidate.BotUserID, auth.HashSecret(candidate.Token), nullText(traceID))
	return candidate, false, err
}

func (h *Handler) activeBindingOwner(ctx context.Context, deviceID string) (string, error) {
	var userID string
	err := h.pool.QueryRow(ctx, `
		select user_id::text from backend.user_device_bindings
		where device_id=$1 and status='active' and deleted=false
		order by bound_at desc limit 1
	`, deviceID).Scan(&userID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", nil
	}
	return userID, err
}

func stringField(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	s, _ := m[key].(string)
	return strings.TrimSpace(s)
}

func firstText(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}

func hashShort(s string) string {
	h := auth.HashSecret(s)
	if len(h) >= 12 {
		return h[:12]
	}
	return h
}

// ensure JSON import used when extending start_request payloads.
var _ = json.Marshal
