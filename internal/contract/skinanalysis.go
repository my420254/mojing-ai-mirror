package contract

// SkinAnalyses covers GET /api/mojing/skin-analyses/{by-request,by-task/{id},{id}}
// against UpstreamStub's skin processor. A processor that cannot be reached
// is left out: HotGo put the dial error, service address included, in the
// message; mojing-backend answers SKIN_PROCESSOR_REQUEST_FAILED only.
var SkinAnalyses = Module{
	Name: "skin-analyses",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "by-request without token", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&session_id=s1&message_id=m1"},
		{Name: "by-request expired token", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&session_id=s1&message_id=m1", Token: "expired"},
		{Name: "by-request missing all", Method: "GET", Path: "/api/mojing/skin-analyses/by-request", Token: "a"},
		{Name: "by-request missing session", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&message_id=m1", Token: "a"},
		{Name: "by-request missing message without token", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&session_id=s1"},
		{Name: "by-request blank values", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=%20&session_id=%20&message_id=%20", Token: "a"},
		{Name: "by-request signals card", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&session_id=s1&message_id=m1", Token: "a"},
		{Name: "by-request trims values", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=%20sa-task-1%20&session_id=s1%20&message_id=%20m1", Token: "a"},
		{Name: "by-request explicit card", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-explicit&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request other user", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-1&session_id=s1&message_id=m1", Token: "b"},
		{Name: "by-request wrong content type", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-wrong-type&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request content json string", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-string-json&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request upstream 404", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-404&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request upstream 500", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-500&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request upstream bad json", Method: "GET", Path: "/api/mojing/skin-analyses/by-request?task_id=sa-task-bad-json&session_id=s&message_id=m", Token: "a"},

		{Name: "detail without token", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1"},
		{Name: "detail wrapped", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1", Token: "a"},
		{Name: "detail top-level record", Method: "GET", Path: "/api/mojing/skin-analyses/sa-2", Token: "a"},
		{Name: "detail wrapped wrong type", Method: "GET", Path: "/api/mojing/skin-analyses/sa-wrapped-wrong-type", Token: "a"},
		{Name: "detail wrong type", Method: "GET", Path: "/api/mojing/skin-analyses/sa-wrong-type", Token: "a"},
		{Name: "detail blank id", Method: "GET", Path: "/api/mojing/skin-analyses/%20", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/skin-analyses/nope", Token: "a"},
		{Name: "detail other user", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1", Token: "b"},
		{Name: "detail upstream 502", Method: "GET", Path: "/api/mojing/skin-analyses/sa-500", Token: "a"},

		{Name: "by-task without token", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1"},
		{Name: "by-task found", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1", Token: "a"},
		{Name: "by-task blank id", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/%20", Token: "a"},
		{Name: "by-task none", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/other", Token: "a"},
		{Name: "by-task other user", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1", Token: "b"},
	},
}
