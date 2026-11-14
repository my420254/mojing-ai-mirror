// Package status 消费外部异步服务（肌肤分析、SkinVault 护肤柜、DeepResearch 深度报告、SkinDiary 肌肤日记）
// 的 Kafka 状态事件流，将其事务性投影到 backend.backend_tasks 与 backend.notifications 表，
// 并通过 Centrifugo 实时推送至用户客户端；同时提供超时卡死扫描（ScanStuck）与静默重试（SilenceFailure）。
package status

import (
	"encoding/json"
	"fmt"
	"strings"

	"mojing-backend/internal/card"
)

// statuses 定义合法的任务状态全集，任何不在集合内的状态均会在反序列化阶段被拦截并送往 DLQ。
var statuses = map[string]struct{}{
	"requested": {}, "accepted": {}, "progress": {}, "completed": {}, "failed": {}, "cancelled": {},
}

// Payload 是各外部领域服务在 Kafka 状态事件中携带的业务载荷结构体。
type Payload struct {
	TaskID          string         `json:"task_id"`                    // 魔镜内部任务 ID。
	ExternalTaskID  string         `json:"external_task_id,omitempty"` // 上游外部服务生成的任务 ID。
	MessageID       string         `json:"message_id,omitempty"`       // 触发该任务的对话消息 ID。
	Status          string         `json:"status"`                     // 当前任务状态（requested/accepted/progress/completed/failed/cancelled）。
	Stage           string         `json:"stage,omitempty"`            // 阶段名称（progress 状态必填）。
	ProgressPercent int            `json:"progress_percent,omitempty"` // 进度百分比，约束范围 [0, 100]。
	Message         string         `json:"message,omitempty"`          // 人类可读的状态描述（progress 状态必填）。
	Sequence        int            `json:"sequence,omitempty"`         // 单调递增进度序号，用于防止乱序进度回退。
	UpdatedAt       string         `json:"updated_at,omitempty"`       // 最近更新时间（RFC3339Nano，progress 状态必填）。
	AcceptedAt      string         `json:"accepted_at,omitempty"`      // 任务受理时间。
	CompletedAt     string         `json:"completed_at,omitempty"`     // 任务完成时间。
	FailedAt        string         `json:"failed_at,omitempty"`        // 任务失败时间。
	CancelledAt     string         `json:"cancelled_at,omitempty"`     // 任务取消时间。
	ErrorCode       string         `json:"error_code,omitempty"`       // 失败错误码。
	Retryable       bool           `json:"retryable,omitempty"`        // 是否允许重试。
	FailureStage    string         `json:"failure_stage,omitempty"`    // 失败发生的阶段标识。
	CancelReason    string         `json:"cancel_reason,omitempty"`    // 取消原因。
	ContentID       string         `json:"content_id,omitempty"`       // 产出内容 ID（如报告 ID/产品 ID）。
	BusinessRefID   string         `json:"business_ref_id,omitempty"`  // 业务关联引用 ID。
	RenderViewID    string         `json:"render_view_id,omitempty"`   // 渲染视图 ID。
	DetailURL       string         `json:"detail_url,omitempty"`       // 结果详情跳转路径。
	ResultSummary   string         `json:"result_summary,omitempty"`   // 结果摘要文本。
	Card            map[string]any `json:"card,omitempty"`             // 前端展示卡片 JSON，需通过 card.Normalize 校验规范化。
	Extra           map[string]any `json:"extra,omitempty"`            // 扩展键值对（保证非 nil）。
}

// ParsePayload 解析并校验业务载荷 JSON：校验状态枚举、进度区间、卡片规范以及 progress 状态必填字段。
func ParsePayload(data []byte, serviceName string) (*Payload, error) {
	var payload Payload
	if err := json.Unmarshal(data, &payload); err != nil {
		return nil, err
	}
	if _, ok := statuses[payload.Status]; !ok {
		if serviceName == "" {
			serviceName = "service"
		}
		return nil, fmt.Errorf("unsupported %s status: %s", serviceName, payload.Status)
	}
	if payload.Extra == nil {
		payload.Extra = map[string]any{}
	}
	if payload.ProgressPercent < 0 || payload.ProgressPercent > 100 {
		return nil, fmt.Errorf("progress_percent must be between 0 and 100")
	}
	if payload.Card != nil {
		// 规范化卡片结构，防止异常格式导致小程序渲染崩溃。
		normalized, err := card.Normalize(payload.Card)
		if err != nil {
			return nil, fmt.Errorf("invalid card: %w", err)
		}
		payload.Card = normalized
	}
	if payload.Status == "progress" {
		// progress 事件必须具备 stage、message 与 updated_at 以便前端展示完整进度。
		switch {
		case payload.Stage == "":
			return nil, fmt.Errorf("stage is required for progress")
		case payload.Message == "":
			return nil, fmt.Errorf("message is required for progress")
		case payload.UpdatedAt == "":
			return nil, fmt.Errorf("updated_at is required for progress")
		}
	}
	return &payload, nil
}

// envelope 为 Kafka 状态消息的外层信封协议，包含幂等键、链路追踪 ID 与原始载荷。
type envelope struct {
	SchemaVersion  string          `json:"schema_version"`       // 协议版本号。
	MsgID          string          `json:"msg_id"`               // 消息唯一 ID（必填）。
	IdempotencyKey string          `json:"idempotency_key"`      // 消费幂等键（必填，与 consumer_name 联合唯一）。
	TraceID        string          `json:"trace_id"`             // 全链路追踪 ID（必填）。
	Timestamp      string          `json:"timestamp"`            // 事件产生时间戳。
	Producer       string          `json:"producer"`             // 生产者服务标识。
	EventType      string          `json:"event_type"`           // 事件类型，如 "deep_research.completed"。
	UserID         string          `json:"user_id"`              // 所属用户 UUID。
	TaskID         string          `json:"task_id,omitempty"`    // 任务 ID（可与 payload.task_id 互为兜底）。
	MessageID      string          `json:"message_id,omitempty"` // 会话消息 ID。
	SessionID      string          `json:"session_id,omitempty"` // 所属会话 ID。
	Payload        json.RawMessage `json:"payload"`              // 延迟解析的内层载荷 JSON。
}

// Record 表示经外层信封与内层载荷双重校验后的完整状态事件记录，供 Store 事务投影使用。
type Record struct {
	SchemaVersion    string
	MsgID            string
	BrokerMessageID  string // 记录 Kafka topic/partition/offset 定位串，便于问题回溯。
	IdempotencyKey   string
	TraceID          string
	Timestamp        string
	Producer         string
	EventType        string
	UserID           string
	SessionID        string
	MessageID        string
	TaskID           string
	ExternalTaskID   string
	Status           string
	Stage            string
	ProgressPercent  int
	Message          string
	Sequence         int
	UpdatedAt        string
	AcceptedAt       string
	CompletedAt      string
	FailedAt         string
	CancelledAt      string
	ErrorCode        string
	Retryable        bool
	FailureStage     string
	CancelReason     string
	ContentID        string
	BusinessRefID    string
	RenderViewID     string
	DetailURL        string
	ResultSummary    string
	Card             map[string]any
	Extra            map[string]any
	EnvelopeSnapshot []byte // 保留原始报文快照，用于 requested 重试重放或审计排障。
}

// ParseRecord 解析 Kafka 消息体并核验外层信封必填项及 eventPrefix 前缀一致性。
// eventPrefix 需以点号结尾（如 "deep_research."）。
func ParseRecord(body []byte, eventPrefix, brokerMessageID string) (Record, error) {
	var env envelope
	if err := json.Unmarshal(body, &env); err != nil {
		return Record{}, err
	}
	switch {
	case env.MsgID == "":
		return Record{}, fmt.Errorf("msg_id is required")
	case env.TraceID == "":
		return Record{}, fmt.Errorf("trace_id is required")
	case env.IdempotencyKey == "":
		return Record{}, fmt.Errorf("idempotency_key is required")
	}
	// 从 event_type（如 "skin_diary.completed"）中剥离前缀得到期望状态名。
	status, ok := strings.CutPrefix(env.EventType, eventPrefix)
	if !ok || status == "" {
		return Record{}, fmt.Errorf("unsupported event_type: %s", env.EventType)
	}
	// 当内层 payload 省略 status 字段时，自动从 event_type 补全。
	payloadBody, err := payloadWithStatus(env.Payload, status)
	if err != nil {
		return Record{}, err
	}
	p, err := ParsePayload(payloadBody, strings.TrimSuffix(eventPrefix, "."))
	if err != nil {
		return Record{}, err
	}
	if p.Status != status {
		return Record{}, fmt.Errorf("event_type %s does not match payload status %s", env.EventType, p.Status)
	}
	return Record{
		SchemaVersion:    env.SchemaVersion,
		MsgID:            env.MsgID,
		BrokerMessageID:  brokerMessageID,
		IdempotencyKey:   env.IdempotencyKey,
		TraceID:          env.TraceID,
		Timestamp:        env.Timestamp,
		Producer:         env.Producer,
		EventType:        env.EventType,
		UserID:           env.UserID,
		SessionID:        env.SessionID,
		MessageID:        firstNonEmpty(p.MessageID, env.MessageID),
		TaskID:           firstNonEmpty(p.TaskID, env.TaskID),
		ExternalTaskID:   p.ExternalTaskID,
		Status:           p.Status,
		Stage:            p.Stage,
		ProgressPercent:  p.ProgressPercent,
		Message:          p.Message,
		Sequence:         p.Sequence,
		UpdatedAt:        p.UpdatedAt,
		AcceptedAt:       p.AcceptedAt,
		CompletedAt:      p.CompletedAt,
		FailedAt:         p.FailedAt,
		CancelledAt:      p.CancelledAt,
		ErrorCode:        p.ErrorCode,
		Retryable:        p.Retryable,
		FailureStage:     p.FailureStage,
		CancelReason:     p.CancelReason,
		ContentID:        p.ContentID,
		BusinessRefID:    p.BusinessRefID,
		RenderViewID:     p.RenderViewID,
		DetailURL:        p.DetailURL,
		ResultSummary:    p.ResultSummary,
		Card:             p.Card,
		Extra:            p.Extra,
		EnvelopeSnapshot: append([]byte(nil), body...),
	}, nil
}

// payloadWithStatus 在 payload 缺失 status 字段时根据外层 eventType 后缀进行填充。
func payloadWithStatus(raw json.RawMessage, status string) ([]byte, error) {
	if len(raw) == 0 {
		raw = []byte(`{}`)
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		return raw, nil
	}
	if value, ok := payload["status"]; ok && strings.TrimSpace(fmt.Sprint(value)) != "" {
		return raw, nil
	}
	payload["status"] = status
	return json.Marshal(payload)
}

// isTerminal 判断状态是否为不可逆终态（completed / failed / cancelled）。
func isTerminal(status string) bool {
	return status == "completed" || status == "failed" || status == "cancelled"
}

// occurredAt 按状态语义优先级选取最准确的时间戳。
func occurredAt(r Record) string {
	return firstNonEmpty(r.UpdatedAt, r.CompletedAt, r.FailedAt, r.CancelledAt, r.AcceptedAt, r.Timestamp)
}

// firstNonEmpty 返回首个非空白字符串。
func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return v
		}
	}
	return ""
}
