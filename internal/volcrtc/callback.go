// Package volcrtc handles Volcengine RTC HTTP callbacks.
package volcrtc

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"time"
)

type Handler struct {
	db  *pgxpool.Pool
	cfg config.Config
}

func New(db *pgxpool.Pool, cfg config.Config) *Handler {
	return &Handler{db: db, cfg: cfg}
}

func (h *Handler) Register(r gin.IRoutes, basePath string) {
	basePath = strings.TrimRight(strings.TrimSpace(basePath), "/")
	if basePath == "" {
		basePath = "/volc/callback"
	}
	r.GET(basePath+"/status", h.status)
	r.POST(basePath+"/:room_id", h.roomCallback)
	r.POST(basePath+"/:room_id/fc", h.functionCallCallback)
}

func (h *Handler) status(c *gin.Context) {
	c.JSON(200, gin.H{"code": "OK", "message": "ok", "timestamp": time.Now().Format(time.RFC3339Nano)})
}

func (h *Handler) roomCallback(c *gin.Context) {
	h.handleCallback(c, "")
}

func (h *Handler) functionCallCallback(c *gin.Context) {
	h.handleCallback(c, "function_call")
}

func (h *Handler) handleCallback(c *gin.Context, kind string) {
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, 2<<20))
	if err != nil {
		httpx.JSON(c, nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_BODY_INVALID"))
		return
	}
	data, err := h.HandleCallback(c.Request.Context(), CallbackInput{
		RoomID:      c.Param("room_id"),
		ContentType: c.GetHeader("Content-Type"),
		Body:        body,
		TraceID:     platform.TraceID(c.Request.Context()),
		Kind:        kind,
	})
	httpx.JSON(c, data, err)
}

type CallbackInput struct {
	RoomID, ContentType, TraceID, Kind string
	Body                               []byte
}

func (h *Handler) HandleCallback(ctx context.Context, input CallbackInput) (gin.H, error) {
	roomID := strings.TrimSpace(input.RoomID)
	if roomID == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_ROOM_REQUIRED")
	}
	expected := strings.TrimSpace(h.cfg.VolcRTC.CallbackSignature)
	if expected == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_SIGNATURE_REQUIRED")
	}
	payload, eventKind, eventName, signature, err := parseRTCCallback(input)
	if err != nil {
		return nil, err
	}
	if subtle.ConstantTimeCompare([]byte(signature), []byte(expected)) != 1 {
		return nil, httpx.NotAuthorized("VOLC_RTC_CALLBACK_SIGNATURE_INVALID")
	}
	var roomRecordID, deviceID, taskID string
	err = h.db.QueryRow(ctx, `
		select id::text, device_id::text, task_id
		from backend.device_rtc_rooms
		where room_id = $1 and deleted = false
		order by created_at desc
		limit 1`, roomID).Scan(&roomRecordID, &deviceID, &taskID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("RTC_ROOM_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if callbackRoomID := firstNonEmpty(strFromMap(payload, "RoomID"), strFromMap(payload, "RoomId")); callbackRoomID != "" && callbackRoomID != roomID {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_ROOM_MISMATCH")
	}
	if callbackTaskID := firstNonEmpty(strFromMap(payload, "TaskID"), strFromMap(payload, "TaskId")); callbackTaskID != "" && callbackTaskID != taskID {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_TASK_MISMATCH")
	}
	digest := sha256.Sum256(input.Body)
	payloadJSON, _ := json.Marshal(payload)
	if input.Kind != "" {
		eventKind = input.Kind
	}
	_, err = h.db.Exec(ctx, `
		insert into backend.device_rtc_callback_events
		  (id, rtc_room_id, device_id, user_id, room_id, task_id, event_kind, event_name,
		   external_event_time, round_id, signature_valid, payload_sha256, payload, trace_id)
		select $1, r.id, r.device_id, r.user_id, r.room_id, r.task_id, $3, $4, $5, $6, true, $7, $8::jsonb, $9
		from backend.device_rtc_rooms r
		where r.id = $2 and r.deleted = false
		on conflict (room_id, event_kind, payload_sha256) where deleted = false
		do update set updated_at = now(), trace_id = excluded.trace_id`,
		uuid.NewString(), roomRecordID, eventKind, nullText(eventName),
		nullableInt64(int64(jsonNumber(payload, "EventTime"))),
		nullableInt64(int64(jsonNumber(payload, "RoundID"))),
		hex.EncodeToString(digest[:]), string(payloadJSON), nullText(input.TraceID))
	if err != nil {
		return nil, err
	}
	return gin.H{
		"status": "accepted", "event_kind": eventKind, "event_name": eventName,
		"room_id": roomID, "task_id": taskID, "device_id": deviceID,
	}, nil
}

func parseRTCCallback(input CallbackInput) (map[string]any, string, string, string, error) {
	envelope := map[string]any{}
	if err := json.Unmarshal(input.Body, &envelope); err != nil {
		return nil, "", "", "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_BODY_INVALID")
	}
	if strings.EqualFold(strings.TrimSpace(input.Kind), "function_call") {
		signature := firstNonEmpty(strFromMap(envelope, "Signature"), strFromMap(envelope, "signature"))
		delete(envelope, "Signature")
		delete(envelope, "signature")
		return envelope, "function_call", firstNonEmpty(strFromMap(envelope, "Type"), "function_call"), signature, nil
	}
	signature := firstNonEmpty(strFromMap(envelope, "signature"), strFromMap(envelope, "Signature"))
	payload, eventKind, err := unpackRTCCallbackMessage(firstNonEmpty(strFromMap(envelope, "message"), strFromMap(envelope, "Message")))
	if err != nil {
		return nil, "", "", "", err
	}
	eventName := ""
	switch eventKind {
	case "status":
		if stage, ok := payload["Stage"].(map[string]any); ok {
			eventName = strFromMap(stage, "Description")
		}
	case "subtitle":
		eventName = firstNonEmpty(strFromMap(payload, "type"), "subtitle")
	}
	return payload, eventKind, eventName, signature, nil
}

func unpackRTCCallbackMessage(encoded string) (map[string]any, string, error) {
	data, err := base64.StdEncoding.DecodeString(strings.TrimSpace(encoded))
	if err != nil || len(data) < 8 {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_INVALID")
	}
	length := int(binary.BigEndian.Uint32(data[4:8]))
	if length < 0 || len(data) != 8+length {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_LENGTH_INVALID")
	}
	eventKind := ""
	switch string(data[:4]) {
	case "conv":
		eventKind = "status"
	case "subv":
		eventKind = "subtitle"
	default:
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_MAGIC_INVALID")
	}
	payload := map[string]any{}
	if err := json.Unmarshal(data[8:], &payload); err != nil {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_PAYLOAD_INVALID")
	}
	return payload, eventKind, nil
}

func strFromMap(m map[string]any, key string) string {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case string:
			return strings.TrimSpace(t)
		}
	}
	return ""
}

func jsonNumber(m map[string]any, key string) float64 {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case float64:
			return t
		case int:
			return float64(t)
		}
	}
	return 0
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

func nullText(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

func nullableInt64(n int64) any {
	if n <= 0 {
		return nil
	}
	return n
}
