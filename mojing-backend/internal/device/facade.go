// 文件定位：设备标识统一解析门面（internal/device/resolve.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 供跨模块协作者（如 internal/rtc、internal/media 等）以及内部路由调用，
// 将外部传入的 device_id（UUID）或人类可读的 device_code（如 MJXXXXXXXX）解析为规范的数据库设备主键 UUID。
package device

import (
	"context"

	"github.com/gin-gonic/gin"
)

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

// 文件定位：跨模块受控访问门面（internal/device/facade.go）。
// 为同进程内其他领域模块（例如固件 OTA、RTC、媒体模块）暴露受控的设备权限校验与指令下发能力，
// 避免直接暴露内部数据库表细节或产生循环依赖。

// EnsureBound 校验指定用户当前是否拥有对目标设备的有效绑定关系（status='active'）。
//
// 该方法为外部包（如 media、rtc、ota）提供只读越权防护入口，内部委托给 ensureBound。
//
// 参数：
//   - ctx: 请求上下文。
//   - userID: 发起操作的用户 UUID。
//   - deviceID: 目标设备 UUID。
//
// 返回值：
//   - error: deviceID 非法或不存在 active 绑定时返回 httpx.NotFound("DEVICE_NOT_BOUND")；其余为 DB 异常。
func (h *Handler) EnsureBound(ctx context.Context, userID, deviceID string) error {
	return h.ensureBound(ctx, userID, deviceID)
}

// CreateCommandResult 是面向应用层 / 外部模块（如固件 OTA 触发接口）的指令创建标准返回结构。
// 保留原 HotGo 接口字段语义，包含指令流水号、初始受理状态及完整的 MQTT 下行报文预览。
type CreateCommandResult struct {
	CommandID string         // 全局唯一指令 ID（用于幂等去重与后续 ACK 状态追踪）
	Status    string         // 指令受理状态，对外固定返回 "accepted"
	Downlink  map[string]any // 下行 MQTT 消息详情，包含 topic、qos 与 payload 三部分
}

// CreateCommand 创建设备控制指令记录，并按需立即通过 MQTT 向下游硬件发布下行报文。
//
// 该导出方法主要供外部模块（如 OTA 固件升级、内部拍照触发）复用核心指令生命周期管线：
// 参数校验 -> 凭证查询 -> 幂等入库（device_commands）-> 特殊指令预处理（capture_photo/leaveRoom）-> MQTT 发布。
//
// 参数：
//   - ctx: 请求上下文。
//   - requestedCommandID: 调用方指定的幂等指令 ID；为空时由后端自动生成 cmd_<hash>_<ts>_<rand>。
//   - deviceID: 目标设备 UUID。
//   - userID: 触发该指令的用户 UUID（系统级/内部触发时可为当前绑定属主）。
//   - source: 指令来源标识（如 "app"、"miniapp"、"agent"、"system"、"internal"）。
//   - command: 指令名称（需满足 validateCommand 白名单）。
//   - params: 指令业务参数字典。
//   - traceID: 分布式链路追踪 ID，落库用于全链路排查。
//   - markSent: 是否立即调用 publishMQTT 下发；false 时仅持久化记录与构建下行载荷（用于测试或预创建）。
//
// 返回值：
//   - *CreateCommandResult: 指令受理结果及 MQTT 下行主题/QoS/载荷元数据。
//   - error: 校验失败、设备无有效 MQTT 凭证、command_id 参数冲突或 MQTT 发布失败时返回对应业务/系统错误。
func (h *Handler) CreateCommand(ctx context.Context, requestedCommandID, deviceID, userID, source, command string, params map[string]any, traceID string, markSent bool) (*CreateCommandResult, error) {
	// 调用内部核心指令引擎完成幂等落库与 MQTT 推送。
	rec, err := h.createCommand(ctx, requestedCommandID, deviceID, userID, source, command, params, traceID, markSent)
	if err != nil {
		return nil, err
	}
	// 将内部 commandRecord 投影为外部轻量 DTO；无论底层是否已置为 sent，对外受理态统一表达为 "accepted"。
	return &CreateCommandResult{
		CommandID: rec.CommandID,
		Status:    "accepted",
		Downlink: map[string]any{
			"topic":   rec.MQTTTopic,
			"qos":     rec.MQTTQOS,
			"payload": rec.Downlink,
		},
	}, nil
}

// AppCommandResponse 将 CreateCommandResult 转换为符合小程序 / App 统一响应信封（httpx.AppJSON）的 gin.H 字典。
//
// 参数：
//   - rec: CreateCommand 返回的非空结果指针。
//
// 返回值：
//   - gin.H: 包含 command_id、status 与 downlink 的 snake_case JSON 映射。
func AppCommandResponse(rec *CreateCommandResult) gin.H {
	return gin.H{
		"command_id": rec.CommandID,
		"status":     rec.Status,
		"downlink":   rec.Downlink,
	}
}
