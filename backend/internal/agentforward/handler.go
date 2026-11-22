// Package agentforward proxies Volc Custom LLM OpenAI-compatible requests to mojing_agent.
// 在三端架构（小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包是硬件魔镜语音链路（火山引擎 RTC Custom LLM 回调）的适配器网关：
// 1. 接收火山 RTC 发来的 OpenAI Chat Completions 兼容请求；
// 2. 将其翻译为 mojing_agent `/agent/ingress` 标准请求（支持保留或自增 forward_seq、提取 device_id -> main:{device_id} 会话键）；
// 3. 以 SSE 流式方式将 mojing_agent 返回的 OpenAI 兼容切片实时 Flush 透传回火山 RTC。
package agentforward

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mojing-backend/internal/dbutil"
	"net/http"
	"net/url"
	"strings"
	"sync/atomic"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/config"
	"mojing-backend/internal/platform"
)

// Handler 处理火山引擎 Custom LLM 到 mojing_agent 的转发请求。
type Handler struct {
	// cfg 保存全局运行配置（主要读取 AgentBaseURL）。
	cfg config.Config
	// client 复用连接池的 HTTP 客户端，超时 10 分钟以容纳长流式推理。
	client *http.Client
	// seq 进程级无锁原子递增序号，用于在请求未携带 custom.forward_seq 时提供单调递增的转发序号。
	seq atomic.Uint64
}

// New 构造 agentforward 处理器，初始化 10 分钟长连接流式 HTTP 客户端。
func New(cfg config.Config) *Handler {
	return &Handler{
		cfg:    cfg,
		client: platform.NewHTTPClient(10 * time.Minute),
	}
}

// Register 在 Gin 路由上注册 POST 转发端点，默认路径为 "/agent/forward/v1/chat/completions"。
func (h *Handler) Register(r gin.IRoutes, path string) {
	path = strings.TrimSpace(path)
	if path == "" {
		path = "/agent/forward/v1/chat/completions"
	}
	r.POST(path, h.forward)
}

// forward 是转发主流程：
// 1. 校验 AgentBaseURL 与安全限制请求体大小（4MB LimitReader）；
// 2. 翻译目标 URL 与 OpenAI -> Ingress 请求体，保留或生成 forward_seq；
// 3. 使用 context.WithoutCancel 脱离 Gin 请求全局短超时，并透传头与 traceparent；
// 4. 先校验上游 2xx 状态码，再写入 SSE 响应头（防止错误响应被当作 SSE 流返回）；
// 5. 使用 4KB 缓冲区 + http.Flusher 逐块零缓冲透传流数据。
func (h *Handler) forward(c *gin.Context) {
	baseURL := strings.TrimRight(strings.TrimSpace(h.cfg.AgentBaseURL), "/")
	if baseURL == "" {
		c.JSON(http.StatusBadGateway, gin.H{
			"code": "AGENT_FORWARD_FAILED", "message": "MOJING_AGENT_BASE_URL_REQUIRED",
			"timestamp": time.Now().Format(time.RFC3339Nano),
		})
		return
	}
	// 使用 io.LimitReader 限制单次请求体最大 4MB，防止恶意或异常超大负载打爆内存。
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, 4<<20))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	traceID := platform.TraceID(c.Request.Context())
	// 原子自增兜底序号，并在目标为 /agent/ingress 时将 OpenAI 请求翻译为 mojing_agent ingress 载荷。
	targetURL, forwardBody, err := agentForwardTarget(baseURL, body, traceID, h.seq.Add(1))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	// 关键并发与生命周期设计：使用 context.WithoutCancel 剥离上游请求中间件可能附带的短超时/取消信号，
	// isLongLivedRequest 已豁免短请求超时；直接继承请求 Context 并在断连时中止下游推理，最久保留 10 分钟。
	ctx, cancel := context.WithTimeout(c.Request.Context(), 10*time.Minute)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, targetURL, bytes.NewReader(forwardBody))
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": err.Error()})
		return
	}
	// 先透传安全客户端请求头，跳过逐跳头与 accept-encoding，避免污染 SSE 解码与上游帧协议。
	hopByHop := map[string]bool{
		"host": true, "content-length": true, "connection": true, "keep-alive": true,
		"proxy-authenticate": true, "proxy-authorization": true, "te": true,
		"trailers": true, "trailer": true, "transfer-encoding": true,
		"upgrade": true, "accept-encoding": true,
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
	// 最后固定转发内容协商头，防止客户端 Header 覆盖 SSE/JSON 协议。
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "text/event-stream")
	if req.Header.Get("X-Trace-Id") == "" {
		req.Header.Set("X-Trace-Id", traceID)
	}
	// 若请求头未携带会话亲和键 X-Mojing-Session-Key，则尝试从请求体 custom JSON 中解析 device_id 并生成 main:{device_id}。
	if sessionKey := req.Header.Get("X-Mojing-Session-Key"); sessionKey == "" {
		if _, _, sessionID := rtcForwardIdentity(parseAgentForwardCustom(stringFieldJSON(body, "custom"))); sessionID != "" {
			req.Header.Set("X-Mojing-Session-Key", sessionID)
		}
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
	// 关键协议防坑：必须在确认上游返回 2xx 之后才设置 text/event-stream 响应头！
	// 若提前设置 SSE 头再调用 c.JSON(502, ...)，会导致响应头已被提交或 Content-Type 冲突。
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		preview, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		c.JSON(http.StatusBadGateway, gin.H{"code": "AGENT_FORWARD_FAILED", "message": strings.TrimSpace(string(preview))})
		return
	}
	// 写入 SSE 必需响应头；X-Accel-Buffering: no 禁用 Nginx 等反向代理缓冲，保证首字延迟最低。
	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("X-Accel-Buffering", "no")
	buf := make([]byte, 4096)
	flusher, _ := c.Writer.(http.Flusher)
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, writeErr := c.Writer.Write(buf[:n]); writeErr != nil {
				// 下游（火山 RTC）已关闭连接或写入失败，直接结束代理循环。
				return
			}
			// 每次写入后立即 Flush，确保流式 token 实时推送而不滞留在框架/标准库缓冲区。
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

// agentForwardTarget 根据配置的 AgentBaseURL 路径决定工作模式：
//   - 若无路径或路径以 "/agent/ingress" 结尾：自动补全 "/agent/ingress" 并将 OpenAI 请求转换为 Mojing Ingress 格式；
//   - 若配置了完整自定义路径（非 "/agent/ingress"）：原样透传原始请求体（兼容直接指向 OpenAI 兼容服务端点）。
func agentForwardTarget(agentBackendURL string, openAICompatibleBody []byte, traceID string, sequence uint64) (string, []byte, error) {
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
		body, err := openAIToAgentIngress(openAICompatibleBody, traceID, sequence)
		if err != nil {
			return "", nil, err
		}
		return target, body, nil
	}
	return strings.TrimRight(agentBackendURL, "/"), openAICompatibleBody, nil
}

// openAIToAgentIngress 将火山引擎 Custom LLM（OpenAI Chat Completions 风格）请求体翻译为 mojing_agent `/agent/ingress` 请求体。
// 关键映射规则：
//   - forward_seq: 若 custom JSON 中自带正数 forward_seq（JSON float64 或 int），优先保留上游序号，否则使用进程原子 seq；
//   - 会话映射: 优先使用 "main:" + device_id 作为 session_id，实现硬件端语音与 App 历史面板的同会话聚合；
//   - delivery: 指定 mode="sse", format="openai_compatible"，让 mojing_agent 直接按 OpenAI chunk 格式吐流；
//   - tenant_key: 缺失 user_id 时兜底为 "__default__"，确保未绑定场景仍可完成测试/唤醒响应。
func openAIToAgentIngress(body []byte, traceID string, sequence uint64) ([]byte, error) {
	payload := map[string]any{}
	if len(body) > 0 {
		if err := json.Unmarshal(body, &payload); err != nil {
			return nil, err
		}
	}
	// 解析火山 RTC 透传的 custom 字符串（其内部通常是一段 JSON 序列化字符串）。
	custom := parseAgentForwardCustom(stringFrom(payload, "custom"))
	// 若上游已携带正整数 forward_seq，则保留之（支持跨节点重试或压测端指定序号）。
	if rawSeq, ok := custom["forward_seq"]; ok {
		switch v := rawSeq.(type) {
		case float64:
			// encoding/json 将数字默认反序列化为 float64。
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
	tenantKey := userID
	if tenantKey == "" {
		tenantKey = "__default__"
	}
	// 从 OpenAI messages 数组中反向抽取最新一条含有效文本的发言；若为空则依次兜底 message / content / "继续"。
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
	if deviceCode := dbutil.FirstText(stringFrom(custom, "device_code"), stringFrom(custom, "deviceCode")); deviceCode != "" {
		ingress["device_code"] = deviceCode
	}
	if messageID := dbutil.FirstText(stringFrom(custom, "message_id"), stringFrom(custom, "messageId")); messageID != "" {
		ingress["message_id"] = messageID
	}
	return json.Marshal(ingress)
}

// parseAgentForwardCustom 容错解析 OpenAI 请求体中的 custom JSON 字符串，空串或非法 JSON 均安全返回空 map。
func parseAgentForwardCustom(raw string) map[string]any {
	custom := map[string]any{}
	if strings.TrimSpace(raw) != "" {
		_ = json.Unmarshal([]byte(raw), &custom)
	}
	return custom
}

// rtcForwardIdentity 从 custom 字典中兼容提取蛇形/驼峰格式的 device_id 与 user_id，
// 并推导出硬件主会话 ID（优先 "main:{device_id}"，否则依次回退 custom.session_id / sessionId / userID）。
func rtcForwardIdentity(custom map[string]any) (deviceID, userID, sessionID string) {
	deviceID = dbutil.FirstText(stringFrom(custom, "device_id"), stringFrom(custom, "deviceId"))
	userID = dbutil.FirstText(stringFrom(custom, "user_id"), stringFrom(custom, "userId"))
	sessionID = deviceMainSessionID(deviceID)
	if sessionID == "" {
		sessionID = dbutil.FirstText(stringFrom(custom, "session_id"), stringFrom(custom, "sessionId"), userID)
	}
	return deviceID, userID, sessionID
}

// deviceMainSessionID 生成设备级主对话会话 ID（格式："main:<device_id>"）。
func deviceMainSessionID(deviceID string) string {
	if strings.TrimSpace(deviceID) == "" {
		return ""
	}
	return "main:" + strings.TrimSpace(deviceID)
}

// openAIMessageText 从 OpenAI messages 列表末尾向前扫描，返回最近一条非空文本消息。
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

// openAIContentText 兼容提取 OpenAI 消息的 content 字段：
// 支持纯字符串（string）以及多模态片段数组（[]any，拼接其中所有含 "text" 字段的文本片段）。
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

// stringFrom 安全地从 map[string]any 读取字符串字段并去除首尾空白。
func stringFrom(m map[string]any, key string) string {
	if v, ok := m[key]; ok {
		if s, ok := v.(string); ok {
			return strings.TrimSpace(s)
		}
	}
	return ""
}

// stringFieldJSON 从原始 JSON 字节中快速提取指定顶层字符串字段。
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
