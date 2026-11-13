package agent

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"
)

const (
	defaultIngressTimeout  = 10 * time.Minute
	defaultBoundaryTimeout = 10 * time.Second
)

// IngressClient calls mojing_agent chat ingress and session boundary APIs.
// Unlike Client (task actions), these endpoints do not use the projection token.
type IngressClient struct {
	baseURL string
	rest    *resty.Client
	http    *http.Client
}

func NewIngressClient(baseURL string, timeout time.Duration) *IngressClient {
	baseURL = strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if timeout <= 0 {
		timeout = defaultIngressTimeout
	}
	if baseURL == "" {
		return &IngressClient{}
	}
	return &IngressClient{
		baseURL: baseURL,
		rest: resty.New().
			SetBaseURL(baseURL).
			SetTimeout(defaultBoundaryTimeout).
			SetHeader("Content-Type", "application/json").
			SetResponseBodyLimit(64 << 10),
		http: &http.Client{Timeout: timeout},
	}
}

func (c *IngressClient) Configured() bool {
	return c != nil && c.baseURL != "" && c.http != nil
}

// BoundaryReq resets the Agent short-term prompt window for a session.
type BoundaryReq struct {
	SessionID string
	UserID    string
	TraceID   string
}

// RecordBoundary POSTs /agent/sessions/{id}/boundary.
func (c *IngressClient) RecordBoundary(ctx context.Context, req BoundaryReq) (map[string]any, error) {
	sessionID, userID := strings.TrimSpace(req.SessionID), strings.TrimSpace(req.UserID)
	if !c.Configured() {
		return nil, fmt.Errorf("MOJING_AGENT_BASE_URL_REQUIRED")
	}
	if sessionID == "" || userID == "" {
		return nil, fmt.Errorf("session boundary requires session and user")
	}
	headers := map[string]string{"X-Tenant-Key": userID}
	if tid := strings.TrimSpace(req.TraceID); tid != "" {
		headers["X-Trace-Id"] = tid
		if tp := formatTraceparent(tid); tp != "" {
			headers["traceparent"] = tp
		}
	}
	resp, err := c.rest.R().
		SetContext(ctx).
		SetHeaders(headers).
		SetPathParam("session_id", sessionID).
		SetBody(map[string]string{"session_id": sessionID, "tenant_key": userID}).
		Post("/agent/sessions/{session_id}/boundary")
	if err != nil {
		return nil, fmt.Errorf("AGENT_BOUNDARY_UNAVAILABLE: %w", err)
	}
	if resp.IsError() {
		return nil, fmt.Errorf("AGENT_BOUNDARY_REJECTED: status %d", resp.StatusCode())
	}
	doc := gjson.ParseBytes(resp.Body())
	if !doc.IsObject() {
		return nil, fmt.Errorf("AGENT_BOUNDARY_INVALID_RESPONSE")
	}
	out := map[string]any{}
	if err := json.Unmarshal(resp.Body(), &out); err != nil || out == nil {
		return nil, fmt.Errorf("AGENT_BOUNDARY_INVALID_RESPONSE")
	}
	return out, nil
}

// IngressRequest is one app (or device) turn forwarded to /agent/ingress.
type IngressRequest struct {
	TenantKey       string
	SessionID       string
	OriginSessionID string
	Message         string
	MessageID       string
	Media           []string
	ReportID        string
	CapturePhoto    bool
	Source          string
	PromptSurface   string
	DeviceID        string
	DeviceCode      string
	TraceID         string
	Metadata        map[string]any
	Location        map[string]any
	ProjectCard     func(card map[string]any, eventID string) (map[string]any, error)
}

// StreamResult is the text/cards collected while proxying the Agent SSE.
type StreamResult struct {
	AssistantText string
	Card          map[string]any
	Cards         []map[string]any
}

// Stream posts /agent/ingress and proxies the event-stream to write.
func (c *IngressClient) Stream(ctx context.Context, req IngressRequest, write func([]byte) error) (*StreamResult, error) {
	if !c.Configured() {
		return nil, fmt.Errorf("MOJING_AGENT_BASE_URL_REQUIRED")
	}
	body, err := json.Marshal(buildIngressPayload(req))
	if err != nil {
		return nil, err
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+"/agent/ingress", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	httpReq.Header.Set("Accept", "text/event-stream")
	httpReq.Header.Set("Content-Type", "application/json")
	if sessionID := strings.TrimSpace(req.SessionID); sessionID != "" {
		httpReq.Header.Set("X-Mojing-Session-Key", sessionID)
	}
	if tid := strings.TrimSpace(req.TraceID); tid != "" {
		httpReq.Header.Set("X-Trace-Id", tid)
		if tp := formatTraceparent(tid); tp != "" {
			httpReq.Header.Set("traceparent", tp)
		}
	}
	resp, err := c.http.Do(httpReq)
	if err != nil {
		return nil, fmt.Errorf("AGENT_INGRESS_UNREACHABLE: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		preview, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		return nil, fmt.Errorf("agent ingress bad status %d: %s", resp.StatusCode, strings.TrimSpace(string(preview)))
	}
	collector := &sseCollector{write: write, projectCard: req.ProjectCard}
	reader := bufio.NewReader(resp.Body)
	buf := make([]byte, 4096)
	for {
		n, readErr := reader.Read(buf)
		if n > 0 {
			if err := collector.Feed(string(buf[:n])); err != nil {
				return nil, err
			}
		}
		if readErr == io.EOF {
			break
		}
		if readErr != nil {
			return nil, readErr
		}
	}
	if err := collector.Close(); err != nil {
		return nil, err
	}
	return &StreamResult{AssistantText: collector.Text(), Card: collector.Card, Cards: collector.Cards}, nil
}

func buildIngressPayload(req IngressRequest) map[string]any {
	source := firstNonEmpty(strings.TrimSpace(req.Source), "app")
	promptSurface := strings.TrimSpace(req.PromptSurface)
	if promptSurface == "" {
		if source == "device" {
			promptSurface = "device"
		} else {
			promptSurface = "app"
		}
	}
	sessionID := strings.TrimSpace(req.SessionID)
	payload := map[string]any{
		"message_type":               "user_message",
		"source":                     source,
		"tenant_key":                 strings.TrimSpace(req.TenantKey),
		"user_id":                    strings.TrimSpace(req.TenantKey),
		"session_id":                 sessionID,
		"session_key":                sessionID,
		"origin_session_id":          strings.TrimSpace(req.OriginSessionID),
		"origin_session_key":         strings.TrimSpace(req.OriginSessionID),
		"message":                    req.Message,
		"message_id":                 strings.TrimSpace(req.MessageID),
		"media":                      dedupeText(req.Media),
		"prompt_surface":             promptSurface,
		"capture_photo_enabled":      req.CapturePhoto,
		"delivery":                   map[string]any{"mode": "sse", "format": "mojing"},
		"metadata":                   req.Metadata,
		"upstream_trace_id":          strings.TrimSpace(req.TraceID),
		"hotgo_chat_session_id":      sessionID,
		"hotgo_chat_user_message_id": strings.TrimSpace(req.MessageID),
	}
	if req.Location != nil {
		payload["location"] = req.Location
	}
	if reportID := strings.TrimSpace(req.ReportID); reportID != "" {
		payload["report_id"] = reportID
	}
	if deviceID := strings.TrimSpace(req.DeviceID); deviceID != "" {
		payload["device_id"] = deviceID
	}
	if deviceCode := strings.TrimSpace(req.DeviceCode); deviceCode != "" {
		payload["device_code"] = deviceCode
	}
	return payload
}

func dedupeText(values []string) []string {
	out := make([]string, 0, len(values))
	seen := map[string]struct{}{}
	for _, value := range values {
		text := strings.TrimSpace(value)
		if text == "" {
			continue
		}
		if _, ok := seen[text]; ok {
			continue
		}
		seen[text] = struct{}{}
		out = append(out, text)
	}
	return out
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return v
		}
	}
	return ""
}

// FormatTraceparent builds a W3C traceparent header from X-Trace-Id.
func FormatTraceparent(traceID string) string {
	return formatTraceparent(traceID)
}

func formatTraceparent(traceID string) string {
	text := strings.ToLower(strings.ReplaceAll(strings.TrimSpace(traceID), "-", ""))
	if len(text) == 32 && isHex(text) {
		return "00-" + text + "-0000000000000001-01"
	}
	if text == "" {
		return ""
	}
	sum := sha256.Sum256([]byte(text))
	return "00-" + hex.EncodeToString(sum[:16]) + "-0000000000000001-01"
}

func isHex(value string) bool {
	for _, r := range value {
		if (r < '0' || r > '9') && (r < 'a' || r > 'f') {
			return false
		}
	}
	return value != ""
}
