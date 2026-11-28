// Package agent calls mojing_agent's internal HTTP API over resty.
// 在三端架构（小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本文件（retry.go）实现 mojing-backend 对 mojing_agent 内部受保护接口的客户端（Client）：
// 1. 任务重试（RetrySilent）与任务取消（Cancel）转发；
// 2. 用户旅程阶段推进事件上报（RecordJourneyEvent）。
// 该客户端使用内部投影 Bearer Token 鉴权，并自动向 Prometheus 上报调用指标。
package agent

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/platform"
)

var (
	// ErrRetryNotReady means the Agent has not marked the task failed or
	// cancelled yet (409 TASK_NOT_RETRYABLE).
	// 中文说明：Agent 侧任务尚未进入可重试的终态（failed/cancelled），调用方应提示稍后重试或按冲突处理。
	ErrRetryNotReady = errors.New("agent task is not retryable yet")
	// ErrAlreadyCompleted means the Agent finished the task (409 TASK_ALREADY_COMPLETED).
	// 中文说明：Agent 侧任务已经完成，不可再取消或重试。
	ErrAlreadyCompleted = errors.New("agent task already completed")
	// ErrNotConfigured means the base URL or the projection token is missing.
	// 中文说明：未配置 Agent 服务地址或内部投影鉴权 Token。
	ErrNotConfigured = errors.New("agent task actions are not configured")
	// ErrUnreachable wraps transport failures: the Agent may or may not
	// have acted.
	// 中文说明：网络/传输层错误（超时、连接失败等），属于不确定状态（Agent 可能已收到并执行，也可能未收到），需依赖幂等键重试。
	ErrUnreachable = errors.New("agent unreachable")
	// ErrInvalidResponse means a 200 without a task_id.
	// 中文说明：对端返回 HTTP 200，但缺少期望的核心业务字段（如 task_id 或 stage_after）。
	ErrInvalidResponse = errors.New("agent returned an invalid task action response")
)

// RejectedError is any non-200 answer. Detail is the Agent's {"detail": ...}.
// 表示 mojing_agent 返回了非 2xx HTTP 状态码的结构化业务/协议拒绝错误。
type RejectedError struct {
	// Status 为 HTTP 状态码（如 400、401、404、409、500）。
	Status int
	// Detail 为 Agent 响应 JSON 体中的 "detail" 错误码或描述字符串。
	Detail string
}

// Error 实现 error 接口，输出包含状态码与 detail 的可读错误信息。
func (e *RejectedError) Error() string {
	return fmt.Sprintf("agent task action status %d %s", e.Status, e.Detail)
}

// Outcome is the Agent's answer to a task action. For retry, TaskID is the
// follow-up task.
// 表示任务控制动作（retry / cancel）的响应结果。
type Outcome struct {
	// TaskID 在 retry 场景下通常是 Agent 生成或关联的后续任务 ID。
	TaskID string `json:"task_id"`
	// Status 为任务在 Agent 侧的最新状态。
	Status string `json:"status"`
}

// Client 封装面向 mojing_agent `/internal/*` 受保护接口的 resty HTTP 客户端。
type Client struct {
	// rest 为预配置 BaseURL、Timeout、Bearer Token 与响应体大小上限的 resty 实例；未配置时为 nil。
	rest *resty.Client
}

// NewClient 构造内部任务动作客户端。
// 参数：
//   - baseURL: mojing_agent 服务根地址（自动去除首尾空白及末尾 "/"）。
//   - token: 内部服务间 Bearer 鉴权密钥（projection token）。
//
// 若任一参数为空，返回未配置状态的 &Client{}（调用时将安全返回 ErrNotConfigured，支持本地无 Agent 启动）。
func NewClient(baseURL, token string) *Client {
	baseURL, token = strings.TrimRight(strings.TrimSpace(baseURL), "/"), strings.TrimSpace(token)
	if baseURL == "" || token == "" {
		return &Client{}
	}
	return &Client{rest: resty.New().
		SetBaseURL(baseURL).
		// 单次内部控制请求设置 30 秒超时，避免上游阻塞过久。
		SetTimeout(30*time.Second).
		// 统一注入 Authorization: Bearer <token> 与 X-Mojing-Internal-Token。
		SetAuthToken(token).
		SetHeader("X-Mojing-Internal-Token", token).
		SetHeader("Content-Type", "application/json").
		// 限制响应体读取上限为 8KB，防止异常大响应耗尽内存。
		SetResponseBodyLimit(8192)}
}

func traceHeaders(ctx context.Context) map[string]string {
	tid := strings.TrimSpace(platform.TraceID(ctx))
	if tid == "" {
		return nil
	}
	out := map[string]string{"X-Trace-Id": tid}
	if tp := FormatTraceparent(tid); tp != "" {
		out["traceparent"] = tp
	}
	return out
}

// RetrySilent asks the Agent to retry a failed or cancelled task without
// pushing a new card. The next requested event creates the follow-up task.
// 静默重试任务：触发 mojing_agent 重新调度失败/已取消的任务，并将 409 冲突码映射为语义化哨兵错误。
func (c *Client) RetrySilent(ctx context.Context, userID, taskID, idempotencyKey string) error {
	_, err := c.Act(ctx, "retry", userID, taskID, idempotencyKey)
	return conflict(err)
}

// Cancel stops a task in the Agent. Cancelling a failed or cancelled task is
// a no-op there, so it is safe to repeat.
// 取消任务：通知 mojing_agent 停止指定任务；若任务已处于终态，409 冲突将被映射为语义化错误。
func (c *Client) Cancel(ctx context.Context, userID, taskID, idempotencyKey string) error {
	_, err := c.Act(ctx, "cancel", userID, taskID, idempotencyKey)
	return conflict(err)
}

// conflict 将 HTTP 409 Conflict 且携带特定 detail 码的 RejectedError 转换为领域哨兵错误，
// 方便上层（如 task 模块）通过 errors.Is 精确判断业务状态机冲突。
func conflict(err error) error {
	var rejected *RejectedError
	if !errors.As(err, &rejected) || rejected.Status != http.StatusConflict {
		return err
	}
	switch rejected.Detail {
	case "TASK_NOT_RETRYABLE":
		return ErrRetryNotReady
	case "TASK_ALREADY_COMPLETED":
		return ErrAlreadyCompleted
	}
	return err
}

// Act posts /internal/tasks/{taskID}/{action} (retry or cancel).
// 对外暴露的统一任务控制入口，负责记录起始时间并在返回前上报 Prometheus 监控指标。
func (c *Client) Act(ctx context.Context, action, userID, taskID, idempotencyKey string) (Outcome, error) {
	start := time.Now()
	out, err := c.act(ctx, action, userID, taskID, idempotencyKey)
	observe(action, err, time.Since(start))
	return out, err
}

// act 执行实际的参数校验与 HTTP POST `/internal/tasks/{task_id}/{action}` 调用。
func (c *Client) act(ctx context.Context, action, userID, taskID, idempotencyKey string) (Outcome, error) {
	// 清洗参数空白并校验必填项，同时限制 idempotencyKey 长度 <= 200 字符防止畸形输入。
	userID, taskID, idempotencyKey = strings.TrimSpace(userID), strings.TrimSpace(taskID), strings.TrimSpace(idempotencyKey)
	if userID == "" || taskID == "" || idempotencyKey == "" || len(idempotencyKey) > 200 {
		return Outcome{}, fmt.Errorf("task %s arguments are invalid", action)
	}
	// 防御 nil receiver 或未配置 token/baseURL 的客户端实例。
	if c == nil || c.rest == nil {
		return Outcome{}, ErrNotConfigured
	}
	// 发送 POST 请求，PathParam 由 resty 安全替换，Body 携带 user_id 与 idempotency_key 保证对端幂等。
	resp, err := c.rest.R().
		SetContext(ctx).
		SetHeaders(traceHeaders(ctx)).
		SetPathParam("task_id", taskID).
		SetPathParam("action", action).
		SetBody(map[string]string{"user_id": userID, "idempotency_key": idempotencyKey}).
		Post("/internal/tasks/{task_id}/{action}")
	if err != nil {
		// 使用双 %w 包装 ErrUnreachable 与底层网络错误，同时支持 errors.Is 匹配和完整错误链排查。
		return Outcome{}, fmt.Errorf("%w: %w", ErrUnreachable, err)
	}
	// 使用 gjson 轻量解析响应 JSON，避免额外定义临时结构体。
	doc := gjson.ParseBytes(resp.Body())
	if resp.IsError() {
		return Outcome{}, &RejectedError{Status: resp.StatusCode(), Detail: doc.Get("detail").String()}
	}
	out := Outcome{TaskID: doc.Get("task_id").String(), Status: doc.Get("status").String()}
	// 强校验返回结果必须包含 task_id，否则视为协议异常响应。
	if out.TaskID == "" {
		return Outcome{}, ErrInvalidResponse
	}
	return out, nil
}

// JourneyOutcome describes the stage progression response from mojing_agent.
// 描述用户在 Agent 侧护肤/使用旅程（Journey）阶段跃迁的响应结果。
type JourneyOutcome struct {
	// Event 本次上报的事件名称。
	Event string `json:"event"`
	// StageBefore 推进前的旅程阶段。
	StageBefore string `json:"stage_before"`
	// StageAfter 推进后的旅程阶段。
	StageAfter string `json:"stage_after"`
	// Promoted 是否实际触发了阶段晋升（true 表示阶段发生变更）。
	Promoted bool `json:"promoted"`
}

// RecordJourneyEvent posts /internal/agent/journey/event with bounded timeout
// isolation so client cancellations do not abort progression persistence.
// 上报用户旅程事件，并自动记录 Prometheus 指标（action="journey_event"）。
func (c *Client) RecordJourneyEvent(ctx context.Context, userID, event string) (JourneyOutcome, error) {
	start := time.Now()
	out, err := c.recordJourneyEvent(ctx, userID, event)
	observe("journey_event", err, time.Since(start))
	return out, err
}

// recordJourneyEvent 执行旅程事件参数校验、Context 取消隔离及 HTTP 请求发送。
func (c *Client) recordJourneyEvent(ctx context.Context, userID, event string) (JourneyOutcome, error) {
	userID, event = strings.TrimSpace(userID), strings.TrimSpace(event)
	if userID == "" || event == "" || len(event) > 128 {
		return JourneyOutcome{}, errors.New("journey event arguments are invalid")
	}
	if c == nil || c.rest == nil {
		return JourneyOutcome{}, ErrNotConfigured
	}
	// 关键并发/生命周期设计：使用 context.WithoutCancel(ctx) 剥离上游 HTTP 请求的取消信号，
	// 仅保留 TraceID 等 Value 并重新套上 10s 有界超时，避免用户提前关闭小程序导致旅程进度落库半途中断。
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer cancel()
	resp, err := c.rest.R().
		SetContext(rctx).
		SetHeaders(traceHeaders(ctx)).
		SetBody(map[string]string{"user_id": userID, "event": event}).
		Post("/internal/agent/journey/event")
	if err != nil {
		return JourneyOutcome{}, fmt.Errorf("%w: %w", ErrUnreachable, err)
	}
	doc := gjson.ParseBytes(resp.Body())
	if resp.IsError() {
		return JourneyOutcome{}, &RejectedError{Status: resp.StatusCode(), Detail: doc.Get("detail").String()}
	}
	out := JourneyOutcome{
		Event:       event,
		StageBefore: doc.Get("stage_before").String(),
		StageAfter:  doc.Get("stage_after").String(),
		Promoted:    doc.Get("promoted").Bool(),
	}
	// 响应必须返回 stage_after 才视为有效协议响应。
	if out.StageAfter == "" {
		return JourneyOutcome{}, ErrInvalidResponse
	}
	return out, nil
}

// WipeUserPrivacy 调用 POST /internal/agent/privacy/wipe 同步清理 Agent 侧该用户的向量分块、记忆/百科、媒体引用与缓存（G-SEC-03）。
func (c *Client) WipeUserPrivacy(ctx context.Context, userID string) error {
	start := time.Now()
	err := c.wipeUserPrivacy(ctx, userID)
	observe("privacy_wipe", err, time.Since(start))
	return err
}

func (c *Client) wipeUserPrivacy(ctx context.Context, userID string) error {
	userID = strings.TrimSpace(userID)
	if userID == "" {
		return errors.New("privacy wipe user_id is required")
	}
	if c == nil || c.rest == nil {
		return ErrNotConfigured
	}
	resp, err := c.rest.R().
		SetContext(ctx).
		SetHeaders(traceHeaders(ctx)).
		SetBody(map[string]string{"user_id": userID, "tenant_key": userID}).
		Post("/internal/agent/privacy/wipe")
	if err != nil {
		return fmt.Errorf("%w: %w", ErrUnreachable, err)
	}
	doc := gjson.ParseBytes(resp.Body())
	if resp.IsError() {
		return &RejectedError{Status: resp.StatusCode(), Detail: doc.Get("detail").String()}
	}
	if !doc.Get("ok").Bool() {
		return ErrInvalidResponse
	}
	return nil
}
