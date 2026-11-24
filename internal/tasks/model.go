package tasks

import (
	"encoding/json"
	"strings"
	"time"

	"mojing-backend/internal/card"
	"mojing-backend/internal/dbutil"
)

// timeLayout 定义微信小程序解析的 "Y-m-d H:i:s" 时间格式（Go 基准时间写法）。
const timeLayout = "2006-01-02 15:04:05"

// taskModel 是面向小程序端任务列表与详情接口的 DTO，字段与原 HotGo 接口逐一对齐。
type taskModel struct {
	TaskID          string         `json:"task_id"`
	TaskType        string         `json:"task_type"`
	ExternalTaskID  string         `json:"external_task_id,omitempty"`
	Status          string         `json:"status"`
	Stage           string         `json:"stage,omitempty"`
	ProgressPercent int            `json:"progress_percent"`
	StageLabel      string         `json:"stage_label,omitempty"`
	StatusLabel     string         `json:"status_label"`
	Title           string         `json:"title,omitempty"`
	Message         string         `json:"message,omitempty"`
	ContentID       string         `json:"content_id,omitempty"`
	RenderViewID    string         `json:"render_view_id,omitempty"`
	FailureCode     string         `json:"failure_code,omitempty"`
	FailureMessage  string         `json:"failure_message,omitempty"`
	Retryable       bool           `json:"retryable"`
	TraceID         string         `json:"trace_id,omitempty"`
	StatusChangedAt string         `json:"status_changed_at"`
	UpdatedAt       string         `json:"updated_at"`
	CreatedAt       string         `json:"created_at"`
	Card            map[string]any `json:"card,omitempty"`
	CardDismissed   bool           `json:"card_dismissed,omitempty"`
}

// resultModel 是已完成任务结果详情接口的返回模型。
type resultModel struct {
	TaskID       string         `json:"task_id"`
	ContentID    string         `json:"content_id"`
	RenderViewID string         `json:"render_view_id,omitempty"`
	DetailURL    string         `json:"detail_url"`
	Title        string         `json:"title,omitempty"`
	Summary      string         `json:"summary,omitempty"`
	TraceID      string         `json:"trace_id,omitempty"`
	Card         map[string]any `json:"card,omitempty"`
}

// listModel 是分页任务列表响应模型。
type listModel struct {
	Tasks  []taskModel `json:"tasks"`
	Limit  int         `json:"limit"`
	Offset int         `json:"offset"`
	Total  int         `json:"total"`
}

// actionModel 是 retry / cancel / dismiss 操作接口的响应模型。
type actionModel struct {
	TaskID string `json:"task_id"`
	Status string `json:"status"`
}

// model 将数据库行记录 record 转换为对外响应的 taskModel：
//   - 若存在 FailureMessage，则优先覆盖展示字段 Message（让用户直接看到失败原因而非旧摘要）；
//   - 若卡片已被标记为 dismissed，则设 CardDismissed=true 且不透传 Card 对象。
func (s *Service) model(r record) taskModel {
	dismissed := card.Dismissed(r.CardJSON)
	m := taskModel{
		TaskID:          r.TaskID,
		TaskType:        r.TaskType,
		ExternalTaskID:  r.ExternalTaskID,
		Status:          r.Status,
		Stage:           r.Stage,
		ProgressPercent: r.ProgressPercent,
		StageLabel:      label(r.Stage),
		StatusLabel:     label(r.Status),
		Title:           r.Title,
		Message:         r.ResultSummary,
		ContentID:       r.ContentID,
		RenderViewID:    r.RenderViewID,
		FailureCode:     r.FailureCode,
		FailureMessage:  r.FailureMessage,
		Retryable:       r.Retryable,
		TraceID:         r.TraceID,
		StatusChangedAt: s.format(r.StatusChangedAt),
		CreatedAt:       s.format(&r.CreatedAt),
		UpdatedAt:       s.format(&r.UpdatedAt),
		CardDismissed:   dismissed,
	}
	if failure := strings.TrimSpace(r.FailureMessage); failure != "" {
		m.Message = failure
	}
	if !dismissed {
		m.Card = card.SyncWithTaskState(
			storedCard(r.CardJSON),
			r.Status,
			r.Stage,
			r.TaskID,
			r.ContentID,
			r.ResultSummary,
			r.FailureMessage,
			r.ProgressPercent,
			r.Retryable,
		)
	}
	return m
}

// format 将数据库时间转换到业务配置时区 s.loc 并按 "2006-01-02 15:04:05" 格式化；nil 返回空串。
func (s *Service) format(t *time.Time) string {
	if t == nil {
		return ""
	}
	return t.In(s.loc).Format(timeLayout)
}

// storedCard 安全解析并规范化持久化的 card_json。
// 采用容错降级策略：若历史存量卡片不再符合当前 card.Normalize 契约，返回 nil 丢弃该卡片，
// 避免单条脏数据导致整个任务列表接口报错不可用。
func storedCard(raw string) map[string]any {
	raw = strings.TrimSpace(raw)
	if raw == "" || raw == "null" {
		return nil
	}
	var value map[string]any
	if json.Unmarshal([]byte(raw), &value) != nil {
		return nil
	}
	normalized, err := card.Normalize(value)
	if err != nil {
		return nil
	}
	return normalized
}

// canDismiss 判断当前任务是否允许执行 dismiss（关闭卡片）操作：
//  1. 卡片已处于 dismissed 状态（幂等允许）或任务状态为 failed / cancelled；
//  2. 特殊兼容场景：任务本身虽为 completed，但存储的任务卡（card_kind == "task"）内部状态仍停留在 failed/cancelled 时，
//     也允许用户关闭该异常残留卡片。
func canDismiss(status, cardJSON string) bool {
	if card.Dismissed(cardJSON) || status == "failed" || status == "cancelled" {
		return true
	}
	if status != "completed" {
		return false
	}
	var c struct {
		CardKind string `json:"card_kind"`
		Task     *struct {
			Status string `json:"status"`
		} `json:"task"`
	}
	if json.Unmarshal([]byte(strings.TrimSpace(cardJSON)), &c) != nil || c.CardKind != "task" || c.Task == nil {
		return false
	}
	return c.Task.Status == "failed" || c.Task.Status == "cancelled"
}

// label 将下划线分隔的状态/阶段标识转为空格分隔的可读标签（如 "wait_external" -> "wait external"）。
func label(value string) string {
	return strings.ReplaceAll(strings.TrimSpace(value), "_", " ")
}

var firstText = dbutil.FirstText
