// Package agentforward proxies Volc Custom LLM OpenAI-compatible requests to mojing_agent.
// 在三端架构（小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包是硬件魔镜语音链路（火山引擎 RTC Custom LLM 回调 / 虚拟魔镜网关转发）的适配器守卫：
//  1. 强制校验真实设备 Bearer 凭证或活跃 RTC 房间凭证（未带或伪造凭证直接 401 拒绝）；
//  2. 查询数据库活跃绑定，拦截未绑定（409 DEVICE_UNBOUND）或旧主人残留（409 DEVICE_OWNERSHIP_STALE），
//     并由服务端权威注入真实 owner_user_id / tenant_key / binding_id / main:{device_id}；
//  3. 以 SSE 流式方式将 mojing_agent 返回的 OpenAI 兼容切片实时 Flush 透传回调用端。
package agentforward

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/config"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// DeviceIdentity 保存经真实设备令牌或活跃 RTC 凭证核实后的硬件身份。
type DeviceIdentity struct {
	DeviceID   string
	DeviceCode string
}

// DeviceGuard 抽象 `/agent/forward/*` 入站所需的硬件鉴权与实时归属查询能力。
type DeviceGuard interface {
	AuthenticateForwardDevice(ctx context.Context, authHeader, traceID, claimedDeviceID, claimedDeviceCode string) (*DeviceIdentity, error)
	ActiveDeviceBinding(ctx context.Context, deviceID string) (userID string, bindingID string, err error)
}

type deviceHandlerGuard struct {
	devices *device.Handler
}

func (g deviceHandlerGuard) AuthenticateForwardDevice(
	ctx context.Context,
	authHeader, traceID, claimedDeviceID, claimedDeviceCode string,
) (*DeviceIdentity, error) {
	authCtx, err := g.devices.AuthenticateForwardCaller(ctx, authHeader, traceID, claimedDeviceID, claimedDeviceCode)
	if err != nil {
		return nil, err
	}
	return &DeviceIdentity{DeviceID: authCtx.DeviceID, DeviceCode: authCtx.DeviceCode}, nil
}

func (g deviceHandlerGuard) ActiveDeviceBinding(ctx context.Context, deviceID string) (string, string, error) {
	return g.devices.ActiveDeviceBinding(ctx, deviceID)
}

type verifiedForwardIdentity struct {
	DeviceID    string
	DeviceCode  string
	OwnerUserID string
	BindingID   string
}

// Handler 处理硬件/RTC 到 mojing_agent 的转发请求。
type Handler struct {
	cfg    config.Config
	client *http.Client
	guard  DeviceGuard
	seq    atomic.Uint64
}

// New 构造 agentforward 处理器，初始化 10 分钟长连接流式 HTTP 客户端。
func New(cfg config.Config) *Handler {
	return &Handler{
		cfg:    cfg,
		client: platform.NewHTTPClient(10 * time.Minute),
	}
}

// WithDevices 注入共享的 device.Handler，复用统一的硬件令牌认证与活跃绑定查询。
func (h *Handler) WithDevices(devices *device.Handler) *Handler {
	if devices != nil {
		h.guard = deviceHandlerGuard{devices: devices}
	}
	return h
}

// WithStore 注入 PostgreSQL 连接池，启用硬件鉴权与实时归属验绑。
func (h *Handler) WithStore(db *pgxpool.Pool) *Handler {
	if db != nil {
		h.guard = deviceHandlerGuard{devices: device.NewHandler(db)}
	}
	return h
}

// WithDeviceGuard 注入自定义设备鉴权与归属核查器（供单元测试与解耦装配使用）。
func (h *Handler) WithDeviceGuard(guard DeviceGuard) *Handler {
	h.guard = guard
	return h
}

// Register 在 Gin 路由上注册 POST 转发端点（默认 "/agent/forward/v1/chat/completions"）及会话中止转发端点。
func (h *Handler) Register(r gin.IRoutes, path string) {
	path = strings.TrimSpace(path)
	if path == "" {
		path = "/agent/forward/v1/chat/completions"
	}
	r.POST(path, h.forward)
	r.POST("/agent/forward/agent/sessions/:session_id/abort", h.forwardSessionAbort)
}

func isProdEnv() bool {
	env := strings.ToLower(strings.TrimSpace(dbutil.FirstText(os.Getenv("MOJING_ENV"), os.Getenv("APP_ENV"))))
	return env == "prod" || env == "production"
}

func writeGuardError(c *gin.Context, err error) {
	var appErr *httpx.Error
	if errors.As(err, &appErr) {
		status := appErr.HTTP
		if status <= 0 {
			status = http.StatusUnauthorized
		}
		c.JSON(status, gin.H{"code": appErr.Code, "message": appErr.Code})
		return
	}
	c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
}

func (h *Handler) forward(c *gin.Context) {
	baseURL := strings.TrimRight(strings.TrimSpace(h.cfg.AgentBaseURL), "/")
	if baseURL == "" {
		c.JSON(http.StatusBadGateway, gin.H{
			"code": "AGENT_FORWARD_FAILED", "message": "MOJING_AGENT_BASE_URL_REQUIRED",
			"timestamp": time.Now().Format(time.RFC3339Nano),
		})
		return
	}
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, 4<<20))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	traceID := platform.TraceID(c.Request.Context())
	customMap := parseAgentForwardCustom(stringFieldJSON(body, "custom"))

	var verified *verifiedForwardIdentity
	if h.guard == nil && isProdEnv() {
		c.JSON(http.StatusServiceUnavailable, gin.H{"code": "DEVICE_AUTH_UNAVAILABLE", "message": "device auth guard is required in production"})
		return
	}
	if h.guard != nil {
		claimedDeviceID, claimedUser, _ := rtcForwardIdentity(customMap)
		claimedDeviceCode := dbutil.FirstText(stringFrom(customMap, "device_code"), stringFrom(customMap, "deviceCode"))
		authed, authErr := h.guard.AuthenticateForwardDevice(
			c.Request.Context(),
			c.GetHeader("Authorization"),
			traceID,
			claimedDeviceID,
			claimedDeviceCode,
		)
		if authErr != nil {
			writeGuardError(c, authErr)
			return
		}
		activeOwner, activeBinding, ownErr := h.guard.ActiveDeviceBinding(c.Request.Context(), authed.DeviceID)
		if ownErr != nil {
			c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": ownErr.Error()})
			return
		}
		if activeOwner == "" {
			c.JSON(http.StatusConflict, gin.H{"code": "DEVICE_UNBOUND", "message": "No active user binding for hardware device"})
			return
		}
		claimedOwner := dbutil.FirstText(
			stringFrom(customMap, "owner_user_id"),
			stringFrom(customMap, "ownerUserId"),
			claimedUser,
		)
		claimedBinding := dbutil.FirstText(stringFrom(customMap, "binding_id"), stringFrom(customMap, "bindingId"))
		if device.IsStaleDeviceOwnership(activeOwner, activeBinding, claimedOwner, claimedBinding) {
			c.JSON(http.StatusConflict, gin.H{
				"code":    "DEVICE_OWNERSHIP_STALE",
				"message": "Stale hardware device ownership rejected",
			})
			return
		}
		verified = &verifiedForwardIdentity{
			DeviceID:    authed.DeviceID,
			DeviceCode:  authed.DeviceCode,
			OwnerUserID: activeOwner,
			BindingID:   activeBinding,
		}
	}

	targetURL, forwardBody, err := agentForwardTargetWithIdentity(baseURL, body, traceID, h.seq.Add(1), verified)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	ctx, cancel := context.WithTimeout(c.Request.Context(), 10*time.Minute)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, targetURL, bytes.NewReader(forwardBody))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	hopByHop := map[string]bool{
		"host": true, "content-length": true, "connection": true, "keep-alive": true,
		"proxy-authenticate": true, "proxy-authorization": true, "te": true,
		"trailers": true, "trailer": true, "transfer-encoding": true,
		"upgrade": true, "accept-encoding": true,
		"authorization": true, "x-mojing-internal-token": true, "x-mojing-direct-benchmark": true,
		"x-tenant-key": true,
	}
	for _, connVal := range c.Request.Header.Values("Connection") {
		for _, tok := range strings.Split(connVal, ",") {
			if name := strings.ToLower(strings.TrimSpace(tok)); name != "" {
				hopByHop[name] = true
			}
		}
	}
	for key, values := range c.Request.Header {
		if len(values) == 0 || hopByHop[strings.ToLower(key)] {
			continue
		}
		req.Header.Set(key, values[0])
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "text/event-stream")
	if tok := strings.TrimSpace(h.cfg.Auth.AgentProjectionToken); tok != "" {
		req.Header.Set("X-Mojing-Internal-Token", tok)
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	if verified != nil {
		req.Header.Set("X-Tenant-Key", verified.OwnerUserID)
		req.Header.Set("X-Mojing-Session-Key", deviceMainSessionID(verified.DeviceID))
	} else if sessionKey := req.Header.Get("X-Mojing-Session-Key"); sessionKey == "" {
		if _, _, sessionID := rtcForwardIdentity(customMap); sessionID != "" {
			req.Header.Set("X-Mojing-Session-Key", sessionID)
		}
	}
	if req.Header.Get("X-Trace-Id") == "" && traceID != "" {
		req.Header.Set("X-Trace-Id", traceID)
	}
	if tp := agent.FormatTraceparent(traceID); tp != "" {
		req.Header.Set("traceparent", tp)
	}

	resp, err := h.client.Do(req)
	if err != nil {
		if errors.Is(err, context.Canceled) {
			return
		}
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		preview, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": strings.TrimSpace(string(preview))})
		return
	}
	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("X-Accel-Buffering", "no")
	buf := make([]byte, 4096)
	flusher, _ := c.Writer.(http.Flusher)
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, writeErr := c.Writer.Write(buf[:n]); writeErr != nil {
				return
			}
			if flusher != nil {
				flusher.Flush()
			}
		}
		if readErr == io.EOF {
			return
		}
		if readErr != nil {
			return
		}
	}
}

// forwardSessionAbort 校验硬件凭证与会话归属后，将会话打断请求安全代理至 mojing_agent。
func (h *Handler) forwardSessionAbort(c *gin.Context) {
	baseURL := strings.TrimRight(strings.TrimSpace(h.cfg.AgentBaseURL), "/")
	sessionID := strings.TrimSpace(c.Param("session_id"))
	if baseURL == "" || sessionID == "" {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": "INVALID_TARGET"})
		return
	}
	traceID := strings.TrimSpace(platform.TraceID(c.Request.Context()))
	if traceID == "" {
		traceID = strings.TrimSpace(c.GetHeader("X-Trace-Id"))
	}

	rawBody, err := io.ReadAll(io.LimitReader(c.Request.Body, 64<<10))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": err.Error()})
		return
	}
	var abortMeta map[string]any
	if len(bytes.TrimSpace(rawBody)) > 0 {
		if jsonErr := json.Unmarshal(rawBody, &abortMeta); jsonErr != nil {
			c.JSON(http.StatusBadRequest, gin.H{"code": "AGENT_ABORT_INVALID_JSON", "message": "invalid json body"})
			return
		}
	}

	targetSessionID := sessionID
	authoritativeTenant := ""
	if h.guard == nil && isProdEnv() {
		c.JSON(http.StatusServiceUnavailable, gin.H{"code": "DEVICE_AUTH_UNAVAILABLE", "message": "device auth guard is required in production"})
		return
	}
	if h.guard != nil {
		authed, authErr := h.guard.AuthenticateForwardDevice(
			c.Request.Context(),
			c.GetHeader("Authorization"),
			traceID,
			"",
			"",
		)
		if authErr != nil {
			writeGuardError(c, authErr)
			return
		}
		canonicalSession := deviceMainSessionID(authed.DeviceID)
		if sessionID != authed.DeviceID && sessionID != canonicalSession {
			c.JSON(http.StatusForbidden, gin.H{
				"code":    "SESSION_OWNERSHIP_MISMATCH",
				"message": "Device cannot abort another device session",
			})
			return
		}
		activeOwner, activeBinding, ownErr := h.guard.ActiveDeviceBinding(c.Request.Context(), authed.DeviceID)
		if ownErr != nil {
			c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": ownErr.Error()})
			return
		}
		if activeOwner == "" {
			c.JSON(http.StatusConflict, gin.H{"code": "DEVICE_UNBOUND", "message": "No active user binding for hardware device"})
			return
		}
		claimedOwner := dbutil.FirstText(
			stringFrom(abortMeta, "owner_user_id"),
			stringFrom(abortMeta, "user_id"),
			stringFrom(abortMeta, "tenant_key"),
		)
		claimedBinding := dbutil.FirstText(stringFrom(abortMeta, "binding_id"), stringFrom(abortMeta, "bindingId"))
		if device.IsStaleDeviceOwnership(activeOwner, activeBinding, claimedOwner, claimedBinding) {
			c.JSON(http.StatusConflict, gin.H{
				"code":    "DEVICE_OWNERSHIP_STALE",
				"message": "Stale hardware device ownership rejected",
			})
			return
		}
		targetSessionID = canonicalSession
		authoritativeTenant = activeOwner
	}

	forwardPayload := map[string]any{}
	if authoritativeTenant != "" {
		forwardPayload["tenant_key"] = authoritativeTenant
	}
	encodedBody, err := json.Marshal(forwardPayload)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": err.Error()})
		return
	}

	ctx, cancel := context.WithTimeout(c.Request.Context(), 5*time.Second)
	defer cancel()
	targetURL := baseURL + "/agent/sessions/" + url.PathEscape(targetSessionID) + "/abort"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, targetURL, bytes.NewReader(encodedBody))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": err.Error()})
		return
	}
	req.Header.Set("Content-Type", "application/json")
	if tok := strings.TrimSpace(h.cfg.Auth.AgentProjectionToken); tok != "" {
		req.Header.Set("X-Mojing-Internal-Token", tok)
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	if authoritativeTenant != "" {
		req.Header.Set("X-Tenant-Key", authoritativeTenant)
	}
	if traceID != "" {
		req.Header.Set("X-Trace-Id", traceID)
		if tp := agent.FormatTraceparent(traceID); tp != "" {
			req.Header.Set("traceparent", tp)
		}
	}
	resp, err := h.client.Do(req)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": err.Error()})
		return
	}
	defer resp.Body.Close()
	raw, readErr := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	if readErr != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_ABORT_FAILED", "message": readErr.Error()})
		return
	}
	c.Data(resp.StatusCode, "application/json; charset=utf-8", raw)
}

func agentForwardTarget(agentBackendURL string, openAICompatibleBody []byte, traceID string, sequence uint64) (string, []byte, error) {
	return agentForwardTargetWithIdentity(agentBackendURL, openAICompatibleBody, traceID, sequence, nil)
}

func agentForwardTargetWithIdentity(
	agentBackendURL string,
	openAICompatibleBody []byte,
	traceID string,
	sequence uint64,
	verified *verifiedForwardIdentity,
) (string, []byte, error) {
	parsed, err := url.Parse(agentBackendURL)
	if err != nil {
		return "", nil, err
	}
	if parsed.Scheme == "" || parsed.Host == "" {
		return "", nil, fmt.Errorf("MOJING_AGENT_BASE_URL_INVALID")
	}
	path := strings.TrimRight(parsed.Path, "/")
	if path == "" || strings.HasSuffix(path, "/agent/ingress") {
		target := strings.TrimRight(agentBackendURL, "/")
		if path == "" {
			target += "/agent/ingress"
		}
		body, err := openAIToAgentIngress(openAICompatibleBody, traceID, sequence, verified)
		if err != nil {
			return "", nil, err
		}
		return target, body, nil
	}
	return strings.TrimRight(agentBackendURL, "/"), openAICompatibleBody, nil
}

func openAIToAgentIngress(body []byte, traceID string, sequence uint64, verified *verifiedForwardIdentity) ([]byte, error) {
	payload := map[string]any{}
	if len(body) > 0 {
		if err := json.Unmarshal(body, &payload); err != nil {
			return nil, err
		}
	}
	custom := parseAgentForwardCustom(stringFrom(payload, "custom"))
	if rawSeq, ok := custom["forward_seq"]; ok {
		switch v := rawSeq.(type) {
		case float64:
			if v > 0 {
				sequence = uint64(v)
			}
		case int:
			if v > 0 {
				sequence = uint64(v)
			}
		}
	}
	deviceID, userID, sessionID := rtcForwardIdentity(custom)
	deviceCode := dbutil.FirstText(stringFrom(custom, "device_code"), stringFrom(custom, "deviceCode"))
	tenantKey := userID
	if tenantKey == "" {
		tenantKey = "__default__"
	}
	ownerUserID := ""
	bindingID := ""
	if verified != nil {
		deviceID = verified.DeviceID
		if verified.DeviceCode != "" {
			deviceCode = verified.DeviceCode
		}
		tenantKey = verified.OwnerUserID
		ownerUserID = verified.OwnerUserID
		bindingID = verified.BindingID
		sessionID = deviceMainSessionID(verified.DeviceID)
	}

	message := openAIMessageText(payload["messages"])
	if message == "" {
		message = dbutil.FirstText(stringFrom(payload, "message"), stringFrom(payload, "content"), "继续")
	}
	ingress := map[string]any{
		"message_type": "user_message", "source": "device", "tenant_key": tenantKey, "user_id": tenantKey,
		"session_id": sessionID, "session_key": sessionID, "origin_session_id": sessionID, "origin_session_key": sessionID,
		"message": message, "device_id": deviceID, "prompt_surface": "device", "upstream_trace_id": strings.TrimSpace(traceID),
		"delivery": map[string]any{"mode": "sse", "format": "openai_compatible"},
		"model":    stringFrom(payload, "model"),
		"metadata": map[string]any{"source": "volc_rtc_agent_forward", "custom": custom, "forward_seq": sequence},
	}
	if ownerUserID != "" {
		ingress["owner_user_id"] = ownerUserID
	}
	if bindingID != "" {
		ingress["binding_id"] = bindingID
	}
	if deviceCode != "" {
		ingress["device_code"] = deviceCode
	}
	if messageID := dbutil.FirstText(stringFrom(custom, "message_id"), stringFrom(custom, "messageId")); messageID != "" {
		ingress["message_id"] = messageID
	}
	return json.Marshal(ingress)
}

func parseAgentForwardCustom(raw string) map[string]any {
	custom := map[string]any{}
	if strings.TrimSpace(raw) != "" {
		_ = json.Unmarshal([]byte(raw), &custom)
	}
	return custom
}

func rtcForwardIdentity(custom map[string]any) (deviceID, userID, sessionID string) {
	deviceID = dbutil.FirstText(stringFrom(custom, "device_id"), stringFrom(custom, "deviceId"))
	userID = dbutil.FirstText(stringFrom(custom, "user_id"), stringFrom(custom, "userId"))
	sessionID = deviceMainSessionID(deviceID)
	if sessionID == "" {
		sessionID = dbutil.FirstText(stringFrom(custom, "session_id"), stringFrom(custom, "sessionId"), userID)
	}
	return deviceID, userID, sessionID
}

func deviceMainSessionID(deviceID string) string {
	if strings.TrimSpace(deviceID) == "" {
		return ""
	}
	return "main:" + strings.TrimSpace(deviceID)
}

func openAIMessageText(messages any) string {
	list, ok := messages.([]any)
	if !ok {
		return ""
	}
	for i := len(list) - 1; i >= 0; i-- {
		message, ok := list[i].(map[string]any)
		if !ok {
			continue
		}
		if text := openAIContentText(message["content"]); text != "" {
			return text
		}
	}
	return ""
}

func openAIContentText(content any) string {
	switch value := content.(type) {
	case string:
		return strings.TrimSpace(value)
	case []any:
		parts := make([]string, 0, len(value))
		for _, part := range value {
			item, ok := part.(map[string]any)
			if !ok {
				continue
			}
			if text := strings.TrimSpace(stringFrom(item, "text")); text != "" {
				parts = append(parts, text)
			}
		}
		return strings.TrimSpace(strings.Join(parts, "\n"))
	default:
		return ""
	}
}

func stringFrom(m map[string]any, key string) string {
	if v, ok := m[key]; ok {
		if s, ok := v.(string); ok {
			return strings.TrimSpace(s)
		}
	}
	return ""
}

func stringFieldJSON(body []byte, key string) string {
	if len(body) == 0 {
		return ""
	}
	var payload map[string]any
	if json.Unmarshal(body, &payload) != nil {
		return ""
	}
	return stringFrom(payload, key)
}
