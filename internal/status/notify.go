package status

import (
	"mojing-backend/internal/dbutil"
	"strings"

	"mojing-backend/internal/card"
)

// fallbackCard 按当前服务域与任务状态构造服务端标准化卡片（ResultCard 或 TaskCard）。
// 若服务域不在白名单或 taskID 为空则返回 nil；若 completed 但缺少 resultID，则置空操作按钮并提示暂不可查看。
func (s *Store) fallbackCard(record Record, contentID any) map[string]any {
	sourceKind := sourceKinds[strings.TrimSpace(s.ServiceDomain)]
	taskID := strings.TrimSpace(record.TaskID)
	if sourceKind == "" || taskID == "" {
		return nil
	}
	content := text(contentID)
	resultID := dbutil.FirstText(content, record.BusinessRefID, extraString(record.Extra, "result_id"))
	if record.Status == "completed" && resultID != "" {
		result, err := card.ResultCard("task:"+taskID, sourceKind, s.title(record),
			dbutil.FirstText(record.ResultSummary, "任务已完成，可查看结果。"), taskID, resultID, content, record.DetailURL)
		if err == nil {
			return result
		}
	}
	status := record.Status
	if status == "requested" || status == "accepted" || status == "progress" {
		status = "active"
	}
	retryable := record.Retryable
	if status == "failed" && !userRetryDisabled(record) {
		retryable = true
	}
	task, err := card.TaskCard("task:"+taskID, sourceKind, s.title(record),
		dbutil.FirstText(record.Message, "任务正在后台处理中。"), taskID, status, record.ProgressPercent, retryable)
	if err != nil {
		return nil
	}
	if record.Status == "completed" && resultID == "" {
		task["primary_action"] = nil
		task["secondary_action"] = nil
		task["body"] = "任务已完成，结果暂不可查看。"
	}
	return task
}

func userRetryDisabled(record Record) bool {
	allowed, ok := record.Extra["user_retry"].(bool)
	return ok && !allowed
}

func (s *Store) title(record Record) string {
	if title := extraString(record.Extra, "title"); title != "" {
		return title
	}
	return dbutil.FirstText(strings.TrimSpace(s.DisplayName), "Skin analysis") + " task"
}

func (s *Store) notificationFields(record Record) (kind, level, title string, body any) {
	name := dbutil.FirstText(strings.TrimSpace(s.DisplayName), "Skin analysis")
	switch record.Status {
	case "completed":
		return "task_completed", "success", name + " completed", resultSummary(record)
	case "failed":
		return "task_failed", "error", name + " failed", failureText(record)
	case "cancelled":
		return "task_cancelled", "warning", name + " cancelled", failureText(record)
	default:
		return "task_status", "info", name + " updated", resultSummary(record)
	}
}

func resultSummary(record Record) any {
	if v := strings.TrimSpace(record.ResultSummary); v != "" {
		return v
	}
	for _, key := range []string{"result_summary", "summary"} {
		if v := extraString(record.Extra, key); v != "" {
			return v
		}
	}
	return optional(record.Message)
}

func failureText(record Record) any {
	switch record.Status {
	case "failed":
		return optional(dbutil.FirstText(strings.TrimSpace(record.Message), strings.TrimSpace(record.FailureStage)))
	case "cancelled":
		return optional(dbutil.FirstText(strings.TrimSpace(record.CancelReason), strings.TrimSpace(record.Message)))
	}
	return nil
}

func progress(record Record) any {
	if record.Status == "completed" {
		return 100
	}
	return record.ProgressPercent
}
