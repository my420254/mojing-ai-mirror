package device

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

func (h *Handler) activateDevice(ctx context.Context, deviceID string) (map[string]any, error) {
	userID, traceID := "", ""
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(ctx)
	if err := lockPairingDevice(ctx, tx, deviceID); err != nil {
		return nil, err
	}
	rows, err := tx.Query(ctx, `
		select user_id::text, coalesce(trace_id,'')
		from backend.device_pairing_sessions
		where device_id=$1 and operation_type='initial' and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
		for update
	`, deviceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var owner, tr string
		if err := rows.Scan(&owner, &tr); err != nil {
			return nil, err
		}
		if userID != "" && userID != owner {
			return nil, httpx.Business("DEVICE_BOUND_CONFLICT")
		}
		userID, traceID = owner, tr
	}
	if err := h.ensureDeviceActivationReady(ctx, deviceID); err != nil {
		return nil, err
	}
	if userID != "" {
		if err := h.ensureUserHasPhone(ctx, userID); err != nil {
			return nil, err
		}
	}
	if _, err := tx.Exec(ctx, `
		update backend.devices
		set lifecycle_status='activated', activated_at=coalesce(activated_at,now()), updated_at=now()
		where id=$1 and deleted=false
	`, deviceID); err != nil {
		return nil, err
	}
	if err := h.markPairingActivated(ctx, deviceID); err != nil {
		return nil, err
	}
	if userID != "" {
		if _, err := h.bindDeviceForUser(ctx, tx, deviceID, userID, "我的魔镜", "app"); err != nil {
			return nil, err
		}
		if err := h.refreshUserDeviceSummaryTx(ctx, tx, userID); err != nil {
			return nil, err
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, err
		}
		if err := h.markPairingBound(ctx, deviceID, userID); err != nil {
			return nil, err
		}
		_ = traceID
		return map[string]any{"device_id": deviceID, "lifecycle_state": "activated"}, nil
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, err
	}
	return map[string]any{"device_id": deviceID, "lifecycle_state": "activated"}, nil
}

func (h *Handler) ensureDeviceActivationReady(ctx context.Context, deviceID string) error {
	state, err := h.deviceLifecycleState(ctx, deviceID)
	if err != nil {
		return err
	}
	if err := rejectTerminalLifecycle(state); err != nil {
		return err
	}
	if err := h.ensureActivationPrerequisites(ctx, deviceID); err != nil {
		return err
	}
	return h.ensureDeviceReachable(ctx, deviceID)
}

func (h *Handler) ensureActivationPrerequisites(ctx context.Context, deviceID string) error {
	var mqttOK bool
	if err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_mqtt_credentials
		  where device_id=$1 and credential_status='active' and deleted=false
		)`, deviceID).Scan(&mqttOK); err != nil {
		return err
	}
	if !mqttOK {
		return httpx.NotFound("DEVICE_MQTT_CREDENTIAL_NOT_FOUND")
	}
	var licenseOK bool
	if err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_licenses
		  where device_id=$1 and license_provider='volc_rtc' and license_status='activated' and deleted=false
		)`, deviceID).Scan(&licenseOK); err != nil {
		return err
	}
	if !licenseOK {
		return httpx.Business("DEVICE_LICENSE_NOT_ACTIVATED")
	}
	return nil
}

func (h *Handler) ensureDeviceReachable(ctx context.Context, deviceID string) error {
	var ok bool
	err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_state_current
		  where device_id=$1 and online_state='online' and mqtt_state='connected' and deleted=false
		)`, deviceID).Scan(&ok)
	if err != nil {
		return err
	}
	if !ok {
		return httpx.Business("DEVICE_OFFLINE")
	}
	return nil
}

func (h *Handler) markPairingActivated(ctx context.Context, deviceID string) error {
	if _, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set activated_at=coalesce(activated_at,now()), updated_at=now()
		where device_id=$1 and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
	`, deviceID); err != nil {
		return err
	}
	return h.refreshPairingProgress(ctx, deviceID)
}

func (h *Handler) markPairingMQTTOnline(ctx context.Context, deviceID string) error {
	if _, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set mqtt_online_at=case when operation_type='reconfigure' then now() else coalesce(mqtt_online_at,now()) end,
		    updated_at=now()
		where device_id=$1 and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
	`, deviceID); err != nil {
		return err
	}
	return h.refreshPairingProgress(ctx, deviceID)
}

func (h *Handler) markPairingDeviceRegistered(ctx context.Context, pairingToken, pairingSessionID, deviceID string) error {
	var id string
	err := h.pool.QueryRow(ctx, `
		update backend.device_pairing_sessions
		set device_id=$3, status='device_registered',
		    device_registered_at=coalesce(device_registered_at,now()), updated_at=now()
		where pairing_token_hash=$1
		  and ($2='' or id=nullif($2,'')::uuid)
		  and expires_at>now() and device_id is null
		  and status in ('pending','wifi_sent') and deleted=false
		returning id::text
	`, auth.HashSecret(pairingToken), pairingSessionID, deviceID).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.InvalidParameter("PAIRING_TOKEN_USED")
	}
	return err
}
