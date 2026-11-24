// 文件定位：设备绑定属主查询、生命周期读取及 MQTT 设备身份解析辅助（internal/device/binding.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 供智能体指令路由（agent_command.go）、内部拍照触发（register_internal.go）、
// 激活前置校验（activation_internal.go）及 MQTT 入站消息路由器（mqtt_inbound.go）调用。
package device

import (
	"context"
	"errors"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// ActiveBindingOwner 查询设备当前有效绑定的属主 user_id；若设备当前未被绑定则返回空字符串 ""。
//
// 查询优先按 is_primary desc、bound_at desc 排序并 limit 1，保证在历史兼容场景下确定性地返回主绑定用户。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 目标设备 UUID。
//
// 返回值：
//   - string: 属主用户 UUID；无 active 绑定时返回 ""。
//   - error: 数据库异常（pgx.ErrNoRows 已被吸收转换为 ""）。
func (h *Handler) ActiveBindingOwner(ctx context.Context, deviceID string) (string, error) {
	userID, _, err := h.ActiveDeviceBinding(ctx, deviceID)
	return userID, err
}

// ActiveDeviceBinding 查询设备当前有效绑定的属主 user_id 与 binding_id；若未绑定则返回 ("", "", nil)。
// 统一联表校验 backend.devices 未软删，并按 is_primary desc, bound_at desc 确定性排序。
func (h *Handler) ActiveDeviceBinding(ctx context.Context, deviceID string) (string, string, error) {
	if h == nil || h.pool == nil || strings.TrimSpace(deviceID) == "" {
		return "", "", nil
	}
	var userID, bindingID string
	err := h.pool.QueryRow(ctx, `
		select b.user_id::text, b.id::text
		from backend.user_device_bindings b
		join backend.devices d on d.id = b.device_id and d.deleted = false
		where b.device_id::text = $1
		  and b.status = 'active'
		  and b.deleted = false
		order by b.is_primary desc, b.bound_at desc
		limit 1
	`, strings.TrimSpace(deviceID)).Scan(&userID, &bindingID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", "", nil
	}
	if err != nil {
		return "", "", err
	}
	return userID, bindingID, nil
}

// IsStaleDeviceOwnership 统一判断客户端声称的 owner/binding 是否与服务端当前活跃绑定冲突（G-SEC-01）。
func IsStaleDeviceOwnership(activeOwner, activeBinding, claimedOwner, claimedBinding string) bool {
	co := strings.TrimSpace(claimedOwner)
	cb := strings.TrimSpace(claimedBinding)
	return (co != "" && co != "__default__" && co != activeOwner) ||
		(cb != "" && cb != activeBinding)
}

// deviceLifecycleState 查询设备当前的生命周期状态（lifecycle_status）。
// 常见状态值包括：provisioning、registered、activated、disabled、retired。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//
// 返回值：
//   - string: 数据库中的 lifecycle_status。
//   - error: 未找到记录时映射为 httpx.NotFound("DEVICE_NOT_FOUND")。
func (h *Handler) deviceLifecycleState(ctx context.Context, deviceID string) (string, error) {
	var state string
	err := h.pool.QueryRow(ctx, `select lifecycle_status from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&state)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return state, err
}

// resolveDeviceFromMQTT 根据入站 MQTT 消息携带的 deviceID 或 mqtt_device_key 解析规范的设备 UUID。
//
// 解析优先级：
//  1. 若已提供非空 deviceID（如 HTTP 桥接鉴权后注入），校验设备存在后直接返回；
//  2. 否则使用从 MQTT Topic（$iot/<deviceKey>/user/...）提取的 mqttKey，关联 device_mqtt_credentials 表反查；
//  3. 反查排序优先匹配 credential_status='active' 的凭证，再按 assigned_at 倒序取最新记录，
//     避免设备重注册后因存在历史吊销凭证而无法定位或匹配错记录。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 可选的设备 UUID。
//   - mqttKey: MQTT 设备标识（百度 IoT DeviceKey 或本地 EMQX 小写 device_code）。
//
// 返回值：
//   - string: 解析出的设备 UUID。
//   - error: 未提供有效标识或找不到对应未删除设备时返回 httpx.NotFound("DEVICE_NOT_FOUND")。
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

// ensureDeviceExists 校验指定 deviceID 在 backend.devices 中是否存在且未软删除。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//
// 返回值：
//   - error: 不存在时返回 httpx.NotFound("DEVICE_NOT_FOUND")，其余 DB 错误直接返回。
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
