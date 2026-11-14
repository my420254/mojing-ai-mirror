// 文件定位：设备激活状态机与首次配网自动绑定协调（internal/device/activation_internal.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 当硬件端完成注册、MQTT 长连接上线及火山 RTC License 激活后，调用 activateDevice 完成生命周期从
// registered -> activated 的跃迁；若此时存在待完成且未过期的首次配网会话（operation_type='initial'），
// 则在同一事务内原子完成设备归属绑定、用户摘要刷新及配网进度里程碑推进。
package device

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// activateDevice 执行设备激活事务，并在命中活跃首次配网会话时自动完成用户绑定。
//
// 关键并发控制与步骤：
//  1. 开启事务并调用 lockPairingDevice 获取基于设备序列号/UUID 的 PostgreSQL 事务级咨询锁；
//  2. 使用 SELECT ... FOR UPDATE 锁定所有关联该设备的未结束首次配网会话（operation_type='initial'）；
//     若发现存在多个不同 user_id 的并发会话，立即返回 DEVICE_BOUND_CONFLICT；
//  3. 校验激活前置条件（ensureDeviceActivationReady）：非终态、存在 active MQTT 凭证、volc_rtc License 已激活、且设备在线已连上 MQTT；
//  4. 若存在配网发起人 userID，校验其已绑定手机号；
//  5. 更新 backend.devices.lifecycle_status = 'activated'（首次写入 activated_at）；
//  6. 若存在 userID，在同一事务内完成 bindDeviceForUser 与 refreshUserDeviceSummaryTx，提交后失效设备与用户缓存，
//     并依次推进配网会话的 activated_at 与 bound_at 里程碑。
func (h *Handler) activateDevice(ctx context.Context, deviceID string) (map[string]any, error) {
	userID, traceID := "", ""
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(ctx)
	// 加事务级设备配网锁，防止并发激活或同时发起手动绑定产生竞态。
	if err := lockPairingDevice(ctx, tx, deviceID); err != nil {
		return nil, err
	}
	// 行级悲观锁（FOR UPDATE）锁定活跃的首次配网会话，确保提取的发起用户归属唯一且不可被并发修改。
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
			rows.Close()
			return nil, err
		}
		if userID != "" && userID != owner {
			rows.Close()
			return nil, httpx.Business("DEVICE_BOUND_CONFLICT")
		}
		userID, traceID = owner, tr
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()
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
		if err := h.markPairingActivated(ctx, deviceID); err != nil {
			return nil, err
		}
		// 事务提交后再失效 Redis 缓存，防止先删缓存后未提交事务期间的并发读将旧值重新回填进缓存。
		h.invalidateDeviceCache(ctx, deviceID)
		h.invalidateUserCache(ctx, userID)
		if err := h.markPairingBound(ctx, deviceID, userID); err != nil {
			return nil, err
		}
		_ = traceID
		return map[string]any{"device_id": deviceID, "lifecycle_state": "activated", "owner_user_id": userID}, nil
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, err
	}
	if err := h.markPairingActivated(ctx, deviceID); err != nil {
		return nil, err
	}
	h.invalidateDeviceCache(ctx, deviceID)
	return map[string]any{"device_id": deviceID, "lifecycle_state": "activated"}, nil
}

// ensureDeviceActivationReady 汇总校验设备激活的三道前置门禁：
// 1) 未进入 disabled/retired 终态；2) 已签发有效的 MQTT 凭证且 volc_rtc License 已激活；3) 当前处于在线且 MQTT 已连接状态。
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

// ensureActivationPrerequisites 校验设备是否同时具备 active MQTT 凭证与已激活的 volc_rtc 授权。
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

// ensureDeviceReachable 校验设备在 device_state_current 中是否满足 online_state='online' 且 mqtt_state='connected'。
// 未上线则拒绝激活并返回 DEVICE_OFFLINE。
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

// markPairingActivated 在配网会话中记录 activated_at 里程碑时间并重算会话总进度。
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

// markPairingMQTTOnline 在配网会话中推进 mqtt_online_at 里程碑时间并重算总进度。
// 关键细节：对于 reconfigure（重新配网）会话，必须无条件覆盖为 now()，以便与 wifi_sent_at 进行时序比较
// （仅当 mqtt_online_at >= wifi_sent_at 时才证明设备是在下发新 Wi-Fi 之后重新上线，防止旧连接误判成功）。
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

// markPairingDeviceRegistered 将硬件注册时持有的配网令牌与生成的 deviceID 原子绑定，
// 并将会话状态推进至 device_registered。
// 通过 `and device_id is null` 实现单次消费防重放（已被消费则报错 PAIRING_TOKEN_USED）。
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
