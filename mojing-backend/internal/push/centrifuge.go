// Package push 封装了向 Centrifugo 实时推送网关广播消息的 HTTP Server API 客户端（基于 resty）。
// 在三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包是后端所有实时事件推送的统一出口：无论是任务状态变更（status）、用户主动操作（tasks），
// 还是硬件端多模态对话流（dialogue），最终都通过本包将标准化负载推送到 Centrifugo，
// 再由 Centrifugo 通过 WebSocket 下发至微信小程序。
// 发送协议格式（channel 命名与外层 envelope 结构）与原 HotGo 服务保持完全一致，确保小程序端零感知迁移。
package push

import (
	"context"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/go-resty/resty/v2"

	"mojing-backend/internal/platform"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/tidwall/gjson"
)

// Message 表示一条待推送到 Centrifugo 指定频道的实时消息。
type Message struct {
	// Channel 目标频道名，通常由 UserChannel 生成（如 "user:<uid>:tasks"）。
	Channel string
	// TraceID 全链路追踪 ID，用于关联上游请求、Kafka 事件与前端推送日志。
	TraceID string
	// TaskID 关联的后台任务 ID（非任务类事件可为空）。
	TaskID string
	// EventType 实时事件类型（如 "task.changed"、"notification.created"、"messages.chunk"）。
	EventType string
	// Status 任务状态快照（如 "completed"、"failed"），供日志观测。
	Status string
	// Data 最终序列化下发给小程序客户端的 JSON 负载主体。
	Data map[string]any
}

// Event 表示各业务域构造的标准用户实时事件输入结构体。
type Event struct {
	// EventID 事件全局唯一标识（用于前端去重，通常对应 Kafka msg_id 或 uuid）。
	EventID string
	// EventType 面向小程序端的事件名称（如 "task.changed"、"messages.changed"）。
	EventType string
	// UserID 目标用户 ID。
	UserID string
	// SourceType 事件源类型（如 "task"、"notification"、"chat_session"）。
	SourceType string
	// SourceID 事件源实体 ID（如 task_id、session_id）。
	SourceID string
	// TraceID 分布式链路追踪 ID。
	TraceID string
	// OccurredAt 事件发生时间（RFC3339 / RFC3339Nano 字符串）。
	OccurredAt string
	// Data 业务明细字段字典。
	Data map[string]any
}

// Publisher 抽象了实时消息发布能力，便于在 Centrifugo 关闭或单测时替换为 LogPublisher。
type Publisher interface {
	Publish(ctx context.Context, message Message) error
}

// publishTotal 统计 Centrifugo HTTP 发布尝试次数，按结果标签（ok / error）区分，
// 注意每次重试失败都会计入一次 error，以便观测单次网络抖动与重试放大效应。
var publishTotal = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "mojing_centrifuge_publish_attempts_total",
	Help: "Centrifugo publish attempts by result.",
}, []string{"result"})

// UserChannel 按统一命名规范生成微信小程序订阅的用户私有频道名：user:<userID>:<kind>。
// 参数：userID 为用户唯一 ID；kind 为频道分类（tasks / devices / messages / notifications）。
func UserChannel(userID, kind string) string {
	return "user:" + strings.TrimSpace(userID) + ":" + strings.TrimSpace(kind)
}

// NewUserEvent 将业务域 Event 组装为与 HotGo 协议一致的 Centrifugo Message。
// 参数：userID 为接收者用户 ID；channelKind 为频道后缀（如 "tasks"、"messages"）；event 为业务事件详情。
// 返回：可直接交给 Publisher.Publish 发送的标准 Message。
func NewUserEvent(userID, channelKind string, event Event) Message {
	userID = strings.TrimSpace(userID)
	// 若调用方未在 event.UserID 重复赋值，自动回填外部传入的 userID。
	if strings.TrimSpace(event.UserID) == "" {
		event.UserID = userID
	}
	// 防止 Data 为 nil 时外层 map 取值异常或序列化成 JSON null。
	if event.Data == nil {
		event.Data = map[string]any{}
	}
	taskID, _ := event.Data["task_id"].(string)
	// 当事件源明确为 "task" 时，以 SourceID 作为权威 task_id 覆盖。
	if event.SourceType == "task" {
		taskID = event.SourceID
	}
	status, _ := event.Data["status"].(string)
	return Message{
		Channel:   UserChannel(userID, channelKind),
		TraceID:   event.TraceID,
		TaskID:    taskID,
		EventType: event.EventType,
		Status:    status,
		Data: map[string]any{
			"event_id":    event.EventID,
			"event_type":  event.EventType,
			"user_id":     event.UserID,
			"source_type": event.SourceType,
			"source_id":   event.SourceID,
			"trace_id":    event.TraceID,
			"occurred_at": event.OccurredAt,
			"data":        event.Data,
		},
	}
}

// HTTPPublisher 通过 Centrifugo HTTP Server API（/api）同步发布消息，支持有限次线性退避重试。
type HTTPPublisher struct {
	// rest 预配置了 BaseURL、超时、API Key 认证头及响应体大小上限的 resty 客户端。
	rest *resty.Client
	// attempts 最大尝试次数（含首次请求，至少为 1）。
	attempts int
}

// NewHTTPPublisher 初始化 Centrifugo HTTP 发布器。
// 参数：
//   - apiURL: Centrifugo HTTP API 地址（如 "http://centrifugo:8000/api"）；
//   - key: Centrifugo Server API Key（以 "apikey <key>" 放在 Authorization 头）；
//   - timeout: 单次 HTTP 请求超时（<=0 时默认 3 秒）；
//   - attempts: 总尝试次数（<1 时强制兜底为 1）。
func NewHTTPPublisher(apiURL, key string, timeout time.Duration, attempts int) *HTTPPublisher {
	if timeout <= 0 {
		timeout = 3 * time.Second
	}
	return &HTTPPublisher{
		rest: platform.NewRestyClient(apiURL, timeout).
			SetHeader("Content-Type", "application/json").
			SetHeader("Authorization", "apikey "+key).
			// 限制响应体最大读取 1 MiB（1 << 20 字节），防止异常上游响应打爆内存。
			SetResponseBodyLimit(1 << 20),
		attempts: max(attempts, 1),
	}
}

// Publish 向 Centrifugo 发送 publish 指令，失败后按线性退避重试（第 2 次等 200ms，第 3 次等 400ms...）。
// 退避期间监听 ctx.Done()，确保服务停机或上游请求取消时能立即中止等待。
func (p *HTTPPublisher) Publish(ctx context.Context, message Message) error {
	// Centrifugo v5 HTTP API 标准格式：{"method": "publish", "params": {"channel": ..., "data": ...}}。
	body := map[string]any{
		"method": "publish",
		"params": map[string]any{"channel": message.Channel, "data": message.Data},
	}
	var lastErr error
	for attempt := 1; attempt <= p.attempts; attempt++ {
		if attempt > 1 {
			// 第 2 次尝试前等待 200ms，第 3 次前等待 400ms，依此类推。
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(time.Duration(attempt-1) * 200 * time.Millisecond):
			}
		}
		if lastErr = p.send(ctx, body); lastErr == nil {
			publishTotal.WithLabelValues("ok").Inc()
			return nil
		}
		publishTotal.WithLabelValues("error").Inc()
	}
	return fmt.Errorf("centrifuge publish failed after %d attempts: %w", p.attempts, lastErr)
}

// send 执行单次 HTTP POST 请求，同时校验 HTTP 状态码与 Centrifugo 业务层 error 字段。
// 注意：Centrifugo 在参数错误或内部报错时可能返回 HTTP 200 OK 但响应 JSON 中带有 "error" 对象，
// 因此必须通过 gjson 检查 resp.Body() 中的 "error" 节点是否存在。
func (p *HTTPPublisher) send(ctx context.Context, body map[string]any) error {
	resp, err := p.rest.R().SetContext(ctx).SetBody(body).Post("")
	if err != nil {
		return err
	}
	if resp.IsError() {
		return fmt.Errorf("centrifuge api status: %s", resp.Status())
	}
	if errNode := gjson.GetBytes(resp.Body(), "error"); errNode.Exists() {
		return fmt.Errorf("centrifuge api error %d: %s", errNode.Get("code").Int(), errNode.Get("message").String())
	}
	return nil
}

// LogPublisher 是当 Centrifugo 未启用时的降级实现（Null Object 模式），
// 同时在内存中线程安全地记录所有已发布消息，便于集成测试直接断言推送内容。
type LogPublisher struct {
	Logger *slog.Logger

	mu        sync.Mutex
	published []Message
}

// Publish 将消息追加到内存切片并输出一条 Debug 日志，始终返回 nil。
func (p *LogPublisher) Publish(ctx context.Context, message Message) error {
	p.mu.Lock()
	p.published = append(p.published, message)
	p.mu.Unlock()
	if p.Logger != nil {
		p.Logger.DebugContext(ctx, "centrifuge disabled, event not sent",
			"channel", message.Channel, "event_type", message.EventType, "task_id", message.TaskID)
	}
	return nil
}

// Published 返回已捕获消息的浅拷贝切片，供测试安全读取而不与并发 Publish 产生数据竞争。
func (p *LogPublisher) Published() []Message {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]Message(nil), p.published...)
}
