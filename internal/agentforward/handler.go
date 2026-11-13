// Package agentforward proxies Volc Custom LLM OpenAI-compatible requests to mojing_agent.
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
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/config"
	"mojing-backend/internal/platform"
)

type Handler struct {
	cfg    config.Config
	client *http.Client
}

func New(cfg config.Config) *Handler {
	return &Handler{
		cfg: cfg,
		client: &http.Client{
			Timeout: 10 * time.Minute,
		},
	}
}

func (h *Handler) Register(r gin.IRoutes, path string) {
	path = strings.TrimSpace(path)
	if path == "" {
		path = "/agent/forward/v1/chat/completions"
	}
	r.POST(path, h.forward)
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
	targetURL, forwardBody, err := agentForwardTarget(baseURL, body, traceID, 1)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	ctx := context.WithoutCancel(c.Request.Context())
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, targetURL, bytes.NewReader(forwardBody))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "text/event-stream")
	for key, values := range c.Request.Header {
		if len(values) == 0 || strings.EqualFold(key, "host") || strings.EqualFold(key, "content-length") {
			continue
		}
		req.Header.Set(key, values[0])
	}
	if req.Header.Get("X-Trace-Id") == "" {
		req.Header.Set("X-Trace-Id", traceID)
	}
	if sessionKey := req.Header.Get("X-Mojing-Session-Key"); sessionKey == "" {
		if _, _, sessionID := rtcForwardIdentity(parseAgentForwardCustom(stringFieldJSON(body, "custom"))); sessionID != "" {
			req.Header.Set("X-Mojing-Session-Key", sessionID)
		}
	}
	if tp := agent.FormatTraceparent(traceID); tp != "" {
		req.Header.Set("traceparent", tp)
	}

	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("X-Accel-Buffering", "no")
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
	buf := make([]byte, 4096)
	flusher, _ := c.Writer.(http.Flusher)
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			_, _ = c.Writer.Write(buf[:n])
			if flusher != nil {
				flusher.Flush()
			}
		}
		if readErr == io.EOF {
			return
		}
		if readErr != nil {
			if errors.Is(readErr, context.Canceled) {
				return
			}
			return
		}
	}
}

func agentForwardTarget(agentBackendURL string, openAICompatibleBody []byte, traceID string, sequence uint64) (string, []byte, error) {
	parsed, err := url.Parse(agentBackendURL)
	if err != nil {
		return "", nil, err
	}
	if parsed.Scheme == "" || parsed.Host == "" {
		return "", nil, fmt.Errorf("MOJING_AGENT_BASE_URL_INVALID")
	}
	path := strings.TrimRight(parsed.Path, "/")
	if path == "" {
		return strings.TrimRight(agentBackendURL, "/") + "/v1/chat/completions", openAICompatibleBody, nil
	}
	if strings.HasSuffix(path, "/agent/ingress") {
		body, err := openAIToAgentIngress(openAICompatibleBody, traceID, sequence)
		if err != nil {
			return "", nil, err
		}
		return strings.TrimRight(agentBackendURL, "/"), body, nil
	}
	return strings.TrimRight(agentBackendURL, "/"), openAICompatibleBody, nil
}

func openAIToAgentIngress(body []byte, traceID string, sequence uint64) ([]byte, error) {
	payload := map[string]any{}
	if len(body) > 0 {
		if err := json.Unmarshal(body, &payload); err != nil {
			return nil, err
		}
	}
	custom := parseAgentForwardCustom(stringFrom(payload, "custom"))
	deviceID, userID, sessionID := rtcForwardIdentity(custom)
	tenantKey := userID
	if tenantKey == "" {
		tenantKey = "__default__"
	}
	message := openAIMessageText(payload["messages"])
	if message == "" {
		message = firstNonEmpty(stringFrom(payload, "message"), stringFrom(payload, "content"), "继续")
	}
	ingress := map[string]any{
		"message_type": "user_message", "source": "device", "tenant_key": tenantKey, "user_id": tenantKey,
		"session_id": sessionID, "session_key": sessionID, "origin_session_id": sessionID, "origin_session_key": sessionID,
		"message": message, "device_id": deviceID, "prompt_surface": "device", "upstream_trace_id": strings.TrimSpace(traceID),
		"delivery": map[string]any{"mode": "sse", "format": "openai_compatible"},
		"model":    stringFrom(payload, "model"),
		"metadata": map[string]any{"source": "volc_rtc_agent_forward", "custom": custom, "forward_seq": sequence},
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
	deviceID = firstNonEmpty(stringFrom(custom, "device_id"), stringFrom(custom, "deviceId"))
	userID = firstNonEmpty(stringFrom(custom, "user_id"), stringFrom(custom, "userId"))
	sessionID = deviceMainSessionID(deviceID)
	if sessionID == "" {
		sessionID = firstNonEmpty(stringFrom(custom, "session_id"), stringFrom(custom, "sessionId"), userID)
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

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
