package device

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/httpx"
)

const defaultPairingSessionTTLSeconds = 30 * 60

func randomToken() string {
	buf := make([]byte, 24)
	if _, err := rand.Read(buf); err != nil {
		return strings.ReplaceAll(uuid.NewString(), "-", "")
	}
	return hex.EncodeToString(buf)
}

func bindSource(platform string) string {
	switch strings.TrimSpace(platform) {
	case "wechat_miniprogram", "wechat_miniapp":
		return "miniapp"
	default:
		return "app"
	}
}

func pairingSessionTTLSeconds() int { return defaultPairingSessionTTLSeconds }

func inSet(value string, allowed ...string) bool {
	for _, a := range allowed {
		if value == a {
			return true
		}
	}
	return false
}

func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}

func (h *Handler) ensureUserHasPhone(ctx context.Context, userID string) error {
	var hasPhone bool
	var mobile string
	err := h.pool.QueryRow(ctx, `
		select has_phone_identity, coalesce(mobile,'')
		from backend.users
		where id=$1 and deleted=false
	`, userID).Scan(&hasPhone, &mobile)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if !hasPhone || strings.TrimSpace(mobile) == "" {
		return httpx.Business("USER_PHONE_REQUIRED")
	}
	return nil
}

func (h *Handler) refreshUserDeviceSummary(ctx context.Context, userID string) error {
	_, err := h.pool.Exec(ctx, `
		with active as (
		  select b.*, d.device_code, d.device_type, d.display_name, d.lifecycle_status, d.current_firmware_version
		  from backend.user_device_bindings b
		  join backend.devices d on d.id = b.device_id and d.deleted = false
		  where b.user_id = $1 and b.status = 'active' and b.deleted = false
		), primary_device as (
		  select * from active order by is_primary desc, bound_at desc limit 1
		), summary as (
		  select count(*)::int as bound_count,
		         coalesce(jsonb_agg(jsonb_build_object(
		           'device_id', device_id,
		           'device_code', device_code,
		           'display_name', display_name,
		           'device_type', device_type,
		           'lifecycle_status', lifecycle_status,
		           'is_primary', is_primary,
		           'bound_at', bound_at
		         ) order by is_primary desc, bound_at desc), '[]'::jsonb) as snapshot
		  from active
		)
		update backend.users u
		set has_bound_device = summary.bound_count > 0,
		    bound_device_count = summary.bound_count,
		    primary_device_id = p.device_id,
		    primary_device_code = p.device_code,
		    primary_device_name = p.display_name,
		    primary_device_type = p.device_type,
		    primary_device_lifecycle_status = p.lifecycle_status,
		    primary_device_firmware_version = p.current_firmware_version,
		    primary_device_bound_at = p.bound_at,
		    bound_devices_snapshot = summary.snapshot,
		    updated_at = now()
		from summary
		left join primary_device p on true
		where u.id = $1
	`, userID)
	return err
}

func lockPairingDevice(ctx context.Context, tx pgx.Tx, deviceID string) error {
	var identity string
	err := tx.QueryRow(ctx, `
		select coalesce(nullif(device_sn,''), id::text)
		from backend.devices where id=$1 and deleted=false
	`, deviceID).Scan(&identity)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if identity == "" {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	_, err = tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended('device-pairing:' || $1::text, 0))`, identity)
	return err
}

func acquireAdvisoryLock(ctx context.Context, pool *pgxpool.Pool, key string) (func(), error) {
	conn, err := pool.Acquire(ctx)
	if err != nil {
		return nil, err
	}
	if _, err := conn.Exec(ctx, `select pg_advisory_lock(hashtextextended($1, 0))`, key); err != nil {
		conn.Release()
		return nil, err
	}
	return func() {
		unlockCtx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_, _ = conn.Exec(unlockCtx, `select pg_advisory_unlock(hashtextextended($1, 0))`, key)
		conn.Release()
	}, nil
}

func validCommandID(commandID string) bool {
	if len(commandID) < 1 || len(commandID) > 128 {
		return false
	}
	for _, r := range commandID {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || strings.ContainsRune("_.:-", r) {
			continue
		}
		return false
	}
	return true
}

func rejectTerminalLifecycle(state string) error {
	switch state {
	case "disabled":
		return httpx.Business("DEVICE_DISABLED")
	case "retired":
		return httpx.Business("DEVICE_RETIRED")
	default:
		return nil
	}
}
