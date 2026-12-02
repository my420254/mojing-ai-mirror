package device

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/httpx"
)

type bindDeviceReq struct {
	Alias string `json:"alias"`
}

type bindingRow struct {
	BindingID   string
	UserID      string
	DeviceAlias string
	IsPrimary   bool
	BoundAt     time.Time
}

func (h *Handler) bindDevice(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.ensureUserHasPhone(ctx, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := h.ensureDeviceBindable(ctx, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var body bindDeviceReq
	if err := c.ShouldBindJSON(&body); err != nil && !errors.Is(err, io.EOF) {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	alias := strings.TrimSpace(body.Alias)
	if h.cache != nil {
		unlock, _, lockErr := h.cache.ObtainLock(ctx, "device_bind", deviceID, 5*time.Second)
		if errors.Is(lockErr, cache.ErrLockContended) {
			httpx.AppJSON(c, nil, httpx.Business("DEVICE_BOUND_CONFLICT"))
			return
		}
		if unlock != nil {
			defer unlock()
		}
	}
	var bound bindingRow
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	defer tx.Rollback(ctx)
	if err := lockPairingDevice(ctx, tx, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	bound, err = h.bindDeviceForUser(ctx, tx, deviceID, user.UserID, alias, bindSource(user.Platform))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := h.refreshUserDeviceSummaryTx(ctx, tx, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := tx.Commit(ctx); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	h.invalidateDeviceCache(ctx, deviceID)
	h.invalidateUserCache(ctx, user.UserID)
	if err := h.markPairingBound(ctx, deviceID, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"binding_id":   bound.BindingID,
		"device_id":    deviceID,
		"device_alias": bound.DeviceAlias,
		"bound":        true,
		"is_primary":   bound.IsPrimary,
		"bound_at":     bound.BoundAt.UTC().Format(time.RFC3339Nano),
	}, nil)
}

func (h *Handler) unbindDevice(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	traceID := c.GetHeader("X-Trace-Id")
	data, err := h.unbindForUser(c.Request.Context(), deviceID, user.UserID, "user_request", traceID)
	httpx.AppJSON(c, data, err)
}

func (h *Handler) ensureDeviceBindable(ctx context.Context, deviceID string) error {
	if _, err := uuid.Parse(strings.TrimSpace(deviceID)); err != nil {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	var state string
	err := h.pool.QueryRow(ctx, `select lifecycle_status from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&state)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if err := rejectTerminalLifecycle(state); err != nil {
		return err
	}
	if state != "activated" {
		return httpx.Business("DEVICE_NOT_ACTIVATED")
	}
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
	return nil
}

func (h *Handler) bindDeviceForUser(ctx context.Context, tx pgx.Tx, deviceID, userID, alias, source string) (bindingRow, error) {
	var out bindingRow
	if _, err := tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended('device-bind-user:' || $1::text, 0))`, userID); err != nil {
		return out, err
	}
	var life string
	err := tx.QueryRow(ctx, `select lifecycle_status from backend.devices where id=$1 and deleted=false for update`, deviceID).Scan(&life)
	if errors.Is(err, pgx.ErrNoRows) {
		return out, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return out, err
	}
	if err := rejectTerminalLifecycle(life); err != nil {
		return out, err
	}
	if life != "activated" {
		return out, httpx.Business("DEVICE_NOT_ACTIVATED")
	}
	var bindingID, boundUser, deviceAlias string
	var isPrimary bool
	var boundAt time.Time
	err = tx.QueryRow(ctx, `
		select id::text, user_id::text, coalesce(device_alias,''), is_primary, bound_at
		from backend.user_device_bindings where device_id=$1 and status='active' and deleted=false for update
	`, deviceID).Scan(&bindingID, &boundUser, &deviceAlias, &isPrimary, &boundAt)
	if err == nil {
		if boundUser != userID {
			return out, httpx.Business("DEVICE_BOUND_CONFLICT")
		}
		if alias != "" {
			err = tx.QueryRow(ctx, `
				update backend.user_device_bindings set device_alias=$2, updated_at=now() where id=$1
				returning id::text, user_id::text, coalesce(device_alias,''), is_primary, bound_at
			`, bindingID, alias).Scan(&out.BindingID, &out.UserID, &out.DeviceAlias, &out.IsPrimary, &out.BoundAt)
			return out, err
		}
		out = bindingRow{BindingID: bindingID, UserID: boundUser, DeviceAlias: deviceAlias, IsPrimary: isPrimary, BoundAt: boundAt}
		return out, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return out, err
	}
	var count int
	if err := tx.QueryRow(ctx, `select count(*) from backend.user_device_bindings where user_id=$1 and status='active' and deleted=false`, userID).Scan(&count); err != nil {
		return out, err
	}
	err = tx.QueryRow(ctx, `
		insert into backend.user_device_bindings (id,user_id,device_id,device_alias,is_primary,status,bind_source)
		values ($1,$2,$3,$4,$5,'active',$6)
		returning id::text, user_id::text, coalesce(device_alias,''), is_primary, bound_at
	`, uuid.Must(uuid.NewV7()).String(), userID, deviceID, nullText(alias), count == 0, source).Scan(
		&out.BindingID, &out.UserID, &out.DeviceAlias, &out.IsPrimary, &out.BoundAt,
	)
	return out, err
}

func (h *Handler) refreshUserDeviceSummaryTx(ctx context.Context, tx pgx.Tx, userID string) error {
	_, err := tx.Exec(ctx, `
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

type unbindTarget struct {
	BindingID  string
	UserID     string
	DeviceCode string
	MQTTKey    string
}

const deviceUnbindTimeout = 15 * time.Second

func (h *Handler) unbindForUser(ctx context.Context, deviceID, requiredUserID, reason, traceID string) (gin.H, error) {
	if _, err := uuid.Parse(strings.TrimSpace(deviceID)); err != nil {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}
	if h.cache != nil {
		unlock, _, lockErr := h.cache.ObtainLock(ctx, "device_unbind", deviceID, 15*time.Second)
		if errors.Is(lockErr, cache.ErrLockContended) {
			return nil, httpx.Business("DEVICE_UNBIND_IN_PROGRESS")
		}
		if unlock != nil {
			defer unlock()
		}
	}
	release, err := acquireAdvisoryLock(ctx, h.pool, "device-unbind:"+deviceID)
	if err != nil {
		return nil, err
	}
	defer release()

	target, err := h.loadUnbindTarget(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if target == nil || target.UserID != requiredUserID {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}

	commandID := "unbind:" + target.BindingID
	commandStatus := "not_sent"
	if target.MQTTKey != "" {
		_, commandErr := h.createCommand(ctx, commandID, deviceID, target.UserID, "system", "user_unbind", gin.H{
			"reason": dbutil.FirstText(reason, "user_unbind"),
		}, traceID, true)
		if commandErr != nil {
			// Cloud revocation continues even if downlink publish is unavailable.
			commandStatus = "accepted"
		} else {
			commandStatus = h.waitUnbindCommand(ctx, deviceID, commandID)
		}
	}

	// Device wait may consume up to 15s (exceeding the 10s HTTP middleware timeout);
	// detach the cloud revocation transaction so offline unbind still commits cleanly.
	dbCtx, dbCancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer dbCancel()

	var tokensRevoked, mqttCredentialsRevoked int64
	tx, err := h.pool.Begin(dbCtx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(dbCtx)
	tag, err := tx.Exec(dbCtx, `
		update backend.user_device_bindings
		set status='unbound', unbound_at=now(), unbind_reason=$3, is_primary=false, updated_at=now()
		where id=$1 and device_id=$2 and status='active' and deleted=false
	`, target.BindingID, deviceID, dbutil.FirstText(reason, "user_request"))
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() != 1 {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}
	tag, err = tx.Exec(dbCtx, `
		update backend.device_tokens
		set revoked_at=coalesce(revoked_at,now()), updated_at=now()
		where device_id=$1 and revoked_at is null and deleted=false
	`, deviceID)
	if err != nil {
		return nil, err
	}
	tokensRevoked = tag.RowsAffected()
	tag, err = tx.Exec(dbCtx, `
		update backend.device_mqtt_credentials
		set credential_status='revoked', revoked_at=coalesce(revoked_at,now()), updated_at=now()
		where device_id=$1 and credential_status='active' and deleted=false
	`, deviceID)
	if err != nil {
		return nil, err
	}
	mqttCredentialsRevoked = tag.RowsAffected()
	if _, err := tx.Exec(dbCtx, `
		insert into backend.device_state_current (id, device_id, online_state, mqtt_state, updated_at)
		values ($1, $2, 'offline', 'disconnected', now())
		on conflict (device_id) where deleted=false
		do update set online_state='offline', mqtt_state='disconnected', updated_at=now()
	`, uuid.Must(uuid.NewV7()).String(), deviceID); err != nil {
		return nil, err
	}
	if _, err := tx.Exec(dbCtx, `
		update backend.device_commands
		set status='timeout', error_code='DEVICE_UNBOUND', error_message='device was unbound', acked_at=now(), updated_at=now()
		where device_id=$1 and command_id<>$2 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
	`, deviceID, commandID); err != nil {
		return nil, err
	}
	if _, err := tx.Exec(dbCtx, `
		update backend.hardware_dialogue_session_links
		set deleted=true, updated_at=now()
		where device_id=$1 and deleted=false
	`, deviceID); err != nil {
		return nil, err
	}
	storedCleanup, apiCleanup := hardwareCleanupStatuses(commandStatus)
	if _, err := tx.Exec(dbCtx, `
		update backend.devices
		set hardware_cleanup_status=$2, last_unbind_command_id=$3, updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, storedCleanup, nullText(commandID)); err != nil {
		return nil, err
	}
	if err := h.refreshUserDeviceSummaryTx(dbCtx, tx, target.UserID); err != nil {
		return nil, err
	}
	if err := tx.Commit(dbCtx); err != nil {
		return nil, err
	}
	h.invalidateDeviceCache(dbCtx, deviceID)
	h.invalidateUserCache(dbCtx, target.UserID)
	providerRevoked := target.MQTTKey == ""
	// Baidu IoT device revocation still runs in HotGo; mark false when a key existed.
	return gin.H{
		"device_id":                deviceID,
		"bound":                    false,
		"unbind_command_id":        commandID,
		"hardware_cleanup_status":  apiCleanup,
		"device_tokens_revoked":    tokensRevoked,
		"mqtt_credentials_revoked": mqttCredentialsRevoked,
		"mqtt_provider_revoked":    providerRevoked,
		"rtc":                      gin.H{"device_id": deviceID, "total": 0, "closed_count": 0, "failed_count": 0},
	}, nil
}

func (h *Handler) loadUnbindTarget(ctx context.Context, deviceID string) (*unbindTarget, error) {
	var t unbindTarget
	var mqttKey *string
	err := h.pool.QueryRow(ctx, `
		select b.id::text, b.user_id::text, d.device_code,
		       nullif(coalesce(c.mqtt_device_key,''),'')
		from backend.devices d
		join backend.user_device_bindings b on b.device_id=d.id and b.status='active' and b.deleted=false
		left join backend.device_mqtt_credentials c on c.device_id=d.id and c.credential_status='active' and c.deleted=false
		where d.id=$1 and d.deleted=false
		order by c.assigned_at desc nulls last
		limit 1
	`, deviceID).Scan(&t.BindingID, &t.UserID, &t.DeviceCode, &mqttKey)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if mqttKey != nil {
		t.MQTTKey = *mqttKey
	}
	return &t, nil
}

func (h *Handler) waitUnbindCommand(ctx context.Context, deviceID, commandID string) string {
	deadline := time.Now().Add(deviceUnbindTimeout)
	interval := 150 * time.Millisecond
	const maxInterval = 1 * time.Second
	timer := time.NewTimer(interval)
	defer timer.Stop()
	for {
		waitCh, unsubscribe := h.subscribeCommand(commandID)
		status, err := h.commandStatus(ctx, deviceID, commandID)
		if err == nil {
			if s, _ := status["status"].(string); inSet(s, "ack_success", "ack_failed", "timeout", "publish_failed") {
				unsubscribe()
				return s
			}
		}
		if !time.Now().Before(deadline) {
			unsubscribe()
			markCtx, markCancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
			if _, execErr := h.pool.Exec(markCtx, `
				update backend.device_commands
				set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out', acked_at=now(), updated_at=now()
				where command_id=$1 and device_id=$2 and deleted=false
				  and status in ('created','accepted','published','sent','executing')
			`, commandID, deviceID); execErr != nil {
				slog.WarnContext(markCtx, "device.unbind.command_timeout_mark_failed", "device_id", deviceID, "command_id", commandID, "err", execErr)
			}
			markCancel()
			return "timeout"
		}
		ok := waitCommandTick(ctx, waitCh, timer, &interval, maxInterval)
		unsubscribe()
		if !ok {
			return "interrupted"
		}
	}
}

func hardwareCleanupStatuses(commandStatus string) (stored, api string) {
	if commandStatus == "ack_success" {
		return "completed", "ack_success"
	}
	return "pending", "pending"
}
