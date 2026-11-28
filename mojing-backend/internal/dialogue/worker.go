// Package dialogue 负责消费 mojing_agent 通过 Kafka 发送的硬件对话实时事件，
// 在强校验设备当前仍处于有效绑定归属（active owner）且事件未过期（ownership/binding 未漂移）后，
// 将增量对话分片或变更通知转发至对应设备主人的 Centrifugo 实时频道（user:<uid>:messages）。
//
// 在三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包是硬件端对话同步至小程序端聊天界面的核心桥梁与权限安全闸门，防止设备解绑/转绑后
// 历史延迟消息泄露给错误的用户。
package dialogue

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/mq"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

const (
	// changedEvent 表示硬件端一次完整对话消息已变更或落库，前端收到后可按 syncPath 拉取同步。
	changedEvent = "hardware_dialogue.changed"
	// chunkEvent 表示硬件端流式语音识别/大模型回复分片，携带文本、序号与是否最终分片标记。
	chunkEvent = "hardware_dialogue.chunk"
	// syncPath 告知小程序端在收到变更通知时拉取消息详情的 REST 接口路径。
	syncPath = "/api/mojing/messages/sync"
)

// envelope 映射 mojing_agent 写入 Kafka 硬件对话 Topic 的 JSON 信封结构。
// 注意：部分字段（UserID、SessionID、MessageID、OwnerUserID、BindingID）可能出现在顶层或 payload 内，
// 消费时通过 first(...) 兼容取值以适应不同版本的上游事件。
type envelope struct {
	MsgID       string `json:"msg_id"`
	TraceID     string `json:"trace_id"`
	Timestamp   string `json:"timestamp"`
	EventType   string `json:"event_type"`
	UserID      string `json:"user_id"`
	SessionID   string `json:"session_id"`
	MessageID   string `json:"message_id"`
	OwnerUserID string `json:"owner_user_id"`
	BindingID   string `json:"binding_id"`
	Payload     struct {
		UserID      string `json:"user_id"`
		SessionID   string `json:"session_id"`
		DeviceID    string `json:"device_id"`
		MessageID   string `json:"message_id"`
		UpdatedAt   string `json:"updated_at"`
		Text        string `json:"text"`
		UserText    string `json:"user_text"`
		Final       bool   `json:"final"`
		Persisted   *bool  `json:"persisted"`
		IngressID   string `json:"ingress_id"`
		Seq         int64  `json:"seq"`
		OwnerUserID string `json:"owner_user_id"`
		BindingID   string `json:"binding_id"`
	} `json:"payload"`
}

// Owner 表示某台设备当前有效的绑定关系快照。
type Owner struct {
	// DeviceID 设备主键 ID。
	DeviceID string
	// UserID 当前绑定用户的 ID（消息最终推送目标）。
	UserID string
	// BindingID 当前活跃绑定记录 ID，用于防串户/防旧绑定延迟消息回放。
	BindingID string
}

// OwnerResolver 定义设备当前归属权查询接口，便于单元测试注入假实现。
type OwnerResolver interface {
	// CurrentOwner 查询指定设备与会话当前有效的绑定主人。
	// 当会话不是设备主会话（非 "main:<device_id>" 格式）或设备当前无活跃绑定时，返回 (nil, nil)。
	CurrentOwner(ctx context.Context, deviceID, sessionID string) (*Owner, error)
}

// PostgresOwners 基于 PostgreSQL 连接池实现设备当前归属权查询。
type PostgresOwners struct{ DB *pgxpool.Pool }

// CurrentOwner 校验会话是否为设备主会话（"main:<device_id>"），并查询数据库中最新一条有效绑定记录。
// 查询条件：关联未软删除的 devices 记录，且 user_device_bindings 状态为 'active' 且未软删除，
// 按 bound_at 倒序取最新 1 条，避免并发解绑/重绑瞬间读到过期绑定。
func (p PostgresOwners) CurrentOwner(ctx context.Context, deviceID, sessionID string) (*Owner, error) {
	deviceID, sessionID = strings.TrimSpace(deviceID), strings.TrimSpace(sessionID)
	// 若事件未显式提供 device_id，则尝试从 "main:<device_id>" 格式的 session_id 中提取。
	if deviceID == "" && strings.HasPrefix(sessionID, "main:") {
		deviceID = strings.TrimSpace(strings.TrimPrefix(sessionID, "main:"))
	}
	// 仅处理符合 "main:<device_id>" 规范的设备主会话；非主会话直接返回 nil（由上层安全忽略）。
	if deviceID == "" || sessionID != "main:"+deviceID {
		return nil, nil
	}
	if p.DB == nil {
		return nil, errors.New("dialogue owner resolver DB is nil")
	}
	var o Owner
	err := p.DB.QueryRow(ctx, `
select b.device_id::text, b.user_id::text, b.id::text
from backend.user_device_bindings b
join backend.devices d on d.id = b.device_id and d.deleted = false
where b.device_id::text = $1
  and b.status = 'active'
  and b.deleted = false
order by b.bound_at desc
limit 1`, deviceID).Scan(&o.DeviceID, &o.UserID, &o.BindingID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &o, nil
}

// Worker 是硬件对话 Kafka 消费处理器，负责反序列化、归属权校验及 Centrifugo 实时推送。
type Worker struct {
	// Owners 设备归属权解析器（生产环境为 PostgresOwners）。
	Owners OwnerResolver
	// Publisher 实时消息发布器（为 nil 时跳过推送）。
	Publisher push.Publisher
	// Logger 结构化日志记录器。
	Logger *slog.Logger
}

// Handle 处理单条硬件对话 Kafka 消息，配合 mq.Consumer.Run 运行。
//
// 返回值语义（与 mq.Process 协同）：
//   - 返回非 nil error：仅限消息 JSON 损坏、必填字段缺失、不支持的 event_type、数据库查询失败或推送失败，
//     交由 mq.Consumer 转入 DLQ 或重建 Reader 重试；
//   - 返回 nil：包括成功推送，以及“设备无活跃绑定”或“归属用户/绑定 ID 已过期（stale ownership）”，
//     后两者属于正常业务淘汰，记录 Warn 日志后返回 nil 以正常提交 offset，避免毒丸阻塞消费。
func (w *Worker) Handle(ctx context.Context, message kafka.Message) error {
	var env envelope
	if err := json.Unmarshal(message.Value, &env); err != nil {
		return err
	}
	traceID := first(mq.Header(message, "X-Trace-Id"), mq.Header(message, "trace_id"), env.TraceID)
	if traceID != "" {
		ctx = platform.WithTraceID(ctx, traceID)
		if env.TraceID == "" {
			env.TraceID = traceID
		}
	}
	eventType := strings.TrimSpace(env.EventType)
	if eventType != changedEvent && eventType != chunkEvent {
		return fmt.Errorf("unsupported event_type: %s", env.EventType)
	}
	eventUserID := first(env.UserID, env.Payload.UserID)
	sessionID := first(env.SessionID, env.Payload.SessionID)
	if sessionID == "" || strings.TrimSpace(env.MsgID) == "" {
		return fmt.Errorf("msg_id and session_id are required")
	}
	// 查询设备当前在数据库中的真实归属权；DB 异常则返回 err 触发重试。
	owner, err := w.Owners.CurrentOwner(ctx, env.Payload.DeviceID, sessionID)
	if err != nil {
		return err
	}
	// 设备已解绑或会话不是设备主会话：安全丢弃并允许提交 offset。
	if owner == nil {
		w.warn(ctx, "hardware dialogue ignored: no active device owner",
			"event_type", eventType, "event_user", eventUserID, "device", env.Payload.DeviceID, "session", sessionID)
		return nil
	}
	// 防串户双重校验：
	//  1. 事件携带的归属用户必须等于当前活跃绑定用户；
	//  2. 若事件携带了 binding_id，还必须等于当前活跃绑定 ID（防止同用户解绑重绑后的旧消息串扰）。
	eventOwner := first(env.OwnerUserID, env.Payload.OwnerUserID, eventUserID)
	eventBinding := first(env.BindingID, env.Payload.BindingID)
	if eventOwner != owner.UserID || (eventBinding != "" && eventBinding != owner.BindingID) {
		w.warn(ctx, "hardware dialogue ignored: stale ownership",
			"event_type", eventType, "event_owner", eventOwner, "event_binding", eventBinding,
			"current_owner", owner.UserID, "current_binding", owner.BindingID)
		return nil
	}
	if w.Publisher == nil {
		return nil
	}
	at := first(env.Payload.UpdatedAt, env.Timestamp)
	if at == "" {
		at = time.Now().UTC().Format(time.RFC3339Nano)
	}
	msgID := first(env.MessageID, env.Payload.MessageID)
	// 构造下发给小程序的基础数据字典（与 HotGo 协议一致）。
	data := map[string]any{
		"session_id": sessionID,
		"device_id":  owner.DeviceID,
		"message_id": msgID,
		"sync_path":  syncPath,
	}
	realtimeType := "messages.changed"
	data["action"] = "hardware_dialogue_changed"
	if eventType == changedEvent && msgID != "" {
		data["assistant_message_id"] = msgID
	}
	// 若为流式分片事件，补充文本增量、用户文本、序号、终结标记及持久化标志。
	if eventType == chunkEvent {
		realtimeType = "messages.chunk"
		data["action"] = "hardware_dialogue_chunk"
		data["text"] = env.Payload.Text
		data["user_text"] = env.Payload.UserText
		data["final"] = env.Payload.Final
		data["ingress_id"] = env.Payload.IngressID
		data["seq"] = env.Payload.Seq
		if env.Payload.Persisted != nil {
			data["persisted"] = *env.Payload.Persisted
		}
	}
	// 推送至设备主人私有频道 user:<owner.UserID>:messages。
	return w.Publisher.Publish(ctx, push.NewUserEvent(owner.UserID, "messages", push.Event{
		EventID:    env.MsgID,
		EventType:  realtimeType,
		SourceType: "chat_session",
		SourceID:   sessionID,
		TraceID:    env.TraceID,
		OccurredAt: at,
		Data:       data,
	}))
}

// first 返回参数列表中第一个去除首尾空白后非空的字符串；若全部为空则返回空串。
func first(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

func (w *Worker) warn(ctx context.Context, msg string, args ...any) {
	if w.Logger != nil {
		w.Logger.WarnContext(ctx, msg, args...)
	}
}
