package device

import (
	"context"
	"encoding/json"
	"errors"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

func (h *Handler) applyCommandResponse(ctx context.Context, mqttKey, commandID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	if result == nil {
		result = map[string]any{}
	}
	var recID, deviceID, commandName, recStatus, userID, source, deviceCode, topic string
	var qos int
	err := h.pool.QueryRow(ctx, `
		select dc.id::text, dc.device_id::text, dc.command_name, dc.status, coalesce(dc.user_id::text,''),
		       coalesce(dc.source,''), coalesce(d.device_code,''),
		       coalesce(dc.mqtt_topic,''), coalesce(dc.mqtt_qos,1)
		from backend.device_commands dc
		left join backend.devices d on d.id=dc.device_id and d.deleted=false
		where dc.command_id=$1 and dc.deleted=false
		  and ($2='' or exists (
		    select 1 from backend.device_mqtt_credentials c
		    where c.device_id=dc.device_id and c.deleted=false and c.mqtt_device_key=$2
		  ))
	`, commandID, mqttKey).Scan(&recID, &deviceID, &commandName, &recStatus, &userID, &source, &deviceCode, &topic, &qos)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if command == "" {
		command = commandName
	}
	if commandName == "firmware_update" && strings.EqualFold(status, "accepted") {
		return h.firmwareUpdateAccepted(ctx, commandID, deviceID, command, status, message, result, ts)
	}
	if isIn(recStatus, "ack_success", "ack_failed", "timeout") {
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
	responseJSON, _ := json.Marshal(responsePayload)
	tag, err := h.pool.Exec(ctx, `
		update backend.device_commands
		set status=$2, response_payload=$3::jsonb, acked_at=now(),
		    error_code=$4, error_message=$5, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
		  and (timeout_at is null or timeout_at > now())
	`, commandID, newStatus, string(responseJSON), errorCode, errorMessage)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		_, _ = h.pool.Exec(ctx, `
			update backend.device_commands
			set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out',
			    acked_at=now(), updated_at=now()
			where command_id=$1 and deleted=false
			  and status in ('created','accepted','published','sent','executing')
			  and timeout_at is not null and timeout_at <= now()
		`, commandID)
		out, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		out["duplicate"] = true
		if out["status"] == "timeout" {
			out["late"] = true
		}
		return out, nil
	}
	if newStatus == "ack_success" {
		_ = h.syncRuntimeFromCommandResult(ctx, deviceID, result)
	}
	if commandName == "firmware_update" {
		_ = h.syncFirmwareFromCommandResult(ctx, deviceID, commandID, newStatus, message, result)
	}
	_ = recID
	_ = userID
	_ = source
	_ = deviceCode
	_ = topic
	_ = qos
	return h.commandStatus(ctx, deviceID, commandID)
}

func (h *Handler) firmwareUpdateAccepted(ctx context.Context, commandID, deviceID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	responsePayload := map[string]any{"command_id": commandID, "command": command, "status": status, "message": message, "result": result, "timestamp": ts}
	responseJSON, _ := json.Marshal(responsePayload)
	var updatedDevice string
	err := h.pool.QueryRow(ctx, `
		update backend.device_commands
		set status='executing', response_payload=$2::jsonb, acked_at=now(),
		    timeout_at=now()+interval '10 minutes', error_code=null, error_message=null, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent')
		  and (timeout_at is null or timeout_at > now())
		returning device_id::text
	`, commandID, string(responseJSON)).Scan(&updatedDevice)
	if err == nil && updatedDevice != "" {
		_, _ = h.pool.Exec(ctx, `
			update backend.devices set ota_status='downloading', last_ota_command_id=$2, updated_at=now()
			where id=$1 and deleted=false
		`, updatedDevice, commandID)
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
	return err
}
