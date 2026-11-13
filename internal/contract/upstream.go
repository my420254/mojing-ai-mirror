package contract

import (
	"encoding/json"
	"net/http"
	"strings"
)

// UpstreamStub stands in for every external content service HotGo's
// mojing.externalServices points at. Paths do not overlap between services,
// so one server serves them all. Answers are fixed per id and depend on the
// user_id query parameter, so forwarding the caller's identity is tested too.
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

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

type obj = map[string]any

// skinAnalysisFormatted has no results/imageUrl/advice of its own: the card
// derives them from decode_json.signals.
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

// skinAnalysisExplicit carries every card field, as newer processors do.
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
		// content_json as a string holding an array of objects.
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
		// The wrapped record is rejected; the outer object is read instead.
		writeJSON(w, 200, obj{"service_content": obj{"id": id, "content_type": "skin_diary"}, "summary": "外层摘要"})
	case id == "sa-wrong-type":
		writeJSON(w, 200, obj{"id": id, "content_type": "skin_diary"})
	case strings.HasPrefix(id, "sa-500"):
		writeJSON(w, 502, obj{"detail": "bad gateway"})
	default:
		writeJSON(w, 404, obj{"detail": "not found"})
	}
}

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

func skinAnalysisByTask(w http.ResponseWriter, r *http.Request) {
	if r.URL.Query().Get("user_id") != UserA || r.PathValue("task_id") != "sa-task-1" {
		writeJSON(w, 200, obj{"service_contents": []any{}})
		return
	}
	writeJSON(w, 200, obj{"service_contents": []any{skinAnalysisFormatted("sa-1")}})
}
