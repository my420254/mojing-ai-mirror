package behavior

import (
	"encoding/json"
	"math"
	"regexp"
	"strings"
	"time"
)

// 行为埋点批处理与字段长度/体积防线常量定义。
const (
	maxBatchSize                 = 100      // 单次请求最多允许 100 条事件
	maxIdentifierBytes           = 128      // ID / PageID / TriggerID / TraceID 最大字节长度
	maxValueTextBytes            = 256      // 字符串类型事件值最大字节长度
	maxAppVersionBytes           = 64       // app_version 最大字节长度
	maxEventPayloadBytes         = 4 * 1024 // 单条事件 JSON 原始负载最大 4 KiB
	maxRejectedIDExtractionBytes = 8 * 1024 // 仅当超限原始载荷不超过 8 KiB 时才尝试反序列化提取 event_id，防止巨型畸形 JSON 消耗内存
)

// 字段格式白名单正则（严格限制字符集，防止注入与脏数据进入数据仓库）。
var (
	clientIDPattern  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`)
	pageIDPattern    = regexp.MustCompile(`^(app|page\.[a-z0-9_]+(?:\.[a-z0-9_]+)*)$`)
	triggerIDPattern = regexp.MustCompile(`^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$`)
)

// Event 描述一条经过解码的客户端行为埋点事件（SchemaVersion 固定为 1）。
type Event struct {
	SchemaVersion int         `json:"schema_version"`  // 埋点协议版本号（当前仅支持 1）
	EventID       string      `json:"event_id"`        // 客户端生成的全局唯一事件 ID（用于 DB 幂等去重）
	MiniSessionID string      `json:"mini_session_id"` // 小程序/App 会话实例 ID
	PageViewID    string      `json:"page_view_id"`    // 单次页面浏览实例 ID（page_id != "app" 时必填）
	PageID        string      `json:"page_id"`         // 页面标识符（"app" 或 "page.<module>[.<subpage>]"）
	EventType     string      `json:"event_type"`      // 事件类型枚举：enter / leave / action
	TriggerID     string      `json:"trigger_id"`      // 触发点标识（如 "device_detail.light_brightness_change"）
	SourcePageID  string      `json:"source_page_id"`  // 可选来源页面标识符
	OccurredAt    int64       `json:"occurred_at"`     // 客户端事件发生时间（Unix 毫秒时间戳）
	DeviceID      string      `json:"device_id"`       // 可选关联魔镜硬件设备 ID（特定控制类动作必填）
	Value         interface{} `json:"value"`           // 可选事件附带标量值（仅允许 nil/bool/string/finite number）
	AppVersion    string      `json:"app_version"`     // 客户端版本号（非空且不含 NUL 字节）
}

// Rejected 表示单批上报中被校验拦截的单条非法事件及具体原因码。
type Rejected struct {
	EventID string `json:"event_id,omitempty"` // 尽量从原始消息中提取的 event_id，便于客户端定向排查
	Reason  string `json:"reason"`             // 机器可读的拒绝原因标识
}

// BatchResult 为 POST /v1/app-events/batch 的响应体汇总。
type BatchResult struct {
	AcceptedCount  int        `json:"accepted_count"`     // 实际新落库（去重后新增）的事件数
	DuplicateCount int        `json:"duplicate_count"`    // 校验通过但因 event_id 已存在而被忽略的重复事件数
	Rejected       []Rejected `json:"rejected,omitempty"` // 被单条拒收的非法事件明细（无拒收时省略）
}

// normalizeEvent 对事件中的各字符串标识字段执行首尾空白裁剪。
func normalizeEvent(event Event) Event {
	event.EventID = strings.TrimSpace(event.EventID)
	event.MiniSessionID = strings.TrimSpace(event.MiniSessionID)
	event.PageViewID = strings.TrimSpace(event.PageViewID)
	event.PageID = strings.TrimSpace(event.PageID)
	event.EventType = strings.TrimSpace(event.EventType)
	event.TriggerID = strings.TrimSpace(event.TriggerID)
	event.SourcePageID = strings.TrimSpace(event.SourcePageID)
	event.DeviceID = strings.TrimSpace(event.DeviceID)
	event.AppVersion = strings.TrimSpace(event.AppVersion)
	return event
}

// decodeEvent 将单条 json.RawMessage 反序列化为 Event 结构体。
func decodeEvent(raw json.RawMessage) (Event, error) {
	var event Event
	err := json.Unmarshal(raw, &event)
	return event, err
}

// eventIDFromRaw 在完整反序列化失败或载荷被拒绝时，尝试最小化解析原始 JSON 中的 event_id 字段，
// 并确保其为不含 NUL 字节、长度合规的合法文本，否则返回空串。
func eventIDFromRaw(raw json.RawMessage) string {
	var envelope struct {
		EventID interface{} `json:"event_id"`
	}
	if err := json.Unmarshal(raw, &envelope); err != nil {
		return ""
	}
	eventID, ok := envelope.EventID.(string)
	if !ok {
		return ""
	}
	eventID = strings.TrimSpace(eventID)
	if !validPostgresText(eventID, maxIdentifierBytes) {
		return ""
	}
	return eventID
}

// safeEventIDFromRaw 带大小上限保护的 event_id 提取：超过 8 KiB 的异常载荷直接放弃解析以保护 CPU。
func safeEventIDFromRaw(raw json.RawMessage) string {
	if len(raw) > maxRejectedIDExtractionBytes {
		return ""
	}
	return eventIDFromRaw(raw)
}

// validateEvent 执行完整的事件 Schema 校验与业务语义校验，返回空串表示通过，否则返回对应错误原因码：
// - 协议版本必须为 1；
// - event_id / mini_session_id / page_id / trigger_id 满足正则与字节上限；
// - event_type 仅允许 enter / leave / action；
// - page_id 为 "app" 时 page_view_id 可选，其余页面 page_view_id 必填；
// - occurred_at 必须位于 [2020-01-01, now+24h] 合理时间窗口内（防客户端时钟错乱或恶意伪造）；
// - device_id / app_version 不允许包含 PostgreSQL 禁止的 '\x00' 空字节；
// - value 仅允许标量且通过 validateKnownAction 对核心设备控制埋点做值域校验。
func validateEvent(event Event, now time.Time) string {
	if event.SchemaVersion != 1 {
		return "schema_version_invalid"
	}
	if !validClientID(event.EventID) {
		return "event_id_invalid"
	}
	if !validClientID(event.MiniSessionID) {
		return "mini_session_id_invalid"
	}
	if !validPageID(event.PageID) {
		return "page_id_invalid"
	}
	if event.EventType != "enter" && event.EventType != "leave" && event.EventType != "action" {
		return "event_type_invalid"
	}
	if !triggerIDPattern.MatchString(event.TriggerID) || len(event.TriggerID) > maxIdentifierBytes {
		return "trigger_id_invalid"
	}
	if event.PageID == "app" {
		if event.PageViewID != "" && !validClientID(event.PageViewID) {
			return "page_view_id_invalid"
		}
	} else if !validClientID(event.PageViewID) {
		return "page_view_id_required"
	}
	if event.SourcePageID != "" && !validPageID(event.SourcePageID) {
		return "source_page_id_invalid"
	}
	if event.OccurredAt < time.Date(2020, 1, 1, 0, 0, 0, 0, time.UTC).UnixMilli() || event.OccurredAt > now.Add(24*time.Hour).UnixMilli() {
		return "occurred_at_invalid"
	}
	if event.DeviceID != "" && !validPostgresText(event.DeviceID, maxIdentifierBytes) {
		return "device_id_invalid"
	}
	if !validPostgresText(event.AppVersion, maxAppVersionBytes) {
		return "app_version_invalid"
	}
	if !validBehaviorValue(event.Value) {
		return "value_invalid"
	}
	if reason := validateKnownAction(event); reason != "" {
		return reason
	}
	return ""
}

// validateKnownAction 针对已知的关键交互 trigger_id 实施强约束校验：
// - 灯光亮度与音量调节：必须带 device_id，且数值范围为 [0, 100]；
// - 灯光色温调节：必须带 device_id，且数值范围为 [2700, 6500]（开尔文）；
// - 通知开关变更：value 必须为布尔类型 bool。
func validateKnownAction(event Event) string {
	switch event.TriggerID {
	case "device_detail.light_brightness_change", "device_detail.volume_change":
		if event.DeviceID == "" {
			return "device_id_required"
		}
		value, ok := numberValue(event.Value)
		if !ok || value < 0 || value > 100 {
			return "value_out_of_range"
		}
	case "device_detail.light_temperature_change":
		if event.DeviceID == "" {
			return "device_id_required"
		}
		value, ok := numberValue(event.Value)
		if !ok || value < 2700 || value > 6500 {
			return "value_out_of_range"
		}
	case "profile.notification_change":
		if _, ok := event.Value.(bool); !ok {
			return "value_type_invalid"
		}
	}
	return ""
}

// validClientID 校验客户端生成的 ID（长度 <= 128 且符合字母数字及 . _ : - 规则）。
func validClientID(value string) bool {
	return len(value) <= maxIdentifierBytes && clientIDPattern.MatchString(value)
}

// validPageID 校验页面标识格式。
func validPageID(value string) bool {
	return len(value) <= maxIdentifierBytes && pageIDPattern.MatchString(value)
}

// validPostgresText 确保非空字符串不超过长度上限且不含 PostgreSQL TEXT/VARCHAR 不支持的 '\x00' 字符。
func validPostgresText(value string, maxBytes int) bool {
	return value != "" && len(value) <= maxBytes && !strings.ContainsRune(value, '\x00')
}

// validOptionalPostgresText 允许空串，非空时复用 validPostgresText 规则。
func validOptionalPostgresText(value string, maxBytes int) bool {
	return value == "" || validPostgresText(value, maxBytes)
}

// validBehaviorValue 限定事件 value 仅可为简单标量（nil/bool/短文本/有限浮点数或整数），拒绝嵌套对象/数组及 NaN/Inf。
func validBehaviorValue(value interface{}) bool {
	switch typed := value.(type) {
	case nil, bool:
		return true
	case string:
		return len(typed) <= maxValueTextBytes && !strings.ContainsRune(typed, '\x00')
	case json.Number:
		parsed, err := typed.Float64()
		return err == nil && !math.IsNaN(parsed) && !math.IsInf(parsed, 0)
	case float64:
		return !math.IsNaN(typed) && !math.IsInf(typed, 0)
	case float32:
		return !math.IsNaN(float64(typed)) && !math.IsInf(float64(typed), 0)
	case int, int8, int16, int32, int64, uint, uint8, uint16, uint32, uint64:
		return true
	default:
		return false
	}
}

// numberValue 将任意合法 Go 数值类型或 json.Number 统一转换为 float64 以便做区间校验。
func numberValue(value interface{}) (float64, bool) {
	switch typed := value.(type) {
	case json.Number:
		parsed, err := typed.Float64()
		return parsed, err == nil
	case float64:
		return typed, true
	case float32:
		return float64(typed), true
	case int:
		return float64(typed), true
	case int8:
		return float64(typed), true
	case int16:
		return float64(typed), true
	case int32:
		return float64(typed), true
	case int64:
		return float64(typed), true
	case uint:
		return float64(typed), true
	case uint8:
		return float64(typed), true
	case uint16:
		return float64(typed), true
	case uint32:
		return float64(typed), true
	case uint64:
		return float64(typed), true
	default:
		return 0, false
	}
}

// marshalValue 将标量事件值编码为 PostgreSQL jsonb 参数；nil 保持 SQL NULL。
func marshalValue(value interface{}) (any, error) {
	if value == nil {
		return nil, nil
	}
	encoded, err := json.Marshal(value)
	if err != nil {
		return nil, err
	}
	return string(encoded), nil
}
