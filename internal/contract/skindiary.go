package contract

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"

	"github.com/jackc/pgx/v5/pgxpool"
)

// SkinDiaries covers GET /api/mojing/skin-diaries/{by-request,latest,history,{id}}
// against UpstreamStub's skin diary service: render views first, the legacy
// service-content endpoints on 404, and signed TOS image URLs swapped for the
// stable URL of the caller's uploaded media asset.
var SkinDiaries = Module{
	Name: "skin-diaries",
	Seed: SeedSkinDiaries,
	Cases: []Case{
		{Name: "by-request without token", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m"},
		{Name: "by-request missing message", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s", Token: "a"},
		{Name: "by-request render view", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request legacy fallback", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-legacy&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request gone on both", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-gone&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request upstream 500", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-500&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request empty", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=other&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request other user", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m", Token: "b"},

		{Name: "latest without token", Method: "GET", Path: "/api/mojing/skin-diaries/latest"},
		{Name: "latest", Method: "GET", Path: "/api/mojing/skin-diaries/latest", Token: "a"},
		{Name: "latest when none", Method: "GET", Path: "/api/mojing/skin-diaries/latest", Token: "b"},

		{Name: "history without token", Method: "GET", Path: "/api/mojing/skin-diaries/history"},
		{Name: "history default page", Method: "GET", Path: "/api/mojing/skin-diaries/history", Token: "a"},
		{Name: "history page 2 size 2", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=2&pageSize=2", Token: "a"},
		{Name: "history pageSize too large", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=-3&pageSize=500", Token: "a"},
		{Name: "history pageNo non-numeric", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=abc&pageSize=", Token: "a"},
		{Name: "history legacy fallback", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageSize=5", Token: "b"},

		{Name: "detail without token", Method: "GET", Path: "/api/mojing/skin-diaries/rv-1"},
		{Name: "detail wrapped render view", Method: "GET", Path: "/api/mojing/skin-diaries/rv-1", Token: "a"},
		{Name: "detail top-level render view", Method: "GET", Path: "/api/mojing/skin-diaries/sd-top", Token: "a"},
		{Name: "detail legacy fallback", Method: "GET", Path: "/api/mojing/skin-diaries/sd-legacy", Token: "a"},
		{Name: "detail wrong type", Method: "GET", Path: "/api/mojing/skin-diaries/sd-wrong", Token: "a"},
		{Name: "detail upstream 502", Method: "GET", Path: "/api/mojing/skin-diaries/sd-502", Token: "a"},
		{Name: "detail unknown", Method: "GET", Path: "/api/mojing/skin-diaries/nope", Token: "a"},
		{Name: "detail blank id", Method: "GET", Path: "/api/mojing/skin-diaries/%20", Token: "a"},
		{Name: "detail other user", Method: "GET", Path: "/api/mojing/skin-diaries/rv-1", Token: "b"},
	},
}

// Object keys of the media fixtures; the stub signs URLs for them.
const (
	mediaKeyA       = "skin/a/photo-1.jpg"
	mediaKeyDeleted = "skin/a/deleted.jpg"
	mediaKeyOfB     = "skin/b/photo-9.jpg"
)

// SeedSkinDiaries adds media assets the diary images resolve against: one
// uploaded asset of user A, one deleted, and one of user B.
func SeedSkinDiaries(ctx context.Context, db *pgxpool.Pool) error {
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.media_assets where user_id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	rows := []struct {
		id, user, key, url string
		deleted            bool
	}{
		{"f0000000-0000-4000-8000-000000000001", UserA, mediaKeyA, "https://cdn.example/stable/photo-1.jpg", false},
		{"f0000000-0000-4000-8000-000000000002", UserA, mediaKeyDeleted, "https://cdn.example/stable/deleted.jpg", true},
		{"f0000000-0000-4000-8000-000000000003", UserB, mediaKeyOfB, "https://cdn.example/stable/photo-9.jpg", false},
	}
	for _, r := range rows {
		if _, err := db.Exec(ctx, `
			insert into backend.media_assets (id, user_id, source_type, media_type, object_key, media_url, upload_status, deleted)
			values ($1, $2, 'skin_photo', 'image', $3, $4, 'uploaded', $5)`, r.id, r.user, r.key, r.url, r.deleted); err != nil {
			return fmt.Errorf("seed media %s: %w", r.key, err)
		}
	}
	return nil
}

func signedTOS(key string) string {
	return "https://bucket.tos-cn-beijing.volces.com/" + key + "?X-Tos-Algorithm=TOS4-HMAC-SHA256&X-Tos-Signature=abc&X-Tos-Expires=3600"
}

// renderView is the current skin diary contract: a flat display record.
func renderView(id, state string) obj {
	return obj{
		"id": id, "service_content_id": "sc-" + id, "state": state, "summary": "  皮肤整体稳定  ",
		"is_yesterday": "true", "analyzed_at": "2026-11-01 08:00:00",
		"chips":           []any{obj{"label": "水润", "tone": "good"}, "skip"},
		"morning_steps":   []any{obj{"step": "洁面"}, obj{"step": "防晒"}},
		"eveningSteps":    []any{obj{"step": "修护"}},
		"sourceImageUrls": []any{signedTOS(mediaKeyA), signedTOS(mediaKeyDeleted), signedTOS(mediaKeyOfB), "https://plain.example/x.jpg", 42},
	}
}

// legacyContent is the first skin diary contract: a nested service content.
func legacyContent(id string) obj {
	return obj{
		"identity":   obj{"id": id},
		"content":    obj{"content_type": "skin_diary", "summary": "旧版摘要", "content_date": "2026-10-30"},
		"timestamps": obj{"created_at": "2026-10-30T01:00:00Z", "updated_at": "2026-10-30T02:00:00Z"},
		"data": obj{"content_json": obj{
			"display": obj{"state": "improving", "chips": []any{obj{"label": "改善"}}, "source_image_urls": `["` + signedTOS(mediaKeyA) + `"]`},
			"result":  obj{"analyzed_at": "2026-10-30 09:30:00"},
		}},
	}
}

func skinDiaryRoutes(mux *http.ServeMux) {
	mux.HandleFunc("GET /render-views/by-request", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if q.Get("user_id") != UserA {
			writeJSON(w, 200, obj{"render_views": []any{}})
			return
		}
		switch q.Get("task_id") {
		case "sd-task-1":
			writeJSON(w, 200, obj{"render_views": []any{"x", renderView("rv-1", "concern")}})
		case "sd-task-legacy", "sd-task-gone":
			writeJSON(w, 404, obj{"detail": "not found"})
		case "sd-task-500":
			writeJSON(w, 500, obj{"detail": "boom"})
		default:
			writeJSON(w, 200, obj{"render_views": []any{}})
		}
	})
	mux.HandleFunc("GET /service-contents/by-request", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("task_id") == "sd-task-legacy" {
			writeJSON(w, 200, obj{"service_contents": []any{legacyContent("sd-legacy")}})
			return
		}
		writeJSON(w, 404, obj{"detail": "not found"})
	})
	mux.HandleFunc("GET /render-views", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		switch q.Get("user_id") {
		case UserA:
			// The summary echoes the paging HotGo sent.
			page := renderView("rv-page", "nonsense")
			page["summary"] = "limit=" + q.Get("limit") + " offset=" + q.Get("offset")
			writeJSON(w, 200, obj{"render_views": []any{renderView("rv-1", "excellent"), page}, "total": "7"})
		case UserB:
			if q.Get("limit") == "1" {
				writeJSON(w, 200, obj{"render_views": []any{}})
				return
			}
			writeJSON(w, 404, obj{"detail": "not found"})
		default:
			writeJSON(w, 200, obj{"render_views": []any{}})
		}
	})
	mux.HandleFunc("GET /service-contents", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"contents": []any{legacyContent("sd-legacy"), obj{"id": "x", "content_type": "skin_analysis_result"}}, "count": 0})
	})
	mux.HandleFunc("GET /render-views/{id}", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("user_id") != UserA {
			writeJSON(w, 404, obj{"detail": "not found"})
			return
		}
		switch id := r.PathValue("id"); id {
		case "rv-1":
			writeJSON(w, 200, obj{"render_view": renderView(id, "fluctuating")})
		case "sd-top":
			writeJSON(w, 200, renderView(id, "stable"))
		case "sd-502":
			writeJSON(w, 502, obj{"detail": "bad gateway"})
		default:
			writeJSON(w, 404, obj{"detail": "not found"})
		}
	})
	mux.HandleFunc("GET /service-contents/{id}", func(w http.ResponseWriter, r *http.Request) {
		switch id := r.PathValue("id"); id {
		case "sd-legacy":
			writeJSON(w, 200, obj{"service_content": legacyContent(id)})
		case "sd-wrong":
			b, _ := json.Marshal(obj{"id": id, "content_type": "skin_analysis_result"})
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write(b)
		default:
			writeJSON(w, 404, obj{"detail": "not found"})
		}
	})
}
