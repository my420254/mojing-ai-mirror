package device

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
)

// InternalDeps carries optional collaborators for device-facing /internal/* routes.
// Wired from cmd/mojing-server to avoid import cycles with license/rtc.
type InternalDeps struct {
	LicenseCredential func(*gin.Context, string, string) (any, error)
	LicenseActivate   func(*gin.Context, string, string, map[string]any) (any, error)
	RTCCredential     func(*gin.Context, map[string]any, RequestMeta) (any, error)
}

// RegisterInternal mounts HotGo-compatible device and MQTT bridge routes.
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

func requestMeta(c *gin.Context) RequestMeta {
	return RequestMeta{Authorization: c.GetHeader("Authorization"), TraceID: c.GetHeader("X-Trace-Id")}
}

func mergeJSONBody(c *gin.Context) map[string]any {
	req := map[string]any{}
	raw, err := io.ReadAll(c.Request.Body)
	if err != nil || len(raw) == 0 {
		return req
	}
	_ = json.Unmarshal(raw, &req)
	return req
}

func (h *Handler) wrapInternalJSON(fn func(*gin.Context) (any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		data, err := fn(c)
		httpx.JSON(c, data, err)
	}
}

func (h *Handler) mqttPresenceHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTPresence(c.Request.Context(), req, requestMeta(c))
}

func (h *Handler) mqttStateHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTState(c.Request.Context(), req, requestMeta(c))
}

func (h *Handler) mqttCommandResponseHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTCommandResponse(c.Request.Context(), req, requestMeta(c))
}

func writeHardwarePhotoTrigger(c *gin.Context, code int, msg string, data bool) {
	c.JSON(http.StatusOK, gin.H{"code": code, "msg": msg, "data": data})
}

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
