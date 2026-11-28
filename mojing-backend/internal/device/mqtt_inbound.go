// 文件定位：设备 MQTT 上行状态、在线心跳与指令回执入站业务处理（internal/device/mqtt_inbound.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本文件同时服务于两条入站通道：
//  1. 本地 EMQX 订阅者（mqtt_inbound_sub.go）直接调用；
//  2. 百度 IoT 规则引擎 / 外部桥接 HTTP 路由（/internal/mqtt/presence, state, command-responses）调用。
//
// 统一负责设备上下线状态更新（包括 LWT 遗嘱离线）、遥测指标落库、配网在线里程碑推进以及指令超时处理。
package device

import (
	"context"
	"errors"
	"log/slog"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
)

// MQTTPresence 处理设备在线/离线状态报告（如上线通知或 MQTT Broker LWT 遗嘱离线事件）。
//
// 处理逻辑：
//  1. 通过 device_id 或 mqtt_device_key 解析目标设备 UUID；
//  2. 校验 online_state（online/offline/unknown）与 mqtt_state（connected/disconnected/error/unknown）枚举合法性；
//  3. 更新 backend.device_state_current 并失效缓存；
//  4. 若设备刚上线（online && connected），推进活跃配网会话的 mqtt_online_at 时间戳（用于 initial/reconfigure 完成判定）。
func (h *Handler) MQTTPresence(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	if !inSet(online, "online", "offline", "unknown") || !inSet(mqtt, "connected", "disconnected", "error", "unknown") {
		return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	if err := h.upsertDeviceState(ctx, deviceID, online, mqtt, nil); err != nil {
		return nil, err
	}
	if online == "online" && mqtt == "connected" {
		// 旁路推进配网会话进度：记录 mqtt_online_at（reconfigure 模式会强制刷新为最新上线时间）。
		if markErr := h.markPairingMQTTOnline(ctx, deviceID); markErr != nil {
			slog.WarnContext(ctx, "device.mqtt.mark_pairing_online_failed", "device_id", deviceID, "err", markErr)
		}
	}
	_ = meta
	return map[string]any{"device_id": deviceID, "online_state": online, "mqtt_state": mqtt}, nil
}

// MQTTState 处理设备端上报的全量或增量遥测状态（电量、信号、音量、亮度、色温及固件版本）。
//
// 校验与同步逻辑：
//  1. 校验 online_state/mqtt_state 与百分比指标 [0, 100]；
//  2. 调用 upsertDeviceState 使用 COALESCE 部分更新策略落库（未携带的字段保持原值不被置空）；
//  3. 若同时在线则推进配网会话的 mqtt_online_at；
//  4. 若状态载荷包含 firmware_version / ota_status，同步更新 backend.devices 主表固件字段；
//  5. 返回最新完整的 deviceSnapshot（自动刷新并复用 Redis 缓存）。
func (h *Handler) MQTTState(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	if !inSet(online, "online", "offline", "unknown") || !inSet(mqtt, "connected", "disconnected", "error", "unknown") {
		return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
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
		if markErr := h.markPairingMQTTOnline(ctx, deviceID); markErr != nil {
			slog.WarnContext(ctx, "device.mqtt.mark_pairing_online_failed", "device_id", deviceID, "err", markErr)
		}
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

// MQTTCommandResponse 处理硬件端回传的指令执行回执（$iot/<key>/user/response）。
// 提取 command_id 并委托给 applyCommandResponse 执行幂等状态机迁移、运行态/拍照/OTA 联动更新。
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

// commandTimeout 将已超过 timeout_at 且仍处于非终态（created/accepted/published/sent/executing）的指令原子标记为 timeout。
//
// 并发安全：通过 SQL WHERE 条件 `status in (...) and timeout_at is not null and timeout_at <= now()` 实现 CAS（Compare-And-Swap），
// 若硬件刚好在最后一刻先提交了 ack_success，本 UPDATE 将不命中任何行，避免覆盖已成功的指令终态。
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
		// 若为 OTA 升级指令超时，同步将设备主表的 ota_status 标记为 timeout。
		if syncErr := h.syncFirmwareCommandTimeout(ctx, deviceID, commandID); syncErr != nil {
			slog.WarnContext(ctx, "device.firmware.timeout_sync_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
	}
	if userID != "" {
		return h.commandStatus(ctx, deviceID, commandID)
	}
	_ = traceID
	return map[string]any{"command_id": commandID, "status": "timeout"}, nil
}

// upsertDeviceState 幂等确保 device_state_current 行存在后，更新设备在线状态与可选遥测指标并失效缓存。
//
// 注意：对于未传入的遥测指针（nil），SQL 使用 `coalesce($4, battery_percent)` 保留数据库已有值，
// 防止仅上报在线心跳（MQTTPresence）或部分指标时清空亮度、音量等实时状态。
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
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// intPtrVal 将 *int 解引用为 SQL 可绑定参数（nil 对应 SQL NULL，非 nil 对应具体整数值）。
func intPtrVal(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}

// ensureDeviceState 幂等初始化设备在 backend.device_state_current 中的运行时状态行（初始为 unknown/unknown）。
// 使用 INSERT ... SELECT ... WHERE NOT EXISTS 避免并发初始化触发主键/唯一约束报错。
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

var isoTimePtr = dbutil.ISOTimePtr
