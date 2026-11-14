package contract

import (
	"encoding/json"
	"net/http"
)

// SkincareCabinet 定义护肤品柜与每日护肤方案域（/api/mojing/skincare-cabinet/*）的黄金契约模块，
// 对接 UpstreamStub 注册的 SkinVault（/api/v2/cabinet/*、/api/cabinet/*）与 CarePlan（/v2/care-plans/*）路由。
// 覆盖核心场景：
//   - 产品列表、limit 裁剪（limit=500）、数量统计（count）、详情与 404；
//   - 产品创建与重名冲突（409 PRODUCT_ALREADY_EXISTS）；
//   - 乐观锁更新：apiVersion=2 但缺少 expectedVersion 的拦截与携带 expectedVersion=1 的 v2 更新；
//   - 确认使用状态（confirm）、删除（delete）、分类汇总（categories）；
//   - 今日护肤方案（today 含早晚步骤 vs 无方案日期 2099-01-01）及调研任务关联产品查询。
var SkincareCabinet = Module{
	Name: "skincare-cabinet",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "list without token", Method: "GET", Path: "/api/mojing/skincare-cabinet/products"},
		{Name: "list", Method: "GET", Path: "/api/mojing/skincare-cabinet/products", Token: "a"},
		{Name: "list limit too large", Method: "GET", Path: "/api/mojing/skincare-cabinet/products?limit=500", Token: "a"},
		{Name: "count", Method: "GET", Path: "/api/mojing/skincare-cabinet/products/count", Token: "a"},
		{Name: "detail", Method: "GET", Path: "/api/mojing/skincare-cabinet/products/p-1", Token: "a"},
		{Name: "detail missing", Method: "GET", Path: "/api/mojing/skincare-cabinet/products/nope", Token: "a"},
		{Name: "create", Method: "POST", Path: "/api/mojing/skincare-cabinet/products", Token: "a", Body: `{"brand":"A","productName":"水乳"}`},
		{Name: "create conflict", Method: "POST", Path: "/api/mojing/skincare-cabinet/products", Token: "a", Body: `{"brand":"dup","productName":"x"}`},
		{Name: "update needs version", Method: "PATCH", Path: "/api/mojing/skincare-cabinet/products/p-1", Token: "a", Body: `{"apiVersion":2,"productName":"新"}`},
		{Name: "update v2", Method: "PATCH", Path: "/api/mojing/skincare-cabinet/products/p-1", Token: "a", Body: `{"expectedVersion":1,"productName":"新"}`},
		{Name: "confirm", Method: "POST", Path: "/api/mojing/skincare-cabinet/products/p-1/confirm", Token: "a", Body: `{"usageStatus":"using"}`},
		{Name: "delete", Method: "DELETE", Path: "/api/mojing/skincare-cabinet/products/p-1", Token: "a"},
		{Name: "categories", Method: "GET", Path: "/api/mojing/skincare-cabinet/categories", Token: "a"},
		{Name: "today", Method: "GET", Path: "/api/mojing/skincare-cabinet/today?date=2026-11-13", Token: "a"},
		{Name: "today no plan", Method: "GET", Path: "/api/mojing/skincare-cabinet/today?date=2099-01-01", Token: "a"},
		{Name: "research", Method: "GET", Path: "/api/mojing/skincare-cabinet/research/task-1/product", Token: "a"},
		{Name: "research missing", Method: "GET", Path: "/api/mojing/skincare-cabinet/research/nope/product", Token: "a"},
	},
}

// skinVaultRoutes 向 UpstreamStub 注册护肤品柜（v1/v2）与护肤方案（v2）的模拟上游路由。
func skinVaultRoutes(mux *http.ServeMux) {
	sample := obj{
		"id": "p-1", "brand": "理肤泉", "product_name": "B5修复霜", "specifications": "40ml",
		"category": "修护", "usage_status": "using", "usage_status_source": "user_confirmed",
		"identity_status": "confirmed", "in_cabinet": true, "version": 1,
		"core_efficacy": []any{"修护"}, "core_ingredients": []any{"B5"},
		"commercial_image": "https://cdn.example/p1.jpg", "backup_quantity": 1,
	}
	// 产品列表（同时返回带分类的 p-1 与空分类的 p-2，覆盖 categories 归类边界）。
	mux.HandleFunc("GET /api/v2/cabinet/products", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("user_id") != UserA {
			writeJSON(w, 200, obj{"data": obj{"products": []any{}, "total": 0}})
			return
		}
		writeJSON(w, 200, obj{"data": obj{"products": []any{sample, obj{
			"id": "p-2", "brand": "无分类", "product_name": "X", "category": "", "in_cabinet": true, "version": 1,
		}}, "total": 2}})
	})
	mux.HandleFunc("GET /api/v2/cabinet/products/{id}", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("user_id") != UserA || r.PathValue("id") != "p-1" {
			writeJSON(w, 404, obj{"detail": "gone"})
			return
		}
		writeJSON(w, 200, obj{"product": sample})
	})
	// 创建产品：brand="dup" 模拟上游 409 PRODUCT_ALREADY_EXISTS 冲突响应。
	mux.HandleFunc("POST /api/cabinet/products", func(w http.ResponseWriter, r *http.Request) {
		var body obj
		_ = jsonDecode(r, &body)
		if body["brand"] == "dup" {
			writeJSON(w, 409, obj{"code": "PRODUCT_ALREADY_EXISTS"})
			return
		}
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("POST /api/v2/cabinet/products", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("PATCH /api/v2/cabinet/products/{id}", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("PATCH /api/cabinet/products/{id}", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("POST /api/cabinet/products/{id}/confirm", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("POST /api/v2/cabinet/products/{id}/confirm", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("DELETE /api/cabinet/products/{id}", func(w http.ResponseWriter, r *http.Request) {
		if r.PathValue("id") != "p-1" {
			writeJSON(w, 404, obj{"detail": "gone"})
			return
		}
		writeJSON(w, 200, obj{"ok": true})
	})
	mux.HandleFunc("POST /api/v2/cabinet/products:batch-get", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": obj{"products": []any{sample}}})
	})
	mux.HandleFunc("GET /api/v2/cabinet/tasks/{taskId}/product", func(w http.ResponseWriter, r *http.Request) {
		if r.PathValue("taskId") != "task-1" {
			writeJSON(w, 404, obj{"detail": "gone"})
			return
		}
		writeJSON(w, 200, obj{"data": sample})
	})
	mux.HandleFunc("POST /api/v2/cabinet/recognize", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": sample})
	})
	// 今日护肤方案：date=2099-01-01 返回空方案，其他日期返回包含早间步骤（引用 p-1）的方案。
	mux.HandleFunc("GET /v2/care-plans/active", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("date") == "2099-01-01" {
			writeJSON(w, 200, obj{"data": obj{"plan": obj{}, "generation": obj{"status": "idle"}}})
			return
		}
		writeJSON(w, 200, obj{"data": obj{
			"plan": obj{
				"diary_id": "d-1", "version": 2,
				"morning_steps": []any{obj{"cabinet_product_id": "p-1", "title": "洁面", "product_version_at_generation": 1}},
				"evening_steps": []any{},
			},
			"generation": obj{"status": "idle"},
		}})
	})
	mux.HandleFunc("GET /v2/care-plans/by-diary/{id}", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, obj{"data": obj{"plan": obj{}, "generation": obj{"status": "idle"}}})
	})
}

// jsonDecode 从 Stub 请求体中反序列化 JSON 并主动关闭 Body。
func jsonDecode(r *http.Request, v any) error {
	defer r.Body.Close()
	return json.NewDecoder(r.Body).Decode(v)
}
