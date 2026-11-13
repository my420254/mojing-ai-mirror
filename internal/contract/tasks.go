package contract

import "strings"

// Tasks covers GET /api/mojing/tasks, /tasks/{id}, /tasks/{id}/result and
// POST /tasks/{id}/{retry|cancel|dismiss}.
var Tasks = Module{
	Name: "tasks",
	Seed: SeedTasks,
	Cases: []Case{
		{Name: "list without token", Method: "GET", Path: "/api/mojing/tasks"},
		{Name: "list with unknown token", Method: "GET", Path: "/api/mojing/tasks", Token: "not-a-token"},
		{Name: "list with expired token", Method: "GET", Path: "/api/mojing/tasks", Token: "expired"},
		{Name: "list default page", Method: "GET", Path: "/api/mojing/tasks", Token: "a"},
		{Name: "list second page", Method: "GET", Path: "/api/mojing/tasks?limit=3&offset=3", Token: "a"},
		{Name: "list limit too large", Method: "GET", Path: "/api/mojing/tasks?limit=500&offset=-4", Token: "a"},
		{Name: "list deep report includes legacy type", Method: "GET", Path: "/api/mojing/tasks?task_type=deep_report", Token: "a"},
		{Name: "list by status", Method: "GET", Path: "/api/mojing/tasks?status=failed", Token: "a"},
		{Name: "list other user", Method: "GET", Path: "/api/mojing/tasks", Token: "b"},

		{Name: "detail progress", Method: "GET", Path: "/api/mojing/tasks/ct-progress", Token: "a"},
		{Name: "detail dismissed hides card", Method: "GET", Path: "/api/mojing/tasks/ct-dismissed", Token: "a"},
		{Name: "detail deleted", Method: "GET", Path: "/api/mojing/tasks/ct-deleted", Token: "a"},
		{Name: "detail of another user", Method: "GET", Path: "/api/mojing/tasks/ct-other-user", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/tasks/nope", Token: "a"},

		{Name: "result completed", Method: "GET", Path: "/api/mojing/tasks/ct-completed/result", Token: "a"},
		{Name: "result marks read once", Method: "GET", Path: "/api/mojing/tasks/ct-completed/result", Token: "a"},
		{Name: "result without content", Method: "GET", Path: "/api/mojing/tasks/ct-completed-empty/result", Token: "a"},
		{Name: "result of running task", Method: "GET", Path: "/api/mojing/tasks/ct-progress/result", Token: "a"},
		{Name: "result of failed task", Method: "GET", Path: "/api/mojing/tasks/ct-failed/result", Token: "a"},
		{Name: "result of cancelled task without message", Method: "GET", Path: "/api/mojing/tasks/ct-cancelled/result", Token: "a"},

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

var longKey = strings.Repeat("k", 201)

var clock = []string{"created_at", "updated_at", "status_changed_at"}

// Modules lists every recorded module.
var Modules = []Module{
	Tasks, SkinAnalyses, SkinDiaries, DeepReports, SkincareCabinet,
	Auth, Devices, Realtime, SkinPhotos, Behavior, Media, Chat, License, Firmware,
}
