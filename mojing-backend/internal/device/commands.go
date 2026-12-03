// 文件定位：设备下行控制指令、异步等待、回执落库与 Agent 指令转发（internal/device/commands.go）。
package device

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"io"
	"log/slog"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"strconv"
	"strings"
	"time"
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
	recordID := uuid.Must(uuid.NewV7()).String()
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

var stringField = dbutil.StringField

func (h *Handler) subscribeCommand(commandID string) (<-chan struct{}, func()) {
	ch := make(chan struct{}, 1)
	if h == nil || commandID == "" {
		return ch, func() {}
	}
	h.cmdWaitMu.Lock()
	if h.cmdWaitCh == nil {
		h.cmdWaitCh = make(map[string][]chan struct{})
	}
	h.cmdWaitCh[commandID] = append(h.cmdWaitCh[commandID], ch)
	h.cmdWaitMu.Unlock()

	return ch, func() {
		h.cmdWaitMu.Lock()
		defer h.cmdWaitMu.Unlock()
		list := h.cmdWaitCh[commandID]
		for i, item := range list {
			if item == ch {
				list[i] = list[len(list)-1]
				list = list[:len(list)-1]
				break
			}
		}
		if len(list) == 0 {
			delete(h.cmdWaitCh, commandID)
		} else {
			h.cmdWaitCh[commandID] = list
		}
	}
}

// notifyCommand wakes any goroutines waiting for an update to commandID.
func (h *Handler) notifyCommand(commandID string) {
	if h == nil || commandID == "" {
		return
	}
	h.cmdWaitMu.Lock()
	list := h.cmdWaitCh[commandID]
	delete(h.cmdWaitCh, commandID)
	h.cmdWaitMu.Unlock()

	for _, ch := range list {
		select {
		case ch <- struct{}{}:
		default:
		}
	}
}

// waitCommandTick blocks until an in-process command update arrives, the
// backoff timer fires (advancing interval up to maxInterval), or ctx cancels.
func waitCommandTick(ctx context.Context, waitCh <-chan struct{}, timer *time.Timer, interval *time.Duration, maxInterval time.Duration) bool {
	select {
	case <-ctx.Done():
		return false
	case <-waitCh:
		return true
	case <-timer.C:
		if *interval < maxInterval {
			*interval += 150 * time.Millisecond
			if *interval > maxInterval {
				*interval = maxInterval
			}
		}
		timer.Reset(*interval)
		return true
	}
}

func (h *Handler) applyCommandResponse(ctx context.Context, mqttKey, commandID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	if result == nil {
		result = map[string]any{}
	}
	var recID, deviceID, commandName, recStatus string
	// 查询指令主记录，同时校验可选 mqttKey 归属当前指令对应的 device_id（防跨设备伪造 ACK）。
	err := h.pool.QueryRow(ctx, `
		select dc.id::text, dc.device_id::text, dc.command_name, dc.status
		from backend.device_commands dc
		where dc.command_id=$1 and dc.deleted=false
		  and ($2='' or exists (
		    select 1 from backend.device_mqtt_credentials c
		    where c.device_id=dc.device_id and c.deleted=false and c.mqtt_device_key=$2
		  ))
	`, commandID, mqttKey).Scan(&recID, &deviceID, &commandName, &recStatus)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if command == "" {
		command = commandName
	}
	// 固件升级第一阶段回执：硬件确认收到并开始下载升级包（accepted -> executing）。
	if commandName == "firmware_update" && strings.EqualFold(status, "accepted") {
		return h.firmwareUpdateAccepted(ctx, commandID, deviceID, command, status, message, result, ts)
	}
	// 已处于终态的指令直接幂等返回，避免重复 MQTT QoS 1 投递导致状态回退或重复触发后置逻辑。
	if inSet(recStatus, "ack_success", "ack_failed", "timeout") {
		out, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		out["duplicate"] = true
		if recStatus == "timeout" {
			out["late"] = true
		}
		return out, nil
	}
	if commandName == "firmware_update" && recStatus != "executing" {
		return nil, httpx.Business("FIRMWARE_UPDATE_NOT_ACCEPTED")
	}
	newStatus := "ack_failed"
	var errorCode any = "DEVICE_COMMAND_ACK_FAILED"
	var errorMessage any = nullText(message)
	if strings.EqualFold(status, "success") {
		newStatus = "ack_success"
		errorCode, errorMessage = nil, nil
	}
	responsePayload := map[string]any{"command_id": commandID, "command": command, "status": status, "message": message, "result": result, "timestamp": ts}
	responseJSON, err := json.Marshal(responsePayload)
	if err != nil {
		return nil, err
	}
	// 带时间与状态条件的原子 CAS 更新：同时在 capture_photo 成功时将 result_ready 置为 true。
	tag, err := h.pool.Exec(ctx, `
		update backend.device_commands
		set status=$2, response_payload=$3::jsonb, acked_at=now(),
		    result_ready = case when command_name = 'capture_photo' and $2 = 'ack_success' then true else result_ready end,
		    result_at = case when command_name = 'capture_photo' and $2 = 'ack_success' then coalesce(result_at, now()) else result_at end,
		    error_code=$4, error_message=$5, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
		  and (timeout_at is null or timeout_at > now())
	`, commandID, newStatus, string(responseJSON), errorCode, errorMessage)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		// 若未能更新，说明并发写入了终态或刚好跨越了 timeout_at；补写懒超时后再查询最新状态返回。
		if _, execErr := h.pool.Exec(ctx, `
			update backend.device_commands
			set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out',
			    acked_at=now(), updated_at=now()
			where command_id=$1 and deleted=false
			  and status in ('created','accepted','published','sent','executing')
			  and timeout_at is not null and timeout_at <= now()
		`, commandID); execErr != nil {
			slog.WarnContext(ctx, "device.command.lazy_timeout_failed", "command_id", commandID, "err", execErr)
		}
		out, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		out["duplicate"] = true
		if out["status"] == "timeout" {
			out["late"] = true
		}
		h.notifyCommand(commandID)
		return out, nil
	}
	if newStatus == "ack_success" {
		if syncErr := h.syncRuntimeFromCommandResult(ctx, deviceID, result); syncErr != nil {
			slog.WarnContext(ctx, "device.command.sync_runtime_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
		if commandName == "capture_photo" {
			h.finalizeCaptureAck(ctx, recID, result)
		}
	}
	if commandName == "firmware_update" {
		if syncErr := h.syncFirmwareFromCommandResult(ctx, deviceID, commandID, newStatus, message, result); syncErr != nil {
			slog.WarnContext(ctx, "device.command.sync_firmware_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
	}
	h.notifyCommand(commandID)
	return h.commandStatus(ctx, deviceID, commandID)
}

// firmwareUpdateAccepted 处理 firmware_update 的阶段一 "accepted" 回执：
// 将指令迁移为 executing，并将 timeout_at 延长至当前时间 +10 分钟以容纳硬件下载与刷写固件耗时，
// 同时将设备主表的 ota_status 更新为 'downloading' 并失效设备缓存。
func (h *Handler) firmwareUpdateAccepted(ctx context.Context, commandID, deviceID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	responsePayload := map[string]any{"command_id": commandID, "command": command, "status": status, "message": message, "result": result, "timestamp": ts}
	responseJSON, err := json.Marshal(responsePayload)
	if err != nil {
		return nil, err
	}
	var updatedDevice string
	err = h.pool.QueryRow(ctx, `
		update backend.device_commands
		set status='executing', response_payload=$2::jsonb, acked_at=now(),
		    timeout_at=now()+interval '10 minutes', error_code=null, error_message=null, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent')
		  and (timeout_at is null or timeout_at > now())
		returning device_id::text
	`, commandID, string(responseJSON)).Scan(&updatedDevice)
	if err == nil && updatedDevice != "" {
		if _, execErr := h.pool.Exec(ctx, `
			update backend.devices set ota_status='downloading', last_ota_command_id=$2, updated_at=now()
			where id=$1 and deleted=false
		`, updatedDevice, commandID); execErr != nil {
			slog.WarnContext(ctx, "device.firmware.accepted_ota_update_failed", "device_id", updatedDevice, "command_id", commandID, "err", execErr)
		}
		h.invalidateDeviceCache(ctx, updatedDevice)
	}
	out, err := h.commandStatus(ctx, deviceID, commandID)
	if err != nil {
		return nil, err
	}
	if updatedDevice == "" {
		out["duplicate"] = true
		if out["status"] == "timeout" {
			out["late"] = true
		}
	}
	return out, nil
}

// syncRuntimeFromCommandResult 从指令执行成功的 result 中提取硬件最新音量、亮度、色温百分比，
// 即时回写到 backend.device_state_current 并失效 Redis 缓存，缩短控制指令执行后状态刷新的延迟。
func (h *Handler) syncRuntimeFromCommandResult(ctx context.Context, deviceID string, result map[string]any) error {
	values := map[string]*int{}
	if v, ok := numericResult(result, "current_volume"); ok {
		values["volume_percent"] = &v
	}
	if v, ok := numericResult(result, "current_brightness"); ok {
		values["brightness_percent"] = &v
	}
	if v, ok := numericResult(result, "color_temp_percentage"); ok {
		values["color_temp_percent"] = &v
	}
	if len(values) == 0 {
		return nil
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return err
	}
	_, err := h.pool.Exec(ctx, `
		update backend.device_state_current
		set volume_percent=coalesce($2,volume_percent),
		    brightness_percent=coalesce($3,brightness_percent),
		    color_temp_percent=coalesce($4,color_temp_percent),
		    updated_at=now()
		where device_id=$1 and deleted=false
	`, deviceID, intPtrVal(values["volume_percent"]), intPtrVal(values["brightness_percent"]), intPtrVal(values["color_temp_percent"]))
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

const agentMQTTPublishDelay = 2 * time.Second

// agentCommandReq 描述 mojing_agent 调用 /internal/agent/device-commands 的请求体。
type agentCommandReq struct {
	DeviceID      string         `json:"device_id"`      // 目标设备 UUID（与 device_code 二选一）
	Command       string         `json:"command"`        // 指令名称，须命中 isAgentDeviceCommand 白名单
	CommandID     string         `json:"command_id"`     // 可选的幂等指令 ID，未传时由服务端自动生成
	Params        map[string]any `json:"params"`         // 指令参数映射
	TraceID       string         `json:"trace_id"`       // 智能体侧透传的分布式追踪 ID
	DeviceCode    string         `json:"device_code"`    // 可选的设备短码（如 MJXXXXXXXX）
	OriginChannel string         `json:"origin_channel"` // 可选调用来源通道（"app"=小程序免 2s TTS 防抢话等待，"device"/空=硬件语音保持 2s）
}

// RegisterAgent 将智能体内部控制接口挂载到 /internal/agent 路由组。
func (h *Handler) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/device-commands", h.agentDeviceCommand)
}

// agentDeviceCommand 处理来自 mojing_agent 的设备指令 HTTP 请求。
// 关键并发保护：使用 context.WithoutCancel(c.Request.Context()) 派生 20 秒执行超时上下文，
// 防止因智能体 HTTP 客户端短超时提前断开而中断正在等待硬件回执与超时收口的状态机流程。
func (h *Handler) agentDeviceCommand(c *gin.Context) {
	var req agentCommandReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(c.Request.Context()), 20*time.Second)
	defer cancel()
	traceID := dbutil.FirstText(strings.TrimSpace(req.TraceID), platform.TraceID(c.Request.Context()))
	data, err := h.agentDeviceCommandWork(ctx, req, traceID)
	httpx.JSON(c, data, err)
}

// agentDeviceCommandWork 执行完整的智能体指令解析、属主校验、参数补全、延迟发布与同步等待 ACK 流程。
func (h *Handler) agentDeviceCommandWork(ctx context.Context, req agentCommandReq, traceID string) (gin.H, error) {
	command := strings.TrimSpace(req.Command)
	if !isAgentDeviceCommand(command) {
		return nil, httpx.InvalidParameter("AGENT_COMMAND_UNSUPPORTED")
	}
	deviceID := strings.TrimSpace(req.DeviceID)
	if deviceID == "" {
		var err error
		deviceID, err = h.resolveDeviceID(ctx, "", strings.TrimSpace(req.DeviceCode))
		if err != nil {
			return nil, err
		}
	}
	if err := h.ensureDeviceExists(ctx, deviceID); err != nil {
		return nil, err
	}
	params, err := h.prepareAgentCommandParams(ctx, deviceID, command, req.Params)
	if err != nil {
		return nil, err
	}
	// 智能体仅允许操作当前已被真实用户绑定的设备。
	owner, err := h.ActiveBindingOwner(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if owner == "" {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}
	if err := h.ensureAgentDeviceNotOffline(ctx, deviceID); err != nil {
		return nil, err
	}
	commandID := strings.TrimSpace(req.CommandID)
	if commandID == "" {
		commandID = fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), randomToken()[:8])
	}
	if shouldDelayAgentMQTTPublish(req.OriginChannel) {
		if err := waitAgentMQTTPublishDelay(ctx); err != nil {
			return nil, err
		}
	}
	rec, err := h.createCommand(ctx, commandID, deviceID, owner, "agent", command, params, traceID, true)
	if err != nil {
		// 若下发报错但数据库已落盘为 publish_failed，则作为结构化终态结果返回给 Agent，方便 LLM 准确告知用户原因。
		if status, statusErr := h.commandStatus(ctx, deviceID, commandID); statusErr == nil {
			if st, _ := status["status"].(string); st == "publish_failed" {
				return status, nil
			}
		}
		return nil, err
	}
	return h.waitAgentCommandResult(ctx, deviceID, rec.CommandID, command, traceID)
}

// isAgentDeviceCommand 限制智能体可触发的控制指令白名单（禁止 firmware_update、user_unbind 等高危指令）。
func isAgentDeviceCommand(command string) bool {
	switch strings.TrimSpace(command) {
	case "volume_up", "volume_down", "volume_set",
		"light_brightness_up", "light_brightness_down", "light_brightness_set",
		"light_color_temp", "light_preset_mode", "set_idle_timeout", "capture_photo", "leaveRoom":
		return true
	default:
		return false
	}
}

// prepareAgentCommandParams 拷贝并自动补全特定指令的默认参数，随后执行 validateCommand 全量校验：
//   - capture_photo: 若未指定清晰度 quality，默认设为 "medium"；
//   - leaveRoom: 若未传 room_id，自动从 device_rtc_rooms 查询该设备最近一条 active 房间；若未传 reason，默认设为 "agent_user_request"。
func (h *Handler) prepareAgentCommandParams(ctx context.Context, deviceID, command string, input map[string]any) (map[string]any, error) {
	params := map[string]any{}
	for k, v := range input {
		params[k] = v
	}
	if command == "capture_photo" {
		if q, _ := params["quality"].(string); strings.TrimSpace(q) == "" {
			params["quality"] = "medium"
		}
	}
	if command == "leaveRoom" {
		roomID, _ := params["room_id"].(string)
		roomID = strings.TrimSpace(roomID)
		if roomID == "" {
			err := h.pool.QueryRow(ctx, `
				select room_id from backend.device_rtc_rooms
				where device_id=$1 and room_status='active' and deleted=false
				order by created_at desc limit 1
			`, deviceID).Scan(&roomID)
			if errors.Is(err, pgx.ErrNoRows) {
				return nil, httpx.NotFound("RTC_ACTIVE_ROOM_NOT_FOUND")
			}
			if err != nil {
				return nil, err
			}
		}
		params["room_id"] = roomID
		if r, _ := params["reason"].(string); strings.TrimSpace(r) == "" {
			params["reason"] = "agent_user_request"
		}
	}
	return params, validateCommand(command, params)
}

// shouldDelayAgentMQTTPublish 判断是否需要 2 秒硬件 TTS 防抢话缓冲：
// 小程序远程控制（origin_channel="app"）无镜面语音播报抢话问题，直接免等待即时下发 MQTT。
func shouldDelayAgentMQTTPublish(originChannel string) bool {
	return !strings.EqualFold(strings.TrimSpace(originChannel), "app")
}

// ensureAgentDeviceNotOffline 当设备在 device_state_current 中明确标记为 offline 或 disconnected 时立即快失败，
// 避免在已知离线设备上空等 15 秒 MQTT ACK 超时。
func (h *Handler) ensureAgentDeviceNotOffline(ctx context.Context, deviceID string) error {
	if h.pool == nil {
		return nil
	}
	var onlineState, mqttState string
	err := h.pool.QueryRow(ctx, `
		select coalesce(online_state, 'unknown'), coalesce(mqtt_state, 'unknown')
		from backend.device_state_current
		where device_id=$1 and deleted=false
		limit 1
	`, deviceID).Scan(&onlineState, &mqttState)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	if strings.EqualFold(onlineState, "offline") || strings.EqualFold(mqttState, "disconnected") {
		return httpx.Business("DEVICE_OFFLINE")
	}
	return nil
}

// waitAgentMQTTPublishDelay 等待固定的发布缓冲延迟（支持响应 ctx.Done() 提前取消并释放 Timer）。
func waitAgentMQTTPublishDelay(ctx context.Context) error {
	if agentMQTTPublishDelay <= 0 {
		return nil
	}
	timer := time.NewTimer(agentMQTTPublishDelay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

// waitAgentCommandResult 以 100ms 为周期轮询数据库中的指令执行状态，直到进入终态或超出 timeout_at。
//
// 特殊放行条件：
//   - 对于 capture_photo，即使 status 已成为 ack_success，仍需等待 result_ready=true 且 photo_url 非空才返回，
//     确保 Agent 拿到可直接访问或用于多模态识图的照片地址；
//   - 到达 deadline 后尝试调用 commandTimeout 执行 CAS 超时标记；若并发时刻刚好收到硬件回执导致 CAS 未命中，
//     会回查一次 latest 状态以避免误报超时错误。
func (h *Handler) waitAgentCommandResult(ctx context.Context, deviceID, commandID, command, traceID string) (gin.H, error) {
	var deadline time.Time
	err := h.pool.QueryRow(ctx, `
		select timeout_at
		from backend.device_commands
		where command_id=$1 and device_id=$2 and source='agent' and deleted=false
	`, commandID, deviceID).Scan(&deadline)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("AGENT_DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if deadline.IsZero() {
		deadline = time.Now().Add(15 * time.Second)
	}
	interval := 150 * time.Millisecond
	const maxInterval = 1 * time.Second
	timer := time.NewTimer(interval)
	defer timer.Stop()
	for {
		waitCh, unsubscribe := h.subscribeCommand(commandID)
		result, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			unsubscribe()
			return nil, err
		}
		status, _ := result["status"].(string)
		switch status {
		case "ack_success":
			ready, _ := result["result_ready"].(bool)
			photoURL, _ := result["photo_url"].(string)
			if command != "capture_photo" || (ready && strings.TrimSpace(photoURL) != "") {
				unsubscribe()
				return result, nil
			}
		case "ack_failed", "timeout", "publish_failed":
			unsubscribe()
			return result, nil
		}
		if !time.Now().Before(deadline) {
			unsubscribe()
			_, timeoutErr := h.commandTimeout(ctx, commandID, traceID)
			if timeoutErr != nil {
				// 并发容错：commandTimeout 返回 NotFound 往往意味着硬件刚巧在此时提交了 ack，复查最新终态。
				latest, latestErr := h.commandStatus(ctx, deviceID, commandID)
				if latestErr != nil {
					return nil, timeoutErr
				}
				if st, _ := latest["status"].(string); inSet(st, "ack_success", "ack_failed", "timeout", "publish_failed") {
					return latest, nil
				}
				return nil, timeoutErr
			}
			return h.commandStatus(ctx, deviceID, commandID)
		}
		ok := waitCommandTick(ctx, waitCh, timer, &interval, maxInterval)
		unsubscribe()
		if !ok {
			return nil, ctx.Err()
		}
	}
}
