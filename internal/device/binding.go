package device

import (
	"context"
	"errors"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// ActiveBindingOwner returns the user_id of the active binding, or "" if unbound.
func (h *Handler) ActiveBindingOwner(ctx context.Context, deviceID string) (string, error) {
	var userID *string
	err := h.pool.QueryRow(ctx, `
		select user_id::text
		from backend.user_device_bindings
		where device_id = $1 and status = 'active' and deleted = false
		order by is_primary desc, bound_at desc
		limit 1
	`, deviceID).Scan(&userID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	if userID == nil {
		return "", nil
	}
	return *userID, nil
}

func (h *Handler) deviceLifecycleState(ctx context.Context, deviceID string) (string, error) {
	var state string
	err := h.pool.QueryRow(ctx, `select lifecycle_status from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&state)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return state, err
}

func (h *Handler) resolveDeviceFromMQTT(ctx context.Context, deviceID, mqttKey string) (string, error) {
	deviceID = strings.TrimSpace(deviceID)
	if deviceID != "" {
		if err := h.ensureDeviceExists(ctx, deviceID); err != nil {
			return "", err
		}
		return deviceID, nil
	}
	mqttKey = strings.TrimSpace(mqttKey)
	if mqttKey == "" {
		return "", httpx.NotFound("DEVICE_NOT_FOUND")
	}
	err := h.pool.QueryRow(ctx, `
		select d.id::text
		from backend.devices d
		join backend.device_mqtt_credentials c on c.device_id=d.id and c.deleted=false
		where c.mqtt_device_key=$1 and d.deleted=false
		order by case when c.credential_status='active' then 0 else 1 end, c.assigned_at desc nulls last
		limit 1
	`, mqttKey).Scan(&deviceID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return deviceID, err
}

func (h *Handler) ensureDeviceExists(ctx context.Context, deviceID string) error {
	var one int
	err := h.pool.QueryRow(ctx, `
		select 1 from backend.devices where id = $1 and deleted = false
	`, deviceID).Scan(&one)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return err
}
