package contract

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"

	"github.com/jackc/pgx/v5/pgxpool"
)

// SkinDiaries 定义肌肤日记查询域（GET /api/mojing/skin-diaries/{by-request,latest,history,{id}}）的黄金契约模块，
// 对接 UpstreamStub 注册的肌肤日记双协议上游路由：
//   - 新版视图协议（/render-views*）：优先查询，返回扁平化展示结构体；
//   - 旧版降级协议（/service-contents*）：当新版接口返回 404 时自动降级回退读取嵌套旧格式；
//   - 媒体 URL 改写：将上游签名 TOS 临时链接（含 X-Tos-Signature）匹配 backend.media_assets 中的 object_key，
//     仅当资产归属当前调用方且未软删除时替换为稳定的 CDN 持久化 URL（media_url），否则剥离或保留非 TOS 链接。
var SkinDiaries = Module{
	Name: "skin-diaries",
	Seed: SeedSkinDiaries,
	Cases: []Case{
		// 1. by-request：覆盖未鉴权、缺参、render-view 命中、404 降级 legacy、双端皆 404、500 及跨用户隔离
		{Name: "by-request without token", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m"},
		{Name: "by-request missing message", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s", Token: "a"},
		{Name: "by-request render view", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request legacy fallback", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-legacy&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request gone on both", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-gone&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request upstream 500", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-500&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request empty", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=other&session_id=s&message_id=m", Token: "a"},
		{Name: "by-request other user", Method: "GET", Path: "/api/mojing/skin-diaries/by-request?task_id=sd-task-1&session_id=s&message_id=m", Token: "b"},

		// 2. latest：最新一篇日记（有记录 vs 空结果）
		{Name: "latest without token", Method: "GET", Path: "/api/mojing/skin-diaries/latest"},
		{Name: "latest", Method: "GET", Path: "/api/mojing/skin-diaries/latest", Token: "a"},
		{Name: "latest when none", Method: "GET", Path: "/api/mojing/skin-diaries/latest", Token: "b"},

		// 3. history：分页参数解析（默认、指定页码、负数/超大 pageSize 钳位、非数字参数兜底、404 降级旧接口）
		{Name: "history without token", Method: "GET", Path: "/api/mojing/skin-diaries/history"},
		{Name: "history default page", Method: "GET", Path: "/api/mojing/skin-diaries/history", Token: "a"},
		{Name: "history page 2 size 2", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=2&pageSize=2", Token: "a"},
		{Name: "history pageSize too large", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=-3&pageSize=500", Token: "a"},
		{Name: "history pageNo non-numeric", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageNo=abc&pageSize=", Token: "a"},
		{Name: "history legacy fallback", Method: "GET", Path: "/api/mojing/skin-diaries/history?pageSize=5", Token: "b"},

		// 4. detail：包装结构/顶层结构、legacy 降级、错误 content_type 拦截、502 映射、空白 ID 及跨用户隔离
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

// 预置媒体资产的对象键（object_key），用于构造上游响应中的签名 TOS URL 并验证权限与删除过滤。
const (
	mediaKeyA       = "skin/a/photo-1.jpg" // UserA 正常已上传的资产
	mediaKeyDeleted = "skin/a/deleted.jpg" // UserA 已软删除（deleted=true）的资产，不应替换为稳定链接
	mediaKeyOfB     = "skin/b/photo-9.jpg" // UserB 拥有的资产，UserA 查询时不可越权改写
)

// SeedSkinDiaries 重置夹具用户并植入三条 media_assets 记录（A 正常、A 已删除、B 正常），
// 供 SkinDiaries 与 DeepReports 共同测试签名 TOS 链接到稳定 CDN URL 的解析与隔离规则。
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

// signedTOS 构造带火山引擎 TOS v4 临时签名参数的私有桶访问链接，用于模拟上游返回的短期签名 URL。
func signedTOS(key string) string {
	return "https://bucket.tos-cn-beijing.volces.com/" + key + "?X-Tos-Algorithm=TOS4-HMAC-SHA256&X-Tos-Signature=abc&X-Tos-Expires=3600"
}

// renderView 构造新版肌肤日记协议（flat render_view）的模拟响应对象，故意混入首尾空格、
// 字符串布尔值 "true"、非法数组元素（"skip"、42）以及四种不同权限状态的 image URL 以测试清洗逻辑。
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

// legacyContent 构造旧版肌肤日记协议（嵌套 service_content）的模拟响应对象，
// 其中 source_image_urls 以双重 JSON 编码字符串形式存在，用于验证服务端反序列化兼容能力。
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

// skinDiaryRoutes 向 UpstreamStub 注册新版 /render-views* 与旧版 /service-contents* 两套模拟路由，
// 用于驱动主备降级与分页透传等契约场景。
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
			// 在 summary 中回显收到的 limit 与 offset，用于契约断言后端分页参数换算及上限钳位是否正确。
			page := renderView("rv-page", "nonsense")
			page["summary"] = "limit=" + q.Get("limit") + " offset=" + q.Get("offset")
			writeJSON(w, 200, obj{"render_views": []any{renderView("rv-1", "excellent"), page}, "total": "7"})
		case UserB:
			// latest 接口请求 limit=1 时返回空数组；history 请求更大 limit 时返回 404 以触发降级旧接口测试。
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
