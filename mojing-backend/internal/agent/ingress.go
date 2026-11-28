// 本文件（ingress.go）实现 mojing-backend 对 mojing_agent 对话入口（/agent/ingress）
// 与会话边界重置接口（/agent/sessions/{session_id}/boundary）的调用客户端 IngressClient。
// 同时提供 W3C Trace Context（traceparent 请求头）的确定性生成工具 FormatTraceparent，
// 打通小程序 -> Go 后端 -> Python Agent 的全链路分布式追踪。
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
	"mojing-backend/internal/dbutil"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/platform"
)

const (
	// defaultIngressTimeout 为单次流式对话（/agent/ingress）的默认总超时（10 分钟），适应长链路专家推理与多工具调用。
	defaultIngressTimeout = 10 * time.Minute
	// defaultBoundaryTimeout 为会话边界重置接口的默认超时（10 秒）。
	defaultBoundaryTimeout = 10 * time.Second
)

// IngressClient calls mojing_agent chat ingress and session boundary APIs.
// Unlike Client (task actions), these endpoints do not use the projection token.
// 中文说明：IngressClient 同时持有两个底层客户端：
//   - rest: 基于 resty，服务短平快的 JSON 接口（如 /boundary），内置 10s 超时与 64KB 响应上限；
//   - http: 标准库 *http.Client，专门服务长时间 SSE 流式代理（/agent/ingress），避免框架自动缓冲或误截断流式响应。
type IngressClient struct {
	// baseURL 为 mojing_agent 根地址（不含末尾 "/"）。
	baseURL string
	// internalToken 为网关/业务总管访问 mojing_agent 的共享内部鉴权凭证。
	internalToken string
	// rest 用于普通 JSON API 调用（如 RecordBoundary）。
	rest *resty.Client
	// http 用于流式 SSE POST 调用（Stream）。
	http *http.Client
}

// NewIngressClient 初始化 IngressClient。
// 参数：
//   - baseURL: mojing_agent 根地址；为空时返回未配置实例（Configured() 返回 false），上层可降级为本地兜底响应。
//   - timeout: 流式请求总超时；若 <= 0 则回落为 defaultIngressTimeout（10 分钟）。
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
			// 限制边界接口响应体最大 64KB，防止意外超大响应引发内存膨胀。
			SetResponseBodyLimit(64 << 10),
		http: platform.NewHTTPClient(timeout),
	}
}

// Configured 返回 IngressClient 是否已完成有效配置（非空指针、非空 baseURL、非空 http.Client）。
func (c *IngressClient) Configured() bool {
	return c != nil && c.baseURL != "" && c.http != nil
}

// WithInternalToken 配置访问 mojing_agent 的共享内部网关授权凭证。
func (c *IngressClient) WithInternalToken(token string) *IngressClient {
	if c == nil {
		return nil
	}
	tok := strings.TrimSpace(token)
	c.internalToken = tok
	if tok != "" && c.rest != nil {
		c.rest.SetAuthToken(tok).SetHeader("X-Mojing-Internal-Token", tok)
	}
	return c
}

// BoundaryReq resets the Agent short-term prompt window for a session.
// 表示一次会话边界重置请求（例如用户在小程序点击“清空上下文/开启新话题”）。
type BoundaryReq struct {
	// SessionID 目标会话 ID。
	SessionID string
	// UserID 所属用户 UUID，同时作为 X-Tenant-Key 与 tenant_key 传入 Agent。
	UserID string
	// TraceID 链路追踪 ID（可选），将同步转为 X-Trace-Id 与 W3C traceparent 请求头。
	TraceID string
}

// RecordBoundary POSTs /agent/sessions/{id}/boundary.
// 通知 mojing_agent 在指定会话记录上下文边界，使其截断/归档短期记忆窗口。
func (c *IngressClient) RecordBoundary(ctx context.Context, req BoundaryReq) (map[string]any, error) {
	sessionID, userID := strings.TrimSpace(req.SessionID), strings.TrimSpace(req.UserID)
	if !c.Configured() {
		return nil, fmt.Errorf("MOJING_AGENT_BASE_URL_REQUIRED")
	}
	if sessionID == "" || userID == "" {
		return nil, fmt.Errorf("session boundary requires session and user")
	}
	headers := map[string]string{"X-Tenant-Key": userID}
	// 透传上游或 Context 中的 TraceID 并生成符合 W3C 标准的 traceparent 头。
	tid := strings.TrimSpace(req.TraceID)
	if tid == "" {
		tid = strings.TrimSpace(platform.TraceID(ctx))
	}
	if tid != "" {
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
	// 先用 gjson 确认顶层是 JSON Object，再反序列化为 map 返回给业务层。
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
// 描述向 mojing_agent `/agent/ingress` 发起的一次完整对话请求（支持小程序端与硬件设备端）。
type IngressRequest struct {
	// TenantKey 租户/用户标识（在 C 端通常与 user_id 一致）。
	TenantKey string
	// SessionID 当前会话 ID。
	SessionID string
	// OriginSessionID 原始会话 ID（多用于设备跨端映射溯源）。
	OriginSessionID string
	// Message 本轮用户文本内容。
	Message string
	// MessageID 已落库的 Go 侧用户消息 ID（关联 hotgo_chat_user_message_id）。
	MessageID string
	// Media 媒体访问 URL 列表（内部会自动去重和过滤空值）。
	Media []string
	// ReportID 关联皮肤报告 ID（可选）。
	ReportID string
	// CapturePhoto 是否允许/启用联动拍照能力。
	CapturePhoto bool
	// Source 请求来源（如 "app"、"device"，默认 "app"）。
	Source string
	// PromptSurface Prompt 场景面标识（如 "app"、"device"，未填时由 Source 推导）。
	PromptSurface string
	// DeviceID 关联硬件设备 UUID（可选）。
	DeviceID string
	// DeviceCode 关联硬件设备编码（可选）。
	DeviceCode string
	// TraceID 上游链路追踪 ID。
	TraceID string
	// Metadata 附加业务元数据（如 analysis_id、decision 确认状态等）。
	Metadata map[string]any
	// Location 用户地理/气候上下文（可选）。
	Location map[string]any
	// ProjectCard 业务事件卡片投影钩子：当 Agent 流吐出 business_event 时由调用方实时落库并返还标准化卡片。
	ProjectCard func(card map[string]any, eventID string) (map[string]any, error)
}

// StreamResult is the text/cards collected while proxying the Agent SSE.
// 保存整条 SSE 流消费完毕后聚合出的最终文本与卡片，供 chat 模块落库持久化。
type StreamResult struct {
	// AssistantText 拼接完成的完整助手文本（含 [BREAK] 分段标记）。
	AssistantText string
	// Card 最后收到的单张卡片（兼容字段）。
	Card map[string]any
	// Cards 本轮产生的所有卡片列表（已按 card_id 去重更新）。
	Cards []map[string]any
}

// Stream posts /agent/ingress and proxies the event-stream to write.
// 核心流式代理方法：
// 1. 构造兼容协议的 JSON 载荷并向 mojing_agent 发起 SSE POST 请求；
// 2. 非 2xx 时使用 io.LimitReader 读取最多 1KB 错误预览并立即报错（Fail-Fast）；
// 3. 2xx 时循环以 4KB 缓冲区读取流字节，喂给 sseCollector 实时转换、投影并回调 write 下发至前端；
// 4. EOF 时调用 collector.Close() 冲刷残留缓冲，返回收集到的文本与卡片供持久化。
func (c *IngressClient) Stream(ctx context.Context, req IngressRequest, write func([]byte) error) (*StreamResult, error) {
	if !c.Configured() {
		return nil, fmt.Errorf("MOJING_AGENT_BASE_URL_REQUIRED")
	}
	if strings.TrimSpace(req.TraceID) == "" {
		req.TraceID = strings.TrimSpace(platform.TraceID(ctx))
	}
	body, err := json.Marshal(buildIngressPayload(req))
	if err != nil {
		return nil, err
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+"/agent/ingress", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	// 显式声明期望接收 SSE 事件流。
	httpReq.Header.Set("Accept", "text/event-stream")
	httpReq.Header.Set("Content-Type", "application/json")
	if c.internalToken != "" {
		httpReq.Header.Set("Authorization", "Bearer "+c.internalToken)
		httpReq.Header.Set("X-Mojing-Internal-Token", c.internalToken)
	}
	if sessionID := strings.TrimSpace(req.SessionID); sessionID != "" {
		// 供网关或 Agent 按会话路由/粘性调度使用的会话键。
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
	// 检查状态码必须在读流之前完成；利用 LimitReader 防止错误页面 HTML 耗尽内存。
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		preview, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		return nil, fmt.Errorf("agent ingress bad status %d: %s", resp.StatusCode, strings.TrimSpace(string(preview)))
	}
	collector := &sseCollector{write: write, projectCard: req.ProjectCard}
	reader := bufio.NewReader(resp.Body)
	buf := make([]byte, 4096)
	var pending []byte
	for {
		n, readErr := reader.Read(buf)
		if n > 0 {
			// 先剥离并缓存末尾不完整的多字节 UTF-8 序列，防止 4KB 分片处把中文字符切碎成 U+FFFD。
			if textChunk := drainUTF8Chunk(&pending, buf[:n]); textChunk != "" {
				if err := collector.Feed(textChunk); err != nil {
					return nil, err
				}
			}
		}
		if readErr == io.EOF {
			if len(pending) > 0 {
				if err := collector.Feed(string(pending)); err != nil {
					return nil, err
				}
			}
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

// drainUTF8Chunk 拼接上片残余字节并返回完整 UTF-8 有效前缀，将尾部未闭合的多字节字符保留到下一次读取。
func drainUTF8Chunk(pending *[]byte, chunk []byte) string {
	buf := make([]byte, 0, len(*pending)+len(chunk))
	buf = append(buf, *pending...)
	buf = append(buf, chunk...)
	end := len(buf)
	for i := 1; i <= 3 && i <= len(buf); i++ {
		if utf8.RuneStart(buf[len(buf)-i]) {
			if !utf8.FullRune(buf[len(buf)-i:]) {
				end = len(buf) - i
			}
			break
		}
	}
	*pending = append((*pending)[:0], buf[end:]...)
	return string(buf[:end])
}

// buildIngressPayload 将 IngressRequest 组装为 mojing_agent `/agent/ingress` 所需的请求体字典。
// 为兼容新老字段命名，同时填充 session_id/session_key、tenant_key/user_id 及历史 hotgo_* 关联字段。
func buildIngressPayload(req IngressRequest) map[string]any {
	source := dbutil.FirstText(strings.TrimSpace(req.Source), "app")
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
	// 可选字段仅在非空时写入，避免覆盖 Agent 侧默认值。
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

// dedupeText 对字符串切片执行去空白、去空串和保序去重。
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

// FormatTraceparent builds a W3C traceparent header from X-Trace-Id.
// 导出供同仓其他包（如 agentforward）复用，保证全链路 traceparent 生成规则一致。
func FormatTraceparent(traceID string) string {
	return formatTraceparent(traceID)
}

// formatTraceparent 将任意格式的 TraceID 规范化为 W3C Trace Context traceparent 头：
// 格式：<version(00)>-<32位十六进制trace-id>-<16位span-id(0000000000000001)>-<trace-flags(01, sampled)>
// 若原 TraceID 去掉 "-" 后恰好为 32 位小写十六进制（如标准 UUID），则直接复用；
// 否则对其取 SHA-256 并截断前 16 字节（32 位 hex），保证同一 TraceID 确定性地映射到同一 W3C trace-id。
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

// isHex 校验非空字符串是否仅由小写十六进制字符（0-9, a-f）组成。
func isHex(value string) bool {
	for _, r := range value {
		if (r < '0' || r > '9') && (r < 'a' || r > 'f') {
			return false
		}
	}
	return value != ""
}

// UpstreamStatusError 表示上游 Agent 返回了非 2xx HTTP 状态码。
type UpstreamStatusError struct {
	StatusCode int
	Body       string
}

func (e *UpstreamStatusError) Error() string {
	return fmt.Sprintf("agent upstream status %d: %s", e.StatusCode, e.Body)
}

// FeedbackRequest 描述向 mojing_agent `/agent/feedback` 转发的消息赞/踩反馈载荷。
type FeedbackRequest struct {
	TenantKey string
	SessionID string
	MessageID string
	TraceID   string
	Rating    string
	Comment   string
}

// SubmitFeedback 将用户对单条消息的赞/踩反馈同步投递到 mojing_agent `/agent/feedback`（独立 5s 超时）。
func (c *IngressClient) SubmitFeedback(ctx context.Context, req FeedbackRequest) error {
	if !c.Configured() || c.rest == nil {
		return fmt.Errorf("MOJING_AGENT_BASE_URL_REQUIRED")
	}
	fbCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	r := c.rest.R().
		SetContext(fbCtx).
		SetHeader("Content-Type", "application/json")
	if tk := strings.TrimSpace(req.TenantKey); tk != "" {
		r.SetHeader("X-Tenant-Key", tk)
	}
	if tid := strings.TrimSpace(req.TraceID); tid != "" {
		r.SetHeader("X-Trace-Id", tid)
	}
	payload := map[string]any{
		"trace_id":   strings.TrimSpace(req.TraceID),
		"session_id": strings.TrimSpace(req.SessionID),
		"message_id": strings.TrimSpace(req.MessageID),
		"rating":     strings.TrimSpace(req.Rating),
		"comment":    strings.TrimSpace(req.Comment),
		"user_id":    strings.TrimSpace(req.TenantKey),
	}
	resp, err := r.SetBody(payload).Post("/agent/feedback")
	if err != nil {
		return fmt.Errorf("submit agent feedback: %w", err)
	}
	if resp.IsError() {
		return &UpstreamStatusError{
			StatusCode: resp.StatusCode(),
			Body:       strings.TrimSpace(resp.String()),
		}
	}
	return nil
}
