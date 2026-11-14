package card

import (
	"encoding/json"
	"fmt"
)

// FromBusinessEvent 是“业务事实 -> 展示卡片”的表现层边界（Presentation Boundary）。
// 在三端架构中，mojing_agent 只提供领域事实（Business Event，如任务状态、结果 ID、决策选项），
// 由 mojing-backend 统一决定卡片类型（card_kind）、标准交互按钮（primary/secondary_action）和展示形态，
// 防止 Agent 端耦合前端 UI 细节。
//
// 参数：raw 为任意可 JSON 序列化的业务事件对象（通常来自内部同步或消息回调）。
// 返回值：
//   - card: 通过 Normalize 校验并附带 revision=1 的标准卡片 map；
//   - eventID: 解析出的事件唯一标识（供上层做幂等/追踪）；
//   - error: 当大小越限、版本不为 "1"、必填标识缺失或事件类型/状态不支持时返回错误。
func FromBusinessEvent(raw any) (map[string]any, string, error) {
	// 先序列化并限制体积不超过 MaxBytes（64 KiB），防止畸形大载荷消耗后续解析内存。
	data, err := json.Marshal(raw)
	if err != nil || len(data) > MaxBytes {
		return nil, "", fmt.Errorf("invalid business event")
	}
	var event struct {
		Version string `json:"schema_version"`
		ID      string `json:"event_id"`
		Type    string `json:"event_type"`
		Source  string `json:"source_kind"`
		Entity  string `json:"entity_id"`
		TaskID  string `json:"task_id"`
		Payload struct {
			Title     string           `json:"title"`
			Summary   string           `json:"summary"`
			Status    string           `json:"status"`
			Stage     string           `json:"stage"`
			Progress  int              `json:"progress_percent"`
			Retryable bool             `json:"retryable"`
			Options   []map[string]any `json:"options"`
			Result    struct {
				ID      string `json:"result_id"`
				Content string `json:"content_id"`
			} `json:"result"`
		} `json:"payload"`
	}
	// 严格校验契约版本必须为 "1"，且 event_id 与 entity_id 均不能为空。
	if json.Unmarshal(data, &event) != nil || event.Version != "1" || event.ID == "" || event.Entity == "" {
		return nil, "", fmt.Errorf("invalid business event identity")
	}
	p := event.Payload
	var card map[string]any
	switch event.Type {
	case "task.created", "task.status_changed":
		if event.TaskID == "" {
			return nil, "", fmt.Errorf("task_id required")
		}
		// 将上游多态生命周期状态收敛映射为前端任务卡认识的 4 种标准状态：active / completed / failed / cancelled。
		status := p.Status
		switch status {
		case "queued", "requested", "accepted", "running", "wait_external", "progress", "active":
			status = "active"
		case "completed", "succeeded":
			status = "completed"
		case "failed", "cancelled":
		default:
			return nil, "", fmt.Errorf("unsupported task status")
		}
		// 已完成且携带有效结果引用（result_id 或 content_id）时，直接投影为 ResultCard（折叠态结果卡）；
		// 否则生成 TaskCard，并在已完成但无结果引用时清空操作按钮以避免无效跳转。
		if status == "completed" && (p.Result.ID != "" || p.Result.Content != "") {
			card, err = ResultCard("task:"+event.TaskID, event.Source, p.Title, p.Summary, event.TaskID, p.Result.ID, p.Result.Content, "")
		} else {
			card, err = TaskCard("task:"+event.TaskID, event.Source, p.Title, p.Summary, event.TaskID, status, p.Progress, p.Retryable)
			if err == nil {
				card["task"].(map[string]any)["stage"] = p.Stage
				if status == "completed" {
					card["primary_action"] = nil
					card["secondary_action"] = nil
				}
			}
		}
	case "info.created", "decision.requested":
		kind := "info"
		if event.Type == "decision.requested" {
			kind = "decision"
		}
		card = map[string]any{
			"schema_version": "1", "card_id": event.Entity, "card_kind": kind,
			"source_kind": event.Source, "title": p.Title, "body": p.Summary, "options": p.Options,
		}
		// 信息提醒类卡片默认附带“知道了”确认按钮；决策类卡片的交互则由 options 数组承载。
		if kind == "info" {
			card["primary_action"] = map[string]any{"action_type": "acknowledge", "label": "知道了"}
		}
		card, err = Normalize(card)
	default:
		return nil, "", fmt.Errorf("unsupported business event type")
	}
	// 所有新生成的卡片统一初始化修订版本号 revision=1，供前端乐观并发/版本对比渲染。
	if card != nil {
		card["revision"] = 1
	}
	return card, event.ID, err
}
