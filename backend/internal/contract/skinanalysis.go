package contract

// SkinAnalyses 定义测肤结果查询域（GET /api/mojing/skin-analyses/{by-request,by-task/{id},{id}}）的黄金契约模块，
// 对接 UpstreamStub 模拟的皮肤分析结果微服务（/skin-analysis/service-contents*）。
// 覆盖核心场景：
//   - by-request：鉴权顺序、缺参/空白字符串校验、参数前后空白自动 trim、signals 派生卡片 vs 显式卡片结构、
//     跨用户隔离、content_type 类型过滤、content_json 字符串嵌套数组解析、上游 404/500/非 JSON 容错；
//   - detail（/{id}）：外层包装（service_content）与顶层直出、被包装记录类型不匹配回退外层对象、空白 ID、502 映射；
//   - by-task：按任务 ID 精确查询、空白路径校验、空结果及跨用户隔离。
//
// 说明：上游建连失败（Dial Error）分支未纳入本录制集，因旧版 HotGo 会将内网地址拼入错误消息，
// 而 mojing-backend 刻意收敛为仅返回 SKIN_PROCESSOR_REQUEST_FAILED 以避免拓扑信息泄漏。
var SkinAnalyses = Module{
	Name: "skin-analyses",
	Seed: SeedUsers,
	Cases: []Case{
		// 1. 按三元组（task_id / session_id / message_id）查询测肤结果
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

		// 2. 按记录 ID 查询测肤详情
		{Name: "detail without token", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1"},
		{Name: "detail wrapped", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1", Token: "a"},
		{Name: "detail top-level record", Method: "GET", Path: "/api/mojing/skin-analyses/sa-2", Token: "a"},
		{Name: "detail wrapped wrong type", Method: "GET", Path: "/api/mojing/skin-analyses/sa-wrapped-wrong-type", Token: "a"},
		{Name: "detail wrong type", Method: "GET", Path: "/api/mojing/skin-analyses/sa-wrong-type", Token: "a"},
		{Name: "detail blank id", Method: "GET", Path: "/api/mojing/skin-analyses/%20", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/skin-analyses/nope", Token: "a"},
		{Name: "detail other user", Method: "GET", Path: "/api/mojing/skin-analyses/sa-1", Token: "b"},
		{Name: "detail upstream 502", Method: "GET", Path: "/api/mojing/skin-analyses/sa-500", Token: "a"},

		// 3. 按任务 ID 查询测肤结果
		{Name: "by-task without token", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1"},
		{Name: "by-task found", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1", Token: "a"},
		{Name: "by-task blank id", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/%20", Token: "a"},
		{Name: "by-task none", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/other", Token: "a"},
		{Name: "by-task other user", Method: "GET", Path: "/api/mojing/skin-analyses/by-task/sa-task-1", Token: "b"},
	},
}
