package contract

import "strings"

// Tasks 定义后台异步任务中心域（GET /api/mojing/tasks、/tasks/{id}、/tasks/{id}/result 及
// POST /tasks/{id}/{retry|cancel|dismiss}）的黄金契约模块。
// 本模块是典型的“有状态顺序回放”示例：
//  1. 列表查询：未带/未知/过期 Token 鉴权、分页参数钳位（limit=500, offset=-4）、task_type=deep_report 兼容旧类型 deep_research、
//     status 过滤与跨用户隔离；
//  2. 任务详情：进行中卡片、已隐藏卡片（dismissed）、软删除隐藏、越权 404；
//  3. 任务结果：首次读取标记已读（marks read once）、二次读取幂等、无内容/进行中/失败/无消息取消状态语义；
//  4. 任务动作状态机与幂等键：未知动作、缺失或超长（>200）idempotency_key、仅放 query 传 key 拒绝、
//     非法状态流转拦截（重试进行中/不可重试失败任务、取消已完成任务、隐藏未终态任务）；
//  5. 真实写操作串联验证：retry ct-failed 生成 ct-failed-retry -> 查新任务详情 -> 同幂等键二次 retry 幂等返回 ->
//     dismiss ct-failed -> 查详情验证卡片清除 -> cancel ct-progress -> 查详情与全量列表确认状态收敛。
var Tasks = Module{
	Name: "tasks",
	Seed: SeedTasks,
	Cases: []Case{
		// 1. 列表查询：鉴权、分页、旧类型兼容与多租户隔离
		{Name: "list without token", Method: "GET", Path: "/api/mojing/tasks"},
		{Name: "list with unknown token", Method: "GET", Path: "/api/mojing/tasks", Token: "not-a-token"},
		{Name: "list with expired token", Method: "GET", Path: "/api/mojing/tasks", Token: "expired"},
		{Name: "list default page", Method: "GET", Path: "/api/mojing/tasks", Token: "a"},
		{Name: "list second page", Method: "GET", Path: "/api/mojing/tasks?limit=3&offset=3", Token: "a"},
		{Name: "list limit too large", Method: "GET", Path: "/api/mojing/tasks?limit=500&offset=-4", Token: "a"},
		{Name: "list deep report includes legacy type", Method: "GET", Path: "/api/mojing/tasks?task_type=deep_report", Token: "a"},
		{Name: "list by status", Method: "GET", Path: "/api/mojing/tasks?status=failed", Token: "a"},
		{Name: "list other user", Method: "GET", Path: "/api/mojing/tasks", Token: "b"},

		// 2. 任务详情：卡片可见性与软删除/越权过滤
		{Name: "detail progress", Method: "GET", Path: "/api/mojing/tasks/ct-progress", Token: "a"},
		{Name: "detail dismissed hides card", Method: "GET", Path: "/api/mojing/tasks/ct-dismissed", Token: "a"},
		{Name: "detail deleted", Method: "GET", Path: "/api/mojing/tasks/ct-deleted", Token: "a"},
		{Name: "detail of another user", Method: "GET", Path: "/api/mojing/tasks/ct-other-user", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/tasks/nope", Token: "a"},

		// 3. 任务结果与“首次读取标已读”副作用校验
		{Name: "result completed", Method: "GET", Path: "/api/mojing/tasks/ct-completed/result", Token: "a"},
		{Name: "result marks read once", Method: "GET", Path: "/api/mojing/tasks/ct-completed/result", Token: "a"},
		{Name: "result without content", Method: "GET", Path: "/api/mojing/tasks/ct-completed-empty/result", Token: "a"},
		{Name: "result of running task", Method: "GET", Path: "/api/mojing/tasks/ct-progress/result", Token: "a"},
		{Name: "result of failed task", Method: "GET", Path: "/api/mojing/tasks/ct-failed/result", Token: "a"},
		{Name: "result of cancelled task without message", Method: "GET", Path: "/api/mojing/tasks/ct-cancelled/result", Token: "a"},

		// 4. 动作参数校验与状态机前置拦截（不应改动任何数据库行）
		{Name: "action without token", Method: "POST", Path: "/api/mojing/tasks/ct-failed/retry", Body: `{"idempotency_key":"k1"}`},
		{Name: "action unknown verb", Method: "POST", Path: "/api/mojing/tasks/ct-failed/explode", Token: "a", Body: `{"idempotency_key":"k1"}`},
		{Name: "action without key", Method: "POST", Path: "/api/mojing/tasks/ct-failed/retry", Token: "a", Body: `{}`},
		{Name: "action key too long", Method: "POST", Path: "/api/mojing/tasks/ct-failed/retry", Token: "a",
			Body: `{"idempotency_key":"` + longKey + `"}`},
		{Name: "retry running task", Method: "POST", Path: "/api/mojing/tasks/ct-progress/retry", Token: "a", Body: `{"idempotency_key":"k2"}`},
		{Name: "retry non-retryable failure", Method: "POST", Path: "/api/mojing/tasks/ct-failed-final/retry", Token: "a", Body: `{"idempotency_key":"k3"}`},
		{Name: "cancel completed task", Method: "POST", Path: "/api/mojing/tasks/ct-completed/cancel", Token: "a", Body: `{"idempotency_key":"k4"}`},
		{Name: "dismiss running task", Method: "POST", Path: "/api/mojing/tasks/ct-requested/dismiss", Token: "a", Body: `{"idempotency_key":"k5"}`},
		{Name: "action on another user's task", Method: "POST", Path: "/api/mojing/tasks/ct-other-user/cancel", Token: "a", Body: `{"idempotency_key":"k6"}`},

		// 5. 合法动作执行、幂等重放与后续状态观测（Ignore clock 屏蔽实时写入的时间戳字段）
		{Name: "retry failed task", Method: "POST", Path: "/api/mojing/tasks/ct-failed/retry", Token: "a", Body: `{"idempotency_key":"k7"}`},
		{Name: "retry created follow-up row", Method: "GET", Path: "/api/mojing/tasks/ct-failed-retry", Token: "a", Ignore: clock},
		{Name: "retry again is idempotent on the row", Method: "POST", Path: "/api/mojing/tasks/ct-failed/retry", Token: "a", Body: `{"idempotency_key":"k7"}`},
		{Name: "dismiss failed task", Method: "POST", Path: "/api/mojing/tasks/ct-failed/dismiss", Token: "a", Body: `{"idempotency_key":"k8"}`},
		{Name: "dismissed failed task detail", Method: "GET", Path: "/api/mojing/tasks/ct-failed", Token: "a", Ignore: clock},
		{Name: "cancel running task", Method: "POST", Path: "/api/mojing/tasks/ct-progress/cancel", Token: "a", Body: `{"idempotency_key":"k9"}`},
		{Name: "cancelled task detail", Method: "GET", Path: "/api/mojing/tasks/ct-progress", Token: "a", Ignore: clock},
		{Name: "list after actions", Method: "GET", Path: "/api/mojing/tasks?limit=100", Token: "a", Ignore: clock},
		{Name: "list limit non-numeric", Method: "GET", Path: "/api/mojing/tasks?limit=abc&status=", Token: "a"},
		{Name: "action key only in query", Method: "POST", Path: "/api/mojing/tasks/ct-cancelled/dismiss?idempotency_key=k10", Token: "a"},
	},
}

// longKey 构造长度 201 字节的超长幂等键，用于测试服务端长度上限校验（<=200）。
var longKey = strings.Repeat("k", 201)

// clock 列出由服务端当前时钟写入数据库并在后续 GET 查询中返回的易变时间字段。
var clock = []string{"created_at", "updated_at", "status_changed_at"}

// Modules 是所有已纳入契约录制与校验的 14 个业务模块总注册表。
// scripts/contract/record CLI 工具遍历该切片完成批量 Seed、请求录制与网关契约检查（-check）。
var Modules = []Module{
	Tasks, SkinAnalyses, SkinDiaries, DeepReports, SkincareCabinet,
	Auth, Devices, Realtime, SkinPhotos, Behavior, Media, Chat, License, Firmware,
}
