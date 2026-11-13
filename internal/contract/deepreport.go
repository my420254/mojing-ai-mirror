package contract

import (
	"net/http"
)

// DeepReports covers /api/mojing/deep-reports against UpstreamStub's
// /api/deep-report/* routes, including maintenance mapping and media rewrite.
var DeepReports = Module{
	Name: "deep-reports",
	Seed: SeedSkinDiaries, // reuses media fixtures for signed TOS images
	Cases: []Case{
		{Name: "list without token", Method: "GET", Path: "/api/mojing/deep-reports"},
		{Name: "list", Method: "GET", Path: "/api/mojing/deep-reports", Token: "a"},
		{Name: "list limit too large", Method: "GET", Path: "/api/mojing/deep-reports?limit=500", Token: "a"},
		{Name: "list other user empty", Method: "GET", Path: "/api/mojing/deep-reports", Token: "b"},
		{Name: "list upstream 503", Method: "GET", Path: "/api/mojing/deep-reports?limit=1&offset=99", Token: "a"},

		{Name: "detail without token", Method: "GET", Path: "/api/mojing/deep-reports/dr-1"},
		{Name: "detail", Method: "GET", Path: "/api/mojing/deep-reports/dr-1", Token: "a"},
		{Name: "detail incomplete overview", Method: "GET", Path: "/api/mojing/deep-reports/dr-incomplete", Token: "a"},
		{Name: "detail blank id", Method: "GET", Path: "/api/mojing/deep-reports/%20", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/deep-reports/nope", Token: "a"},
		{Name: "detail other user", Method: "GET", Path: "/api/mojing/deep-reports/dr-1", Token: "b"},
		{Name: "detail upstream 502", Method: "GET", Path: "/api/mojing/deep-reports/dr-502", Token: "a"},

		{Name: "mark-read", Method: "POST", Path: "/api/mojing/deep-reports/dr-1/read", Token: "a"},
		{Name: "mark-read unknown", Method: "POST", Path: "/api/mojing/deep-reports/nope/read", Token: "a"},

		{Name: "growth", Method: "GET", Path: "/api/mojing/deep-reports/dr-1/growth-chart", Token: "a"},
		{Name: "growth unknown", Method: "GET", Path: "/api/mojing/deep-reports/nope/growth-chart", Token: "a"},

		{Name: "regenerate", Method: "POST", Path: "/api/mojing/deep-reports/dr-1/regenerate", Token: "a", Body: `{"focusTags":["补水"]}`},
		{Name: "regenerate unknown", Method: "POST", Path: "/api/mojing/deep-reports/nope/regenerate", Token: "a", Body: `{}`},
	},
}

func deepReportRoutes(mux *http.ServeMux) {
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
	mux.HandleFunc("POST /api/deep-report/reports/{id}/read", func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("id")
		if r.URL.Query().Get("user_id") != UserA || id != "dr-1" {
			writeJSON(w, 404, obj{"detail": "not found"})
			return
		}
		writeJSON(w, 200, obj{"data": obj{"reportId": id, "readStatus": 1}})
	})
}
