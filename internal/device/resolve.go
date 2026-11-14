// 文件定位：设备标识统一解析门面（internal/device/resolve.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 供跨模块协作者（如 internal/rtc、internal/media 等）以及内部路由调用，
// 将外部传入的 device_id（UUID）或人类可读的 device_code（如 MJXXXXXXXX）解析为规范的数据库设备主键 UUID。
package device

import "context"

// ResolveDeviceID 统一解析设备唯一主键（UUID）。
//
// 兼容原 HotGo 的 ResolveDeviceIDByCode 语义：
//   - 若调用方传入了 deviceID（非空字符串），校验其在 backend.devices 表中存在且未软删除后直接返回；
//   - 若 deviceID 为空但传入了 deviceCode，则按 device_code 查询对应的主键 id::text；
//   - 若两者均为空或记录不存在，返回 httpx.NotFound("DEVICE_NOT_FOUND")。
//
// 参数：
//   - ctx: 请求上下文，用于数据库查询超时控制与链路取消传播。
//   - deviceID: 可选的设备 UUID 字符串。
//   - deviceCode: 可选的设备短码（如出厂编号 MJ...）。
//
// 返回值：
//   - string: 校验通过后的规范设备 UUID。
//   - error: 未找到设备或 UUID 格式非法（22P02）时返回 DEVICE_NOT_FOUND，其余数据库错误透传。
func (h *Handler) ResolveDeviceID(ctx context.Context, deviceID, deviceCode string) (string, error) {
	// 委托给 status.go 中的内部实现 resolveDeviceID，保持校验与错误码映射逻辑单一来源。
	return h.resolveDeviceID(ctx, deviceID, deviceCode)
}
