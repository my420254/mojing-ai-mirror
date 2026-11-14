// 文件定位：硬件端及桥接服务 /internal/* HTTP 路由挂载与安全读体边界（internal/device/register_internal.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责挂载硬件直接调用或网关转发的内部接口：
//   - /internal/devices/register：硬件出厂/配网首次注册；
//   - /internal/devices/:device_id/activate：硬件上线激活；
//   - /internal/devices/:device_id/license-credential、license/activate、rtc/credential（通过 InternalDeps 回调注入，打破与 license/rtc 包的循环依赖）；
//   - /internal/mqtt/presence、state、command-responses 与 /internal/commands/:command_id/timeout：MQTT HTTP 桥接；
//   - /mojing/app-api/hardware/photo/trigger：兼容原 HotGo 硬件按钮物理触发拍照接口。
package device

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
)

// InternalDeps 承载挂载在 /internal/* 路由下的跨模块可选协作者函数。
// 由 cmd/mojing-server 组装时注入，用于避免 internal/device 与 internal/license、internal/rtc 之间形成包级循环依赖。
type InternalDeps struct {
	LicenseCredential func(*gin.Context, string, string) (any, error)                 // 查询设备激活所需的第三方 License 凭证
	LicenseActivate   func(*gin.Context, string, string, map[string]any) (any, error) // 执行第三方 License 激活（默认 provider 为 volc_rtc）
	RTCCredential     func(*gin.Context, map[string]any, RequestMeta) (any, error)    // 签发设备加入实时音视频房间的 RTC Token
}

// RegisterInternal 在 Gin 引擎根路由上挂载兼容 HotGo 的硬件注册、激活、授权及 MQTT 桥接路由。
func (h *Handler) RegisterInternal(engine *gin.Engine, deps InternalDeps) {
	engine.POST("/internal/devices/register", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		return h.RegisterDevice(c.Request.Context(), mergeJSONBody(c))
	}))
	engine.POST("/mojing/app-api/hardware/photo/trigger", h.hardwarePhotoTrigger)
	engine.POST("/internal/mqtt/presence", h.wrapInternalJSON(h.mqttPresenceHTTP))
	engine.POST("/internal/mqtt/state", h.wrapInternalJSON(h.mqttStateHTTP))
	engine.POST("/internal/mqtt/command-responses", h.wrapInternalJSON(h.mqttCommandResponseHTTP))
	engine.POST("/internal/commands/:command_id/timeout", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		return h.commandTimeout(c.Request.Context(), c.Param("command_id"), c.GetHeader("X-Trace-Id"))
	}))
	if deps.LicenseCredential != nil {
		engine.GET("/internal/devices/:device_id/license-credential", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := map[string]any{"device_id": c.Param("device_id")}
			if _, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
				return nil, err
			}
			return deps.LicenseCredential(c, c.Param("device_id"), c.Query("provider"))
		}))
	}
	if deps.LicenseActivate != nil {
		engine.POST("/internal/devices/:device_id/license/activate", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := mergeJSONBody(c)
			req["device_id"] = c.Param("device_id")
			authCtx, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req)
			if err != nil {
				return nil, err
			}
			provider := firstText(reqString(req, "provider"), "volc_rtc")
			return deps.LicenseActivate(c, authCtx.DeviceID, provider, req)
		}))
	}
	if deps.RTCCredential != nil {
		engine.POST("/internal/devices/:device_id/rtc/credential", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := mergeJSONBody(c)
			req["device_id"] = c.Param("device_id")
			var err error
			if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
				return nil, err
			}
			return deps.RTCCredential(c, req, requestMeta(c))
		}))
	}
	engine.POST("/internal/devices/:device_id/activate", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		req := map[string]any{"device_id": c.Param("device_id")}
		if _, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
			return nil, err
		}
		return h.activateDevice(c.Request.Context(), c.Param("device_id"))
	}))
}

// requestMeta 从 HTTP 请求头抽取 Authorization 与 X-Trace-Id 构建 RequestMeta。
func requestMeta(c *gin.Context) RequestMeta {
	return RequestMeta{Authorization: c.GetHeader("Authorization"), TraceID: c.GetHeader("X-Trace-Id")}
}

// mergeJSONBody 安全读取 HTTP 请求体并解码为宽松字典 map[string]any。
// 防护要点：使用 io.LimitReader(..., 1<<20) 将单次内部请求体严格截断在 1 MiB 以内，
// 防止恶意或异常超大 JSON 载荷导致内存 OOM；空包或非法 JSON 时返回空 map 而非 panic。
func mergeJSONBody(c *gin.Context) map[string]any {
	req := map[string]any{}
	if c == nil || c.Request == nil || c.Request.Body == nil {
		return req
	}
	const maxInternalBodyBytes = 1 << 20
	raw, err := io.ReadAll(io.LimitReader(c.Request.Body, maxInternalBodyBytes))
	if err != nil || len(raw) == 0 {
		return req
	}
	_ = json.Unmarshal(raw, &req)
	return req
}

// wrapInternalJSON 将返回 (any, error) 的处理器统一包装为标准 httpx.JSON 信封响应。
func (h *Handler) wrapInternalJSON(fn func(*gin.Context) (any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		data, err := fn(c)
		httpx.JSON(c, data, err)
	}
}

// mqttPresenceHTTP 处理经 HTTP 桥接上报的设备上下线状态，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttPresenceHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTPresence(c.Request.Context(), req, requestMeta(c))
}

// mqttStateHTTP 处理经 HTTP 桥接上报的设备状态遥测，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttStateHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTState(c.Request.Context(), req, requestMeta(c))
}

// mqttCommandResponseHTTP 处理经 HTTP 桥接上报的指令执行回执，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttCommandResponseHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTCommandResponse(c.Request.Context(), req, requestMeta(c))
}

// writeHardwarePhotoTrigger 输出符合旧版 HotGo /mojing/app-api/hardware/photo/trigger 协议的简单 JSON 响应（HTTP 200 + code/msg/data）。
func writeHardwarePhotoTrigger(c *gin.Context, code int, msg string, data bool) {
	c.JSON(http.StatusOK, gin.H{"code": code, "msg": msg, "data": data})
}

// hardwarePhotoTrigger 响应硬件侧（如物理按键或边缘服务）触发的快速拍照请求。
//
// 处理流程：
//  1. 兼容 camelCase（deviceCode/deviceId）与 snake_case（device_code/device_id）双字段提取；
//  2. 解析规范设备 UUID，查询当前 active 绑定属主（未绑定则拒绝 DEVICE_NOT_BOUND）；
//  3. 生成 "hw_photo_<8位id>_<8位rand>" 指令 ID，调用 CreateCommand 签发预签名上传 URL 并下发 capture_photo MQTT 指令。
func (h *Handler) hardwarePhotoTrigger(c *gin.Context) {
	req := mergeJSONBody(c)
	deviceCode := firstText(reqString(req, "deviceCode"), reqString(req, "device_code"))
	deviceID := firstText(reqString(req, "deviceId"), reqString(req, "device_id"))
	quality := firstText(reqString(req, "quality"), "medium")
	if deviceID == "" && deviceCode == "" {
		writeHardwarePhotoTrigger(c, 1, "MISSING_DEVICE_CODE", false)
		return
	}
	ctx := c.Request.Context()
	id, err := h.ResolveDeviceID(ctx, deviceID, deviceCode)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	owner, err := h.ActiveBindingOwner(ctx, id)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	if owner == "" {
		writeHardwarePhotoTrigger(c, 1, "DEVICE_NOT_BOUND", false)
		return
	}
	commandID := "hw_photo_" + strings.ReplaceAll(id, "-", "")[:8] + "_" + randomToken()[:8]
	_, err = h.CreateCommand(ctx, commandID, id, owner, "internal", "capture_photo",
		map[string]any{"quality": quality}, c.GetHeader("X-Trace-Id"), true)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	writeHardwarePhotoTrigger(c, 0, "", true)
}
