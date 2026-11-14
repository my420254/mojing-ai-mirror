package device

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

type createCommandReq struct {
	CommandID string         `json:"command_id"`
	Command   string         `json:"command"`
	Data      map[string]any `json:"data"`
}

type commandRecord struct {
	ID          string
	CommandID   string
	DeviceID    string
	UserID      string
	CommandName string
	Status      string
	Published   bool
	MQTTTopic   string
	MQTTQOS     int
	Downlink    map[string]any
}

func (h *Handler) createDeviceCommand(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.ensureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var body createCommandReq
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	command := strings.TrimSpace(body.Command)
	if command == "user_unbind" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("DEVICE_COMMAND_INVALID"))
		return
	}
	if strings.TrimSpace(body.CommandID) == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("DEVICE_COMMAND_ID_REQUIRED"))
		return
	}
	params := body.Data
	if params == nil {
		params = map[string]any{}
	}
	if err := validateCommand(command, params); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	rec, err := h.createCommand(ctx, body.CommandID, deviceID, user.UserID, bindSource(user.Platform), command, params, c.GetHeader("X-Trace-Id"), true)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"command_id": rec.CommandID,
		"status":     "accepted",
		"downlink":   gin.H{"topic": rec.MQTTTopic, "qos": rec.MQTTQOS, "payload": rec.Downlink},
	}, nil)
}

func (h *Handler) getDeviceCommand(c *gin.Context) {
	deviceID := c.Param("device_id")
	commandID := c.Param("command_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.ensureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	data, err := h.commandStatus(ctx, deviceID, commandID)
	httpx.AppJSON(c, data, err)
}

func (h *Handler) createCommand(ctx context.Context, requestedCommandID, deviceID, userID, source, command string, params map[string]any, traceID string, markSent bool) (*commandRecord, error) {
	if command == "capture_photo" && (h.capturePreparer == nil || !h.capturePreparer.UploadConfigured()) {
		return nil, httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")
	}
	if command == "leaveRoom" {
		roomID, _ := params["room_id"].(string)
		roomID = strings.TrimSpace(roomID)
		var one int
		err := h.pool.QueryRow(ctx, `
			select 1 from backend.device_rtc_rooms
			where device_id=$1 and room_id=$2 and room_status in ('active','closing') and deleted=false
			limit 1
		`, deviceID, roomID).Scan(&one)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, httpx.NotFound("RTC_ACTIVE_ROOM_NOT_FOUND")
		}
		if err != nil {
			return nil, err
		}
	}
	var mqttKey string
	err := h.pool.QueryRow(ctx, `
		select mqtt_device_key
		from backend.device_mqtt_credentials
		where device_id = $1 and credential_status = 'active' and deleted = false
		limit 1
	`, deviceID).Scan(&mqttKey)
	if errors.Is(err, pgx.ErrNoRows) {
		if command == "user_unbind" {
			err = h.pool.QueryRow(ctx, `
				select mqtt_device_key
				from backend.device_mqtt_credentials
				where device_id=$1 and deleted=false and coalesce(mqtt_device_key,'') <> ''
				order by assigned_at desc nulls last
				limit 1
			`, deviceID).Scan(&mqttKey)
		}
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, httpx.NotFound("DEVICE_MQTT_CREDENTIAL_NOT_FOUND")
		}
	}
	if err != nil {
		return nil, err
	}
	commandID := strings.TrimSpace(requestedCommandID)
	if commandID == "" {
		commandID = fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), randomToken()[:8])
	}
	if !validCommandID(commandID) {
		return nil, httpx.InvalidParameter("DEVICE_COMMAND_ID_INVALID")
	}
	topic := fmt.Sprintf("$iot/%s/user/command", mqttKey)
	publishParams := map[string]any{}
	for k, v := range params {
		if command == "capture_photo" && (k == "upload_url" || k == "photo_id" || k == "media_asset_id") {
			continue
		}
		publishParams[k] = v
	}
	paramsJSON, err := json.Marshal(params)
	if err != nil {
		return nil, err
	}
	status := "accepted"
	recordID := uuid.NewString()
	tag, err := h.pool.Exec(ctx, `
		insert into backend.device_commands
		  (id, command_id, device_id, user_id, source, command_name, request_params, response_payload,
		   status, mqtt_topic, mqtt_qos, published_at, timeout_at, trace_id)
		values ($1,$2,$3,$4,$5,$6,$7::jsonb,'{}'::jsonb,$8,$9,1,null,now() + interval '15 seconds',$10)
		on conflict do nothing
	`, recordID, commandID, deviceID, nullText(userID), source, command, string(paramsJSON), status, topic, nullText(traceID))
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		existing, err := h.existingCommand(ctx, commandID, deviceID, userID, command, string(paramsJSON))
		if err != nil {
			return nil, err
		}
		if existing == nil {
			return nil, httpx.Business("DEVICE_COMMAND_ID_CONFLICT")
		}
		if !markSent || existing.Published || !inSet(existing.Status, "accepted", "publish_failed", "timeout") {
			return existing, nil
		}
		tag, err = h.pool.Exec(ctx, `
			update backend.device_commands
			set status = 'accepted',
			    error_code = null,
			    error_message = null,
			    acked_at = null,
			    timeout_at = now() + interval '15 seconds',
			    trace_id = coalesce($2, trace_id),
			    updated_at = now()
			where id = $1
			  and deleted = false
			  and published_at is null
			  and status in ('accepted', 'publish_failed', 'timeout')
		`, existing.ID, nullText(traceID))
		if err != nil {
			return nil, err
		}
		if tag.RowsAffected() == 0 {
			return h.existingCommand(ctx, commandID, deviceID, userID, command, string(paramsJSON))
		}
		recordID = existing.ID
	}
	if command == "capture_photo" {
		if prepErr := h.attachCaptureUpload(ctx, recordID, commandID, deviceID, userID, publishParams); prepErr != nil {
			if _, updateErr := h.pool.Exec(ctx, `
				update backend.device_commands
				set status = 'publish_failed',
				    error_code = 'CAPTURE_UPLOAD_PREPARE_FAILED',
				    error_message = $2,
				    updated_at = now()
				where id = $1 and deleted = false
			`, recordID, prepErr.Error()); updateErr != nil {
				slog.WarnContext(ctx, "mark capture_photo publish_failed failed", "command_id", commandID, "err", updateErr)
			}
			return nil, prepErr
		}
	}
	if command == "leaveRoom" {
		roomID, _ := params["room_id"].(string)
		if _, updateErr := h.pool.Exec(ctx, `
			update backend.device_rtc_rooms set room_status='closing', updated_at=now()
			where device_id=$1 and room_id=$2 and room_status='active' and deleted=false
		`, deviceID, roomID); updateErr != nil {
			slog.WarnContext(ctx, "mark device_rtc_rooms closing failed", "device_id", deviceID, "room_id", roomID, "err", updateErr)
		}
	}
	payload := map[string]any{
		"cmd": command, "data": publishParams, "timestamp": time.Now().UnixMilli(), "command_id": commandID,
	}
	rec := &commandRecord{
		ID: recordID, CommandID: commandID, DeviceID: deviceID, UserID: userID,
		CommandName: command, Status: status, MQTTTopic: topic, MQTTQOS: 1, Downlink: payload,
	}
	if !markSent {
		return rec, nil
	}
	if err := publishMQTT(ctx, mqttMessage{Topic: topic, QOS: 1, Payload: payload}); err != nil {
		if errors.Is(err, ErrMQTTDisabled) {
			return rec, nil
		}
		if _, updateErr := h.pool.Exec(ctx, `
			update backend.device_commands
			set status = 'publish_failed',
			    error_code = 'DEVICE_MQTT_PUBLISH_FAILED',
			    error_message = $2,
			    updated_at = now()
			where command_id = $1 and deleted = false
		`, commandID, err.Error()); updateErr != nil {
			slog.WarnContext(ctx, "mark mqtt publish_failed failed", "command_id", commandID, "err", updateErr)
		}
		return nil, err
	}
	rec.Status = "sent"
	if _, err := h.pool.Exec(ctx, `
		update backend.device_commands
		set status = 'sent', published_at = now(), error_code = null, error_message = null, updated_at = now()
		where command_id = $1 and deleted = false
	`, commandID); err != nil {
		return nil, err
	}
	return rec, nil
}

func (h *Handler) existingCommand(ctx context.Context, commandID, deviceID, userID, command, paramsJSON string) (*commandRecord, error) {
	var id, uid, name, st, topic string
	var qos int
	var reqParams string
	var published bool
	err := h.pool.QueryRow(ctx, `
		select id::text, coalesce(user_id::text,''), command_name, status,
		       coalesce(mqtt_topic,''), coalesce(mqtt_qos,1), request_params::text,
		       (published_at is not null)
		from backend.device_commands
		where command_id = $1 and device_id = $2 and coalesce(user_id::text,'') = $3
		  and command_name = $4 and deleted = false
	`, commandID, deviceID, userID, command).Scan(&id, &uid, &name, &st, &topic, &qos, &reqParams, &published)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	params := map[string]any{}
	_ = json.Unmarshal([]byte(reqParams), &params)
	want := map[string]any{}
	_ = json.Unmarshal([]byte(paramsJSON), &want)
	compare := map[string]any{}
	for k, v := range params {
		if command == "capture_photo" && (k == "object_key" || k == "photo_url") {
			continue
		}
		compare[k] = v
	}
	actualJSON, _ := json.Marshal(compare)
	wantJSON, _ := json.Marshal(want)
	if string(actualJSON) != string(wantJSON) {
		return nil, nil
	}
	return &commandRecord{
		ID: id, CommandID: commandID, DeviceID: deviceID, UserID: uid,
		CommandName: name, Status: st, Published: published, MQTTTopic: topic, MQTTQOS: qos,
		Downlink: map[string]any{"cmd": command, "data": params, "command_id": commandID},
	}, nil
}

func (h *Handler) commandStatus(ctx context.Context, deviceID, commandID string) (gin.H, error) {
	var status, commandName, topic, errCode, errMsg, resultType, assetID, photoURL string
	var qos *int
	var responseJSON string
	var resultReady, published bool
	var createdAt, updatedAt time.Time
	err := h.pool.QueryRow(ctx, `
		select coalesce(dc.status,''), coalesce(dc.command_name,''), coalesce(dc.mqtt_topic,''), dc.mqtt_qos, coalesce(dc.response_payload::text,''),
		       coalesce(dc.error_code,''), coalesce(dc.error_message,''), coalesce(dc.result_type,''), coalesce(dc.result_asset_id::text,''), dc.result_ready,
		       (dc.published_at is not null),
		       coalesce(ma.media_url,''), dc.created_at, dc.updated_at
		from backend.device_commands dc
		left join backend.media_assets ma on ma.id=dc.result_asset_id and ma.deleted=false
		where dc.device_id = $1 and dc.command_id = $2 and dc.deleted = false
	`, deviceID, commandID).Scan(
		&status, &commandName, &topic, &qos, &responseJSON,
		&errCode, &errMsg, &resultType, &assetID, &resultReady, &published,
		&photoURL, &createdAt, &updatedAt,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	var response any = map[string]any{}
	_ = json.Unmarshal([]byte(responseJSON), &response)
	var qosOut any
	if qos != nil {
		qosOut = *qos
	}
	return gin.H{
		"command_id":      commandID,
		"device_id":       deviceID,
		"command":         commandName,
		"status":          status,
		"published":       published,
		"mqtt_topic":      topic,
		"mqtt_qos":        qosOut,
		"response":        response,
		"error_code":      errCode,
		"error_message":   errMsg,
		"result_type":     resultType,
		"result_asset_id": assetID,
		"result_ready":    resultReady,
		"photo_url":       photoURL,
		"created_at":      createdAt.UTC().Format(time.RFC3339Nano),
		"updated_at":      updatedAt.UTC().Format(time.RFC3339Nano),
	}, nil
}

func validateCommand(command string, data map[string]any) error {
	command = strings.TrimSpace(command)
	if command == "" {
		return httpx.InvalidParameter("DEVICE_COMMAND_INVALID")
	}
	switch command {
	case "volume_up", "volume_down", "light_brightness_up", "light_brightness_down":
		return validateIntRange(data, "step", 1, 100)
	case "volume_set", "light_brightness_set":
		return validateIntRange(data, "percentage", 0, 100)
	case "capture_photo":
		if data == nil {
			return nil
		}
		if uploadURL, _ := data["upload_url"].(string); uploadURL != "" && !strings.HasPrefix(uploadURL, "http://") && !strings.HasPrefix(uploadURL, "https://") {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
		if quality, _ := data["quality"].(string); quality != "" && !inSet(quality, "low", "medium", "high") {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
	case "light_color_temp":
		mode, _ := data["mode"].(string)
		_, hasPct := data["percentage"]
		if (mode != "") == hasPct {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
		if mode != "" && !inSet(mode, "cool", "warm", "mixed") {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
		if hasPct {
			return validateIntRange(data, "percentage", 0, 100)
		}
	case "light_preset_mode":
		mode, _ := data["mode"].(string)
		if !inSet(mode, "commute", "energetic", "dating", "streaming", "skincare", "banquet", "makeup_removal", "reading") {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
	case "set_idle_timeout":
		return validateIntRange(data, "minutes", 1, 1440)
	case "firmware_update":
		if data == nil {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
		for _, key := range []string{"firmware_release_id", "version_name", "download_url", "file_md5"} {
			if s, _ := data[key].(string); strings.TrimSpace(s) == "" {
				return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
			}
		}
		if !numericOK(data, "version_code") {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
		if v, ok := numericInt(data, "file_size"); !ok || v <= 0 {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
	case "leaveRoom":
		if strings.TrimSpace(stringField(data, "room_id")) == "" {
			return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
		}
	case "user_unbind":
		if data != nil {
			for k := range data {
				if k != "reason" {
					return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
				}
			}
		}
	default:
		return httpx.InvalidParameter("DEVICE_COMMAND_INVALID")
	}
	return nil
}

func validateIntRange(data map[string]any, key string, min, max int) error {
	if data == nil {
		return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
	}
	v, ok := numericInt(data, key)
	if !ok || v < min || v > max {
		return httpx.InvalidParameter("DEVICE_COMMAND_PARAMS_INVALID")
	}
	return nil
}

func numericInt(data map[string]any, key string) (int, bool) {
	v, ok := data[key]
	if !ok {
		return 0, false
	}
	switch t := v.(type) {
	case float64:
		return int(t), true
	case int:
		return t, true
	case int64:
		return int(t), true
	case json.Number:
		n, err := t.Int64()
		return int(n), err == nil
	case string:
		n, err := strconv.Atoi(strings.TrimSpace(t))
		return n, err == nil
	default:
		return 0, false
	}
}

func numericOK(data map[string]any, key string) bool {
	_, ok := numericInt(data, key)
	return ok
}

func stringField(data map[string]any, key string) string {
	if data == nil {
		return ""
	}
	s, _ := data[key].(string)
	return s
}
