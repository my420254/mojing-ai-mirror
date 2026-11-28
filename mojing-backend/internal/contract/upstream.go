package contract

import (
	"encoding/json"
	"net/http"
	"strings"
)

// UpstreamStub 聚合构建所有外部内容微服务的统一模拟 HTTP 服务器，替代配置中的
// MOJING_SKIN_PROCESSOR_BASE_URL、MOJING_SKIN_DIARY_BASE_URL、MOJING_DEEP_RESEARCH_BASE_URL、
// MOJING_SKIN_VAULT_BASE_URL 与 MOJING_SKIN_PHOTO_PROCESSOR_BASE_URL。
// 由于各下游服务的路由前缀互不重叠，单个 http.ServeMux 即可同时托管全部下游 Stub。
// 所有处理器均会检查透传的 user_id 查询参数或请求标识，从而在契约测试中一并验证身份透传的正确性。
func UpstreamStub() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /skin-analysis/service-contents", skinAnalysisByRequest)
	mux.HandleFunc("GET /skin-analysis/service-contents/by-task/{task_id}", skinAnalysisByTask)
	mux.HandleFunc("GET /skin-analysis/service-contents/{id}", skinAnalysisDetail)
	skinDiaryRoutes(mux)
	deepReportRoutes(mux)
	skinVaultRoutes(mux)
	skinPhotoRoutes(mux)
	return mux
}

// writeJSON 是 UpstreamStub 内部使用的公共 JSON 响应辅助函数。
func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

// obj 是 map[string]any 的简洁类型别名，用于更直观地拼装嵌套 JSON 夹具响应。
type obj = map[string]any

// skinAnalysisFormatted 构造旧版/信号驱动格式的测肤记录：
// 自身不带 results/imageUrl/advice 字段，由后端从 formatted_content_json.decode_json.signals 中提取卡片指标；
// 同时混入非对象元素（"not-an-object"）以验证后端切片解析的健壮性。
func skinAnalysisFormatted(id string) obj {
	return obj{
		"id": id, "content_type": "skin_analysis_result", "summary": "  T区偏油，两颊轻微泛红  ",
		"formatted_content_json": obj{
			"decode_json": obj{"signals": []any{
				obj{"signal_code": "oil", "location_text": "T区", "images": []any{obj{"image_url": "https://img.example/oil.jpg"}}},
				obj{"label": "泛红", "severity": 2, "color": "#FF0000", "ai_level_detail": "注意保湿"},
				"not-an-object",
			}},
		},
	}
}

// skinAnalysisExplicit 构造新版显式格式的测肤记录：直接携带完整的 results、image_url、card_intro 与 suggestion。
func skinAnalysisExplicit(id string) obj {
	return obj{
		"content_id": id, "contentType": "skin_analysis_result",
		"content_json": obj{
			"analysis_id": "explicit-" + id, "image_url": "https://img.example/full.jpg", "content": "整体状态良好",
			"card_intro": "测肤结果", "suggestion": "坚持防晒",
			"results": []any{obj{"label": "水分", "value": 72, "color": "#00AAFF"}, obj{"label": "油分", "value": "适中"}},
		},
	}
}

// skinAnalysisByRequest 模拟按 (user_id, task_id, session_id, message_id) 查询测肤结果：
// 通过不同 task_id 覆盖信号卡片、显式卡片、错误类型、JSON 字符串数组以及 404/500/非法 JSON 异常。
func skinAnalysisByRequest(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	if q.Get("user_id") != UserA {
		writeJSON(w, 200, obj{"service_contents": []any{}})
		return
	}
	switch q.Get("task_id") {
	case "sa-task-1":
		if q.Get("session_id") != "s1" || q.Get("message_id") != "m1" {
			writeJSON(w, 200, obj{"service_contents": []any{}})
			return
		}
		writeJSON(w, 200, obj{"service_contents": []any{skinAnalysisFormatted("sa-1")}})
	case "sa-task-explicit":
		writeJSON(w, 200, obj{"contents": []any{skinAnalysisExplicit("sa-2")}})
	case "sa-task-wrong-type":
		writeJSON(w, 200, obj{"service_contents": []any{obj{"id": "x", "content_type": "skin_diary"}}})
	case "sa-task-string-json":
		// 模拟历史数据中 content_json 以 JSON 字符串形式包裹一个对象数组的极端情况。
		inner, _ := json.Marshal([]any{obj{"content": "来自字符串", "results": []any{obj{"label": "毛孔", "value": "粗大"}}}})
		writeJSON(w, 200, obj{"service_contents": []any{"skip-me", obj{"id": "sa-3", "content_json": string(inner)}}})
	case "sa-task-404":
		writeJSON(w, 404, obj{"detail": "not found"})
	case "sa-task-500":
		writeJSON(w, 500, obj{"detail": "boom"})
	case "sa-task-bad-json":
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte("{not json"))
	default:
		writeJSON(w, 200, obj{"service_contents": []any{}})
	}
}

// skinAnalysisDetail 模拟按记录 ID 获取测肤详情，覆盖包装对象、顶层对象、嵌套类型不匹配回退及 502。
func skinAnalysisDetail(w http.ResponseWriter, r *http.Request) {
	if r.URL.Query().Get("user_id") != UserA {
		writeJSON(w, 404, obj{"detail": "not found"})
		return
	}
	switch id := r.PathValue("id"); {
	case id == "sa-1":
		writeJSON(w, 200, obj{"service_content": skinAnalysisFormatted(id)})
	case id == "sa-2":
		writeJSON(w, 200, skinAnalysisExplicit(id))
	case id == "sa-wrapped-wrong-type":
		// 内部的 service_content 因类型不匹配被拒绝时，后端会退回读取外层对象字段。
		writeJSON(w, 200, obj{"service_content": obj{"id": id, "content_type": "skin_diary"}, "summary": "外层摘要"})
	case id == "sa-wrong-type":
		writeJSON(w, 200, obj{"id": id, "content_type": "skin_diary"})
	case strings.HasPrefix(id, "sa-500"):
		writeJSON(w, 502, obj{"detail": "bad gateway"})
	default:
		writeJSON(w, 404, obj{"detail": "not found"})
	}
}

// skinPhotoRoutes 注册皮肤照片预处理服务的模拟端点（POST /api/process）。
func skinPhotoRoutes(mux *http.ServeMux) {
	mux.HandleFunc("POST /api/process", func(w http.ResponseWriter, r *http.Request) {
		var body obj
		_ = jsonDecode(r, &body)
		switch body["image_url"] {
		case "noface":
			writeJSON(w, 422, obj{"detail": "no face"})
		case "boom":
			writeJSON(w, 500, obj{"detail": "boom"})
		case "bad":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte("{not json"))
		default:
			region, _ := body["region"].(string)
			writeJSON(w, 200, obj{"url": body["image_url"], "region": region, "size": []any{640, 480}})
		}
	})
}

// skinAnalysisByTask 模拟按 task_id 直接检索测肤结果记录。
func skinAnalysisByTask(w http.ResponseWriter, r *http.Request) {
	if r.URL.Query().Get("user_id") != UserA || r.PathValue("task_id") != "sa-task-1" {
		writeJSON(w, 200, obj{"service_contents": []any{}})
		return
	}
	writeJSON(w, 200, obj{"service_contents": []any{skinAnalysisFormatted("sa-1")}})
}
