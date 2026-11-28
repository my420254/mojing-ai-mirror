package contract

import (
	"net/http"
)

// DeepReports 定义深度护肤报告域（/api/mojing/deep-reports/*）的黄金契约模块，
// 对接 UpstreamStub 提供的 /api/deep-report/* 路由。
// 核心覆盖场景：
//   - 报告列表分页、limit 上限裁剪（limit=500）、跨用户隔离、上游 503 CONNECTION_ERROR 映射为维护态提示；
//   - 报告详情（完整报告含 Markdown 脚注与雷达图维度、残缺 overview 容错、空白 ID 校验、跨用户 404、502 透传映射）；
//   - 标记已读（POST .../read）、成长曲线（growth-chart）及重新生成（regenerate）及各自 404 边界；
//   - 复用 SeedSkinDiaries 中的媒体资产夹具，验证上游签名 TOS 图片 URL 被重写为稳定 CDN URL。
var DeepReports = Module{
	Name: "deep-reports",
	Seed: SeedSkinDiaries, // 复用 media_assets 夹具以测试签名 TOS 图片链接重写
	Cases: []Case{
		// 1. 报告列表查询及分页/限流/异常映射
		{Name: "list without token", Method: "GET", Path: "/api/mojing/deep-reports"},
		{Name: "list", Method: "GET", Path: "/api/mojing/deep-reports", Token: "a"},
		{Name: "list limit too large", Method: "GET", Path: "/api/mojing/deep-reports?limit=500", Token: "a"},
		{Name: "list other user empty", Method: "GET", Path: "/api/mojing/deep-reports", Token: "b"},
		{Name: "list upstream 503", Method: "GET", Path: "/api/mojing/deep-reports?limit=1&offset=99", Token: "a"},

		// 2. 报告详情读取、不完整结构容错、空白路径校验与跨用户隔离
		{Name: "detail without token", Method: "GET", Path: "/api/mojing/deep-reports/dr-1"},
		{Name: "detail", Method: "GET", Path: "/api/mojing/deep-reports/dr-1", Token: "a"},
		{Name: "detail incomplete overview", Method: "GET", Path: "/api/mojing/deep-reports/dr-incomplete", Token: "a"},
		{Name: "detail blank id", Method: "GET", Path: "/api/mojing/deep-reports/%20", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/deep-reports/nope", Token: "a"},
		{Name: "detail other user", Method: "GET", Path: "/api/mojing/deep-reports/dr-1", Token: "b"},
		{Name: "detail upstream 502", Method: "GET", Path: "/api/mojing/deep-reports/dr-502", Token: "a"},

		// 3. 标记已读、成长曲线与重新生成接口
		{Name: "mark-read", Method: "POST", Path: "/api/mojing/deep-reports/dr-1/read", Token: "a"},
		{Name: "mark-read unknown", Method: "POST", Path: "/api/mojing/deep-reports/nope/read", Token: "a"},

		{Name: "growth", Method: "GET", Path: "/api/mojing/deep-reports/dr-1/growth-chart", Token: "a"},
		{Name: "growth unknown", Method: "GET", Path: "/api/mojing/deep-reports/nope/growth-chart", Token: "a"},

		{Name: "regenerate", Method: "POST", Path: "/api/mojing/deep-reports/dr-1/regenerate", Token: "a", Body: `{"focusTags":["补水"]}`},
		{Name: "regenerate unknown", Method: "POST", Path: "/api/mojing/deep-reports/nope/regenerate", Token: "a", Body: `{}`},
	},
}

// deepReportRoutes 向 UpstreamStub 注册深度报告上游微服务的模拟端点。
// 所有端点均通过查询参数 user_id 校验数据归属，确保 mojing-backend 正确透传当前登录用户身份。
func deepReportRoutes(mux *http.ServeMux) {
	// 列表接口：offset=99 触发上游 503 CONNECTION_ERROR 模拟，用于验证服务降级/维护错误码映射。
	mux.HandleFunc("GET /api/deep-report/reports", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if q.Get("offset") == "99" {
			writeJSON(w, 503, obj{"code": "CONNECTION_ERROR", "message": "DeepResearch PostgreSQL 不可用，页面投影未就绪"})
			return
		}
		if q.Get("user_id") != UserA {
			writeJSON(w, 200, obj{"data": obj{"reports": []any{}, "total": 0}})
			return
		}
		writeJSON(w, 200, obj{"data": obj{
			"reports": []any{obj{
				"reportId": "dr-1", "summary": "整体稳定", "readStatus": 0,
				"createTime": "2026-11-01 08:00:00", "overallScore": 82,
				"signalNames": []any{"泛红"}, "skinImageUrl": signedTOS(mediaKeyA),
			}},
			"total": 1,
		}})
	})
	// 详情接口：dr-1 返回完整报告结构，dr-incomplete 缺少 overview，dr-502 返回网关错误 502。
	mux.HandleFunc("GET /api/deep-report/reports/{id}", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("user_id") != UserA {
			writeJSON(w, 404, obj{"detail": "not found"})
			return
		}
		switch id := r.PathValue("id"); id {
		case "dr-1":
			writeJSON(w, 200, obj{"data": obj{
				"reportId": id, "summary": "整体稳定", "readStatus": 0,
				"createTime": "2026-11-01 08:00:00", "dayNumber": 3,
				"firstReportTime": "2026-10-01 08:00:00",
				"sessionId":       "sess-1", "contentId": "c-1",
				"content": "正文[^1]\n\n[^1]: 参考 | https://example.com/a\n",
				"overview": obj{
					"radarDimensions": []any{obj{"name": "屏障", "level": "稳定", "score": 0}},
				},
				"decode": obj{"signals": []any{obj{"name": "泛红", "type": "inflammation"}}},
				"secret": obj{"tip": "保湿"},
				"track":  obj{"image_analysis_task_id": "sa-task-1"},
			}})
		case "dr-incomplete":
			writeJSON(w, 200, obj{"data": obj{
				"reportId": id, "summary": "未完整", "content": "",
				"decode": obj{"signals": []any{obj{"name": "毛孔", "label": "毛孔粗大"}}},
			}})
		case "dr-502":
			writeJSON(w, 502, obj{"detail": "bad gateway"})
		default:
			writeJSON(w, 404, obj{"detail": "not found"})
		}
	})
	// 已读接口：仅 UserA 的 dr-1 返回已读状态 readStatus=1，其余返回 404。
	mux.HandleFunc("POST /api/deep-report/reports/{id}/read", func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("id")
		if r.URL.Query().Get("user_id") != UserA || id != "dr-1" {
			writeJSON(w, 404, obj{"detail": "not found"})
			return
		}
		writeJSON(w, 200, obj{"data": obj{"reportId": id, "readStatus": 1}})
	})
	// 重新生成接口：handler.submitRegenerate 调用 POST /api/deep-report/generate。
	mux.HandleFunc("POST /api/deep-report/generate", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": obj{"reportId": "dr-1", "status": "queued"}})
	})
}
