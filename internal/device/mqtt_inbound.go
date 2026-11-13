package device

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

func (h *Handler) MQTTPresence(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	if !isIn(online, "online", "offline", "unknown") || !isIn(mqtt, "connected", "disconnected", "error", "unknown") {
		return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	if err := h.upsertDeviceState(ctx, deviceID, online, mqtt, nil); err != nil {
		return nil, err
	}
	if online == "online" && mqtt == "connected" {
		_ = h.markPairingMQTTOnline(ctx, deviceID)
	}
	_ = meta
	return map[string]any{"device_id": deviceID, "online_state": online, "mqtt_state": mqtt}, nil
}

func (h *Handler) MQTTState(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	values := map[string]*int{}
	for _, key := range []string{"battery_percent", "signal_percent", "volume_percent", "brightness_percent", "color_temp_percent"} {
		if _, ok := req[key]; ok && req[key] != nil {
			v := int(intField(req, key))
			if v < 0 || v > 100 {
				return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
			}
			values[key] = &v
		}
	}
	if err := h.upsertDeviceState(ctx, deviceID, online, mqtt, values); err != nil {
		return nil, err
	}
	if online == "online" && mqtt == "connected" {
		_ = h.markPairingMQTTOnline(ctx, deviceID)
	}
	if err := h.syncFirmwareFromStateReport(ctx, deviceID, req); err != nil {
		return nil, err
	}
	snapshot, err := h.deviceSnapshot(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	_ = meta
	return snapshot, nil
}

func (h *Handler) MQTTCommandResponse(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	commandID := reqString(req, "command_id")
	if commandID == "" {
		return nil, httpx.InvalidParameter("DEVICE_COMMAND_RESPONSE_INVALID")
	}
	resp, err := h.applyCommandResponse(ctx, reqString(req, "mqtt_device_key"), commandID,
		reqString(req, "command"), reqString(req, "status"), reqString(req, "message"),
		mapField(req, "result"), intField(req, "timestamp"))
	if err != nil {
		return nil, err
	}
	_ = meta
	return resp, nil
}

func (h *Handler) commandTimeout(ctx context.Context, commandID, traceID string) (map[string]any, error) {
	var deviceID, userID, commandName string
	err := h.pool.QueryRow(ctx, `
		update backend.device_commands
		set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out',
		    acked_at=now(), updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
		  and timeout_at is not null and timeout_at <= now()
		returning device_id::text, coalesce(user_id::text,''), command_name
	`, commandID).Scan(&deviceID, &userID, &commandName)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if commandName == "firmware_update" {
		_ = h.syncFirmwareCommandTimeout(ctx, deviceID, commandID)
	}
	if userID != "" {
		return h.commandStatus(ctx, deviceID, commandID)
	}
	_ = traceID
	return map[string]any{"command_id": commandID, "status": "timeout"}, nil
}

func (h *Handler) upsertDeviceState(ctx context.Context, deviceID, onlineState, mqttState string, values map[string]*int) error {
	if values == nil {
		values = map[string]*int{}
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return err
	}
	_, err := h.pool.Exec(ctx, `
		update backend.device_state_current
		set online_state=$2, mqtt_state=$3,
		    last_connected_at=case when $2='online' then now() else last_connected_at end,
		    last_message_at=now(), reported_at=now(),
		    battery_percent=coalesce($4,battery_percent),
		    signal_percent=coalesce($5,signal_percent),
		    volume_percent=coalesce($6,volume_percent),
		    brightness_percent=coalesce($7,brightness_percent),
		    color_temp_percent=coalesce($8,color_temp_percent),
		    updated_at=now()
		where device_id=$1 and deleted=false
	`, deviceID, onlineState, mqttState,
		intPtrVal(values["battery_percent"]), intPtrVal(values["signal_percent"]),
		intPtrVal(values["volume_percent"]), intPtrVal(values["brightness_percent"]), intPtrVal(values["color_temp_percent"]))
	return err
}

func intPtrVal(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}

func (h *Handler) ensureDeviceState(ctx context.Context, deviceID string) error {
	_, err := h.pool.Exec(ctx, `
		insert into backend.device_state_current (id, device_id, online_state, mqtt_state)
		select gen_random_uuid(), $1, 'unknown', 'unknown'
		where not exists (
		  select 1 from backend.device_state_current where device_id=$1 and deleted=false
		)
	`, deviceID)
	return err
}

func isoTimePtr(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}
