package device

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

func (h *Handler) deviceSnapshot(ctx context.Context, deviceID string) (map[string]any, error) {
	var code, typ, life, name, fw, online, mqtt string
	var lastConn, lastMsg *time.Time
	var batt, sig, vol, bri, ct *int
	err := h.pool.QueryRow(ctx, `
		select d.device_code, d.device_type, d.lifecycle_status, coalesce(d.display_name,''),
		       coalesce(d.current_firmware_version,''),
		       coalesce(st.online_state,'unknown'), coalesce(st.mqtt_state,'unknown'),
		       st.last_connected_at, st.last_message_at,
		       st.battery_percent, st.signal_percent, st.volume_percent, st.brightness_percent, st.color_temp_percent
		from backend.devices d
		left join backend.device_state_current st on st.device_id=d.id and st.deleted=false
		where d.id=$1 and d.deleted=false
	`, deviceID).Scan(&code, &typ, &life, &name, &fw, &online, &mqtt, &lastConn, &lastMsg, &batt, &sig, &vol, &bri, &ct)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"device_id": deviceID, "device_code": code, "device_type": typ,
		"display_name": name, "lifecycle_state": life, "firmware": fw,
		"runtime": map[string]any{
			"online_state": online, "mqtt_state": mqtt,
			"last_connected_at": isoTimePtr(lastConn), "last_message_at": isoTimePtr(lastMsg),
			"battery_percent": nilInt(batt), "signal_percent": nilInt(sig),
			"volume_percent": nilInt(vol), "brightness_percent": nilInt(bri),
			"color_temp_percent": nilInt(ct),
		},
	}, nil
}

func nilInt(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}
