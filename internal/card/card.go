// Package card 定义了在 mojing_agent 入口、PostgreSQL 持久化（chat_messages / backend_tasks）
// 与微信小程序展示之间共享的版本化“功能卡片（Function Card）”契约。
//
// 本包仅校验卡片的语义结构、枚举白名单与载荷体积上限（64 KiB），不耦合具体前端像素排版；
// 同时提供标准化构建辅助函数（TaskCard、ResultCard）、业务事件转换（FromBusinessEvent）、
// 决策卡单次确认状态机（ApplySelection）以及“已关闭失败卡片”标记识别（Dismissed）。
package card

import (
	"encoding/json"
	"fmt"
	"strings"
)

const (
	// SchemaVersion 当前支持的卡片契约版本号，所有合法卡片必须显式声明为 "1"。
	SchemaVersion = "1"
	// MaxBytes 单张卡片 JSON 序列化后的最大允许字节数（64 KiB），防止超大 JSONB 膨胀数据库。
	MaxBytes = 64 * 1024
)

// 允许的卡片大类枚举：信息卡、决策卡、任务进度卡、结果卡。
var cardKinds = map[string]struct{}{
	"info": {}, "decision": {}, "task": {}, "result": {},
}

// 允许的展示变体枚举：默认展开、摘要折叠、结果折叠。
var cardVariants = map[string]struct{}{
	"default": {}, "summary_collapsed": {}, "result_collapsed": {},
}

// 允许的业务来源域枚举。
var sourceKinds = map[string]struct{}{
	"system": {}, "deep_report": {}, "skin_diary": {}, "skincare_cabinet": {},
}

// 允许的卡片按钮交互动作类型枚举。
var actionTypes = map[string]struct{}{
	"acknowledge": {}, "select": {}, "view_progress": {}, "view_result": {},
	"retry": {}, "cancel": {}, "dismiss": {},
}

// Normalize 对任意输入卡片值执行“序列化 -> 体积校验 -> 反序列化为独立 map -> 语义校验 -> 二次体积复核”，
// 返回一个与调用方入参完全解耦（detached）的规范化卡片字典。
// 若输入为 nil 或 JSON "null"，返回 (nil, nil)。
func Normalize(value any) (map[string]any, error) {
	if value == nil {
		return nil, nil
	}
	raw, err := json.Marshal(value)
	if err != nil {
		return nil, fmt.Errorf("card is not JSON serializable: %w", err)
	}
	if len(raw) > MaxBytes {
		return nil, fmt.Errorf("card exceeds %d bytes", MaxBytes)
	}
	if string(raw) == "null" {
		return nil, nil
	}
	var result map[string]any
	// 通过 Marshal + Unmarshal 一方面确保只保留可 JSON 化字段并深拷贝脱离原对象引用，
	// 另一方面把各种数字类型统一转为 float64，便于后续 validate 断言。
	if err := json.Unmarshal(raw, &result); err != nil || result == nil {
		return nil, fmt.Errorf("card must be a JSON object")
	}
	if err := validate(result); err != nil {
		return nil, err
	}
	// validate 可能会自动补全默认字段（如 variant="default"），因此需要再次序列化确认最终体积未超 64 KiB。
	canonical, err := json.Marshal(result)
	if err != nil {
		return nil, fmt.Errorf("card is not JSON serializable: %w", err)
	}
	if len(canonical) > MaxBytes {
		return nil, fmt.Errorf("card exceeds %d bytes", MaxBytes)
	}
	return result, nil
}

// Dismissed 判断数据库原始 card_json 字符串是否为持久化的“用户已关闭该失败任务卡”标记（{"dismissed":true}）。
// 注意：该标记并非可展示卡片（调用 Normalize 会失败），因此需在反序列化展示卡片前优先识别。
func Dismissed(raw string) bool {
	raw = strings.TrimSpace(raw)
	if raw == "" || raw == "null" {
		return false
	}
	var value map[string]any
	if json.Unmarshal([]byte(raw), &value) != nil || value == nil {
		return false
	}
	dismissed, _ := value["dismissed"].(bool)
	return dismissed
}

// JSON 将卡片值规范化后编码为标准 JSON 字节切片；若输入为 nil 则返回 (nil, nil)。
func JSON(value any) ([]byte, error) {
	normalized, err := Normalize(value)
	if err != nil || normalized == nil {
		return nil, err
	}
	return json.Marshal(normalized)
}

// TaskCard 为未显式携带 card 字段的任务状态事件构造标准任务进度/失败卡片。
// 交互按钮映射规则：
//   - active（进行中）：主按钮“查看进度”（view_progress），次按钮“取消”（cancel）；
//   - failed / cancelled：主按钮“重试”（retry），次按钮“关掉”（dismiss）；
//   - 其他状态（如 completed）：主按钮默认 view_progress，无次按钮（上层可按需清空）。
func TaskCard(cardID, sourceKind, title, body, taskID, status string, progress int, retryable bool) (map[string]any, error) {
	if status == "" {
		status = "active"
	}
	// 将进度百分比钳位在 [0, 100] 闭区间，防止上游异常数值导致校验失败。
	progress = min(max(progress, 0), 100)
	actionType, actionLabel := "view_progress", "查看进度"
	if status == "failed" || status == "cancelled" {
		actionType, actionLabel = "retry", "重试"
	}
	var secondary any
	switch status {
	case "active":
		secondary = map[string]any{"action_type": "cancel", "label": "取消", "task_id": taskID}
	case "failed", "cancelled":
		secondary = map[string]any{"action_type": "dismiss", "label": "关掉", "task_id": taskID}
	}
	return Normalize(map[string]any{
		"schema_version":   SchemaVersion,
		"card_id":          cardID,
		"card_kind":        "task",
		"source_kind":      sourceKind,
		"variant":          "default",
		"title":            title,
		"body":             body,
		"primary_action":   map[string]any{"action_type": actionType, "label": actionLabel, "task_id": taskID},
		"secondary_action": secondary,
		"task": map[string]any{
			"task_id":          taskID,
			"status":           status,
			"progress_percent": progress,
			"retryable":        retryable,
		},
	})
}

// ResultCard 为已完成且具备结果引用的任务状态事件构造标准结果卡片（默认采用 result_collapsed 折叠变体）。
func ResultCard(cardID, sourceKind, title, body, taskID, resultID, contentID, detailURL string) (map[string]any, error) {
	return Normalize(map[string]any{
		"schema_version": SchemaVersion,
		"card_id":        cardID,
		"card_kind":      "result",
		"source_kind":    sourceKind,
		"variant":        "result_collapsed",
		"title":          title,
		"body":           body,
		"primary_action": map[string]any{"action_type": "view_result", "label": "查看", "task_id": taskID},
		"task":           map[string]any{"task_id": taskID, "status": "completed"},
		"result":         map[string]any{"result_id": resultID, "content_id": contentID, "detail_url": detailURL},
	})
}

// Selection 表示一次决策卡选项确认的结果。
type Selection struct {
	// Card 更新状态后的规范化卡片（包含 selected_option_id / decision_status="done" / label="已确认"）。
	Card map[string]any
	// SendText 选中选项后需代用户发送给 Agent 的文本（优先取 option.send_text，回退取 option.label）。
	SendText string
	// Replay 为 true 表示客户端重复提交了已选中的同一 optionID，调用方不得再次触发 Agent 对话，直接幂等返回即可。
	Replay bool
}

// ApplySelection 在决策卡（card_kind == "decision"）上执行“单次不可变”选项确认：
//   - 若卡片尚未做过选择：校验 optionID 存在于 options 中，写入 selected_option_id、decision_status="done"、label="已确认"；
//   - 若卡片已选择过相同 optionID：返回 Replay=true（幂等重放，不重复触发 Agent）；
//   - 若卡片已选择过其他 optionID：返回 CARD_DECISION_ALREADY_CONFIRMED 冲突错误。
func ApplySelection(card map[string]any, optionID string) (*Selection, error) {
	normalized, err := Normalize(card)
	if err != nil || normalized == nil {
		return nil, fmt.Errorf("CARD_NOT_FOUND")
	}
	if text(normalized["card_kind"]) != "decision" {
		return nil, fmt.Errorf("CARD_NOT_DECISION")
	}
	optionID = strings.TrimSpace(optionID)
	if optionID == "" {
		return nil, fmt.Errorf("CARD_OPTION_INVALID")
	}
	if selected := text(normalized["selected_option_id"]); selected != "" {
		if selected != optionID {
			return nil, fmt.Errorf("CARD_DECISION_ALREADY_CONFIRMED")
		}
		return &Selection{Card: normalized, SendText: optionSendText(normalized, optionID), Replay: true}, nil
	}
	if findOption(normalized, optionID) == nil {
		return nil, fmt.Errorf("CARD_OPTION_INVALID")
	}
	normalized["selected_option_id"] = optionID
	normalized["decision_status"] = "done"
	normalized["label"] = "已确认"
	return &Selection{Card: normalized, SendText: optionSendText(normalized, optionID)}, nil
}

// findOption 在卡片 options 数组中查找 option_id 匹配的选项对象。
func findOption(card map[string]any, optionID string) map[string]any {
	options, _ := array(card["options"])
	for _, raw := range options {
		if option, ok := raw.(map[string]any); ok && text(option["option_id"]) == optionID {
			return option
		}
	}
	return nil
}

// optionSendText 提取选中选项对应的上行对话文本（优先 send_text，缺失时回退 label）。
func optionSendText(card map[string]any, optionID string) string {
	option := findOption(card, optionID)
	if option == nil {
		return ""
	}
	if send := text(option["send_text"]); send != "" {
		return send
	}
	return text(option["label"])
}

// validate 对反序列化后的卡片字典执行完整的字段级与语义级校验，并自动填充默认 variant。
func validate(card map[string]any) error {
	if text(card["schema_version"]) != SchemaVersion {
		return fmt.Errorf("card.schema_version must be %q", SchemaVersion)
	}
	// 校验顶层四大必填标识/标题字段。
	for _, field := range []string{"card_id", "card_kind", "source_kind", "title"} {
		if text(card[field]) == "" {
			return fmt.Errorf("card.%s is required", field)
		}
	}
	kind := text(card["card_kind"])
	if _, ok := cardKinds[kind]; !ok {
		return fmt.Errorf("unsupported card.card_kind: %s", kind)
	}
	if _, ok := sourceKinds[text(card["source_kind"])]; !ok {
		return fmt.Errorf("unsupported card.source_kind: %s", text(card["source_kind"]))
	}
	// variant 允许缺省，缺省时回写规范默认值 "default"。
	variant := text(card["variant"])
	if variant == "" {
		variant = "default"
		card["variant"] = variant
	}
	if _, ok := cardVariants[variant]; !ok {
		return fmt.Errorf("unsupported card.variant: %s", variant)
	}

	// 校验可选的 options 数组及其每个选项结构。
	options, err := array(card["options"])
	if err != nil {
		return fmt.Errorf("card.options must be an array")
	}
	for i, rawOption := range options {
		option, ok := rawOption.(map[string]any)
		if !ok {
			return fmt.Errorf("card.options[%d] must be a JSON object", i)
		}
		if text(option["option_id"]) == "" || text(option["label"]) == "" {
			return fmt.Errorf("card.options[%d] requires option_id and label", i)
		}
		if action := text(option["action_type"]); action != "" {
			if _, ok := actionTypes[action]; !ok {
				return fmt.Errorf("unsupported card.options[%d].action_type: %s", i, action)
			}
		}
	}
	// 语义约束：决策卡至少包含 2 个可选项，否则不构成“决策”。
	if kind == "decision" && len(options) < 2 {
		return fmt.Errorf("decision card requires at least two options")
	}
	if status := text(card["decision_status"]); status != "" && status != "pending" && status != "done" {
		return fmt.Errorf("unsupported card.decision_status: %s", status)
	}
	// 校验主/次按钮对象（若存在且非 nil）。
	for _, field := range []string{"primary_action", "secondary_action"} {
		if raw, exists := card[field]; exists && raw != nil {
			if err := validateAction(raw, field); err != nil {
				return err
			}
		}
	}
	// 若携带了 task 或 result 子对象，无论 card_kind 为何均校验其结构合法性。
	if raw, exists := card["task"]; exists && raw != nil {
		if err := validateTask(raw); err != nil {
			return err
		}
	}
	if raw, exists := card["result"]; exists && raw != nil {
		if err := validateResult(raw); err != nil {
			return err
		}
	}
	// 强制要求：task 卡片必须包含 task 子对象；result 卡片必须包含 result 子对象。
	if _, ok := card["task"]; kind == "task" && !ok {
		return fmt.Errorf("task card requires card.task")
	}
	if _, ok := card["result"]; kind == "result" && !ok {
		return fmt.Errorf("result card requires card.result")
	}
	return nil
}

// validateAction 校验 primary_action / secondary_action 对象的必填字段与枚举白名单。
func validateAction(value any, field string) error {
	action, ok := value.(map[string]any)
	if !ok {
		return fmt.Errorf("card.%s must be a JSON object", field)
	}
	actionType := text(action["action_type"])
	if actionType == "" || text(action["label"]) == "" {
		return fmt.Errorf("card.%s requires action_type and label", field)
	}
	if _, ok := actionTypes[actionType]; !ok {
		return fmt.Errorf("unsupported card.%s.action_type: %s", field, actionType)
	}
	return nil
}

// validateTask 校验 card.task 子对象的 task_id、status 与 progress_percent([0, 100])。
func validateTask(value any) error {
	task, ok := value.(map[string]any)
	if !ok {
		return fmt.Errorf("card.task must be a JSON object")
	}
	if text(task["task_id"]) == "" {
		return fmt.Errorf("card.task.task_id is required")
	}
	status := text(task["status"])
	if status == "" {
		status = "active"
	}
	switch status {
	case "active", "failed", "cancelled", "completed":
	default:
		return fmt.Errorf("unsupported card.task.status: %s", status)
	}
	// 因 Normalize 先经过了 json.Unmarshal，JSON 数字统一变为 float64。
	if progress, ok := task["progress_percent"].(float64); ok && (progress < 0 || progress > 100) {
		return fmt.Errorf("card.task.progress_percent must be between 0 and 100")
	}
	return nil
}

// validateResult 校验 card.result 子对象至少包含 result_id 或 content_id 之一。
func validateResult(value any) error {
	result, ok := value.(map[string]any)
	if !ok {
		return fmt.Errorf("card.result must be a JSON object")
	}
	if text(result["result_id"]) == "" && text(result["content_id"]) == "" {
		return fmt.Errorf("card.result requires result_id or content_id")
	}
	return nil
}

// array 将任意 JSON 值安全转换为 []any；nil 视为合法空切片，非切片类型报错。
func array(value any) ([]any, error) {
	if value == nil {
		return nil, nil
	}
	items, ok := value.([]any)
	if !ok {
		return nil, fmt.Errorf("not an array")
	}
	return items, nil
}

// SyncWithTaskState 用权威任务状态行（status / stage / progress_percent / content_id）同步滞后的任务卡片。
// 仅当 existing 为合法的 card_kind == "task" 卡片时才做投影升级，保证幂等与契约合规。
func SyncWithTaskState(existing map[string]any, status, stage, taskID, contentID, summary, failureMsg string, progress int, retryable bool) map[string]any {
	if existing == nil || text(existing["card_kind"]) != "task" {
		return existing
	}
	tid := strings.TrimSpace(taskID)
	if tid == "" {
		if taskMap, ok := existing["task"].(map[string]any); ok && taskMap != nil {
			tid = text(taskMap["task_id"])
		}
	}
	if tid == "" {
		return existing
	}
	cardID := text(existing["card_id"])
	sourceKind := text(existing["source_kind"])
	title := text(existing["title"])
	if cardID == "" {
		cardID = "task:" + tid
	}
	st := strings.ToLower(strings.TrimSpace(status))
	switch st {
	case "completed":
		cid := strings.TrimSpace(contentID)
		if cid == "" {
			return existing
		}
		body := strings.TrimSpace(summary)
		switch sourceKind {
		case "deep_report":
			body = "深度报告已生成，可查看完整内容。"
		case "skin_diary":
			body = "肌肤日记已生成，可查看完整内容。"
		default:
			if body == "" || strings.HasPrefix(body, "#") {
				body = "结果已生成，可查看完整内容。"
			}
		}
		if resCard, err := ResultCard(cardID, sourceKind, title, body, tid, cid, cid, ""); err == nil && resCard != nil {
			if t, ok := resCard["task"].(map[string]any); ok && t != nil {
				t["progress_percent"] = 100
			}
			if rev, ok := existing["revision"]; ok {
				resCard["revision"] = rev
			}
			if norm, err := Normalize(resCard); err == nil && norm != nil {
				return norm
			}
			return resCard
		}
	case "failed", "cancelled":
		body := strings.TrimSpace(failureMsg)
		if body == "" {
			body = text(existing["body"])
		}
		if body == "" {
			body = "任务未能完成，请点击重试。"
		}
		if taskCard, err := TaskCard(cardID, sourceKind, title, body, tid, st, 0, retryable); err == nil && taskCard != nil {
			if rev, ok := existing["revision"]; ok {
				taskCard["revision"] = rev
			}
			if norm, err := Normalize(taskCard); err == nil && norm != nil {
				return norm
			}
			return taskCard
		}
	case "queued", "running", "progress", "active":
		cloned, err := Normalize(existing)
		if err != nil || cloned == nil {
			return existing
		}
		taskMap, _ := cloned["task"].(map[string]any)
		if taskMap == nil {
			return existing
		}
		taskMap["status"] = "active"
		taskMap["progress_percent"] = min(max(progress, 0), 100)
		if s := strings.TrimSpace(stage); s != "" {
			taskMap["stage"] = s
		}
		if norm, err := Normalize(cloned); err == nil && norm != nil {
			return norm
		}
	}
	return existing
}

// text 将任意值转为去除首尾空白的字符串，nil 返回空串（避免 fmt.Sprint(nil) 输出 "<nil>"）。
func text(value any) string {
	if value == nil {
		return ""
	}
	return strings.TrimSpace(fmt.Sprint(value))
}
