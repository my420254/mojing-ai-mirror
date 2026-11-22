package skincarecabinet

import (
	"context"
	"encoding/json"
	"errors"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

// todayModel 是「今日护肤方案」（GET /api/mojing/skincare-cabinet/today）的聚合视图模型。
// 通过编排 skin_diary 的早晚护理步骤与 skin_vault 的实时柜内产品状态，判断每步产品是否可用或已过期/已变更。
type todayModel struct {
	BusinessDate    string           `json:"businessDate"`          // 业务日期（YYYY-MM-DD，按服务器/用户配置时区生成）
	Timezone        string           `json:"timezone"`              // 当前使用的时区名称（如 Asia/Shanghai）
	PlanStatus      string           `json:"planStatus"`            // 方案状态：no_plan / legacy_unlinked / ready
	DiaryID         string           `json:"diaryId,omitempty"`     // 关联的肌肤日记 ID
	PlanVersion     int              `json:"planVersion,omitempty"` // 方案版本号
	DiaryStateLabel string           `json:"diaryStateLabel"`       // 预留的日记状态文案字段
	Morning         []*todayItem     `json:"morning"`               // 早间护肤步骤列表（保底为空切片 []）
	Evening         []*todayItem     `json:"evening"`               // 晚间护肤步骤列表（保底为空切片 []）
	HasPlacement    bool             `json:"hasPlacement"`          // 是否存在绑定了柜内产品的步骤
	RequiresReview  bool             `json:"requiresReview"`        // 是否需要前端弹窗提醒用户复核（产品信息变动/未确认/未入柜）
	Generation      map[string]any   `json:"generation"`            // 方案生成任务状态对象（如 idle/running/failed）
	Warnings        []map[string]any `json:"warnings,omitempty"`    // 降级告警列表（例如 skin_vault 不可用时附加 CABINET_UNAVAILABLE）
}

// todayItem 描述今日早/晚护肤方案中的单个步骤及其绑定产品的实时可用性状态。
type todayItem struct {
	StepID                     string   `json:"stepId"`                               // 步骤 ID（缺省兜底为 step-1, step-2...）
	StepOrder                  int      `json:"stepOrder"`                            // 步骤排序序号（从 1 开始）
	StepTitle                  string   `json:"stepTitle"`                            // 步骤标题（如“温和洁面”）
	Usage                      string   `json:"usage,omitempty"`                      // 用法用量说明
	Effect                     string   `json:"effect,omitempty"`                     // 预期功效
	FocusArea                  string   `json:"focusArea,omitempty"`                  // 重点涂抹区域
	CabinetProductID           string   `json:"cabinetProductId,omitempty"`           // 关联的护肤柜产品 ID（为空表示通用护理步骤）
	ProductVersionAtGeneration int      `json:"productVersionAtGeneration,omitempty"` // 生成该方案时的产品快照版本号
	SelectionReason            string   `json:"selectionReason,omitempty"`            // AI 选品理由
	Product                    *product `json:"product"`                              // 实时反查的护肤柜产品对象（降级或缺失时为 nil）
	Availability               string   `json:"availability"`                         // 产品可用性：general_step / unknown / missing / not_recorded / unconfirmed / paused / finished / unopened / expired / available
	ChangeStatus               string   `json:"changeStatus"`                         // 版本变更状态：unchanged / changed / unknown
}

// today 处理 GET /api/mojing/skincare-cabinet/today 请求。
// 跨服务编排流程：
//  1. 优先按 query.diaryId 查询指定日记的护理方案（/v2/care-plans/by-diary/{id}），
//     否则按业务日期查询当前生效方案（/v2/care-plans/active）；
//  2. 从早晚步骤中提取去重后的 cabinetProductId 集合；
//  3. 批量调用 skin_vault 的 :batch-get 接口反查产品详情；若 skin_vault 失败，不阻断主流程，
//     而是优雅降级（记录 CABINET_UNAVAILABLE 警告并将绑定步骤标为 unknown）；
//  4. 计算每个步骤的 Availability（含开封过期比对）与 ChangeStatus（版本漂移检测），汇总 RequiresReview。
func (h *Handler) today(c *gin.Context) {
	var q struct {
		DiaryID string `form:"diaryId"`
		Date    string `form:"date"`
	}
	_ = c.ShouldBindQuery(&q)
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		loc := h.loc
		if loc == nil {
			loc = time.Local
		}
		date := strings.TrimSpace(q.Date)
		if date == "" {
			date = time.Now().In(loc).Format("2006-01-02")
		}
		if h.pool != nil {
			return h.localToday(ctx, userID, strings.TrimSpace(q.DiaryID), date, loc)
		}
		if h.diary == nil || !h.diary.Configured() {
			return nil, httpx.Business("SKIN_DIARY_BASE_URL_REQUIRED")
		}
		var (
			doc gjson.Result
			err error
		)
		if id := strings.TrimSpace(q.DiaryID); id != "" {
			doc, err = h.diary.Get(ctx, upstream.Request{
				Path: "/v2/care-plans/by-diary/{id}", PathParams: map[string]string{"id": id},
				Query: url.Values{"user_id": {userID}}, NotFound: "SKIN_DIARY_PLAN_NOT_FOUND",
			})
		} else {
			doc, err = h.diary.Get(ctx, upstream.Request{
				Path:  "/v2/care-plans/active",
				Query: url.Values{"user_id": {userID}, "date": {date}}, NotFound: "SKIN_DIARY_PLAN_NOT_FOUND",
			})
		}
		if err != nil {
			return nil, err
		}
		data := doc.Get("data")
		if !data.IsObject() {
			data = doc
		}
		plan := upstream.Object(data, "plan")
		out := &todayModel{
			BusinessDate: date, Timezone: loc.String(),
			Morning: []*todayItem{}, Evening: []*todayItem{},
			Generation: generationOf(data),
		}
		// 若尚未生成护理方案，直接返回 planStatus="no_plan" 与当前 generation 状态。
		if !plan.Exists() || len(plan.Map()) == 0 {
			out.PlanStatus = "no_plan"
			return out, nil
		}
		out.DiaryID = upstream.Text(plan, "diary_id", "diaryId", "id")
		out.PlanVersion = int(plan.Get("version").Int())
		if link := upstream.Text(data, "link_status", "linkStatus"); link == "legacy_unlinked" {
			out.PlanStatus = "legacy_unlinked"
		} else {
			out.PlanStatus = "ready"
		}
		// 收集并去重步骤中引用的柜内产品 ID，批量向 skin_vault 一次拉取（避免 N+1 查询）。
		ids := collectProductIDs(plan)
		products, warn := h.batchProducts(ctx, userID, ids)
		if warn {
			// skin_vault 异常时走柔性降级：仍返回护理步骤文案，通过 warnings 提示前端可重试。
			out.Warnings = append(out.Warnings, map[string]any{"code": "CABINET_UNAVAILABLE", "retryable": true})
		}
		out.Morning = projectSteps(upstream.Array(plan, "morning_steps", "morningSteps"), products, date, warn)
		out.Evening = projectSteps(upstream.Array(plan, "evening_steps", "eveningSteps"), products, date, warn)
		// 汇总整套方案的置入标识与是否需要用户复核标志。
		for _, step := range append(out.Morning, out.Evening...) {
			if step.CabinetProductID != "" {
				out.HasPlacement = true
			}
			if step.ChangeStatus == "changed" || step.Availability == "unconfirmed" || step.Availability == "not_recorded" {
				out.RequiresReview = true
			}
		}
		return out, nil
	})
}

// localToday builds today's cabinet plan from backend.skin_diaries and local products.
// A connected pool does not call the skin-diary or skin-vault HTTP APIs.
func (h *Handler) localToday(ctx context.Context, userID, diaryID, date string, loc *time.Location) (*todayModel, error) {
	var diaryKey, payloadText, morningText, eveningText string
	err := h.pool.QueryRow(ctx, `
		SELECT diary_id,
		       COALESCE(payload_json::text, '{}'),
		       COALESCE(morning_routine_json::text, '[]'),
		       COALESCE(evening_routine_json::text, '[]')
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false
		  AND (
		    ($2 <> '' AND diary_id = $2)
		    OR ($2 = '' AND left(diary_date::text, 10) = $3)
		  )
		ORDER BY created_at DESC
		LIMIT 1`, userID, diaryID, date).Scan(&diaryKey, &payloadText, &morningText, &eveningText)
	if errors.Is(err, pgx.ErrNoRows) {
		return &todayModel{
			BusinessDate: date, Timezone: loc.String(), PlanStatus: "no_plan",
			Morning: []*todayItem{}, Evening: []*todayItem{},
			Generation: map[string]any{"status": "idle", "taskId": nil, "errorCode": nil, "retryable": false},
		}, nil
	}
	if err != nil {
		return nil, err
	}
	payload := gjson.Parse(payloadText)
	morning := storedSteps(payload, morningText, "morningSteps", "morning_steps")
	evening := storedSteps(payload, eveningText, "eveningSteps", "evening_steps")
	products, err := h.localProductsForSteps(ctx, userID, morning, evening)
	if err != nil {
		return nil, err
	}
	out := &todayModel{
		BusinessDate: date, Timezone: loc.String(), PlanStatus: "ready",
		DiaryID: diaryKey, PlanVersion: 1,
		DiaryStateLabel: upstream.Text(payload, "stateLabel", "state_label"),
		Morning:         projectSteps(morning, products, date, false),
		Evening:         projectSteps(evening, products, date, false),
		Generation:      map[string]any{"status": "idle", "taskId": nil, "errorCode": nil, "retryable": false},
	}
	for _, step := range append(out.Morning, out.Evening...) {
		if step.CabinetProductID != "" {
			out.HasPlacement = true
		}
		if step.ChangeStatus == "changed" || step.Availability == "unconfirmed" || step.Availability == "not_recorded" {
			out.RequiresReview = true
		}
	}
	return out, nil
}

func storedSteps(payload gjson.Result, routine string, keys ...string) []gjson.Result {
	for _, key := range keys {
		if arr := payload.Get(key); arr.IsArray() && len(arr.Array()) > 0 {
			return normalizeStoredSteps(arr.Array())
		}
	}
	parsed := gjson.Parse(routine)
	if parsed.IsArray() && len(parsed.Array()) > 0 {
		return normalizeStoredSteps(parsed.Array())
	}
	return nil
}

func normalizeStoredSteps(steps []gjson.Result) []gjson.Result {
	items := make([]map[string]any, 0, len(steps))
	for _, step := range steps {
		items = append(items, map[string]any{
			"title":                      upstream.Text(step, "title", "stepTitle", "step_title"),
			"usage":                      upstream.Text(step, "usage", "desc"),
			"effect":                     upstream.Text(step, "effect"),
			"focusArea":                  upstream.Text(step, "focusArea", "focus_area"),
			"cabinetProductId":           upstream.Text(step, "cabinetProductId", "cabinet_product_id"),
			"productVersionAtGeneration": cmpOrInt(step.Get("productVersionAtGeneration").Int(), step.Get("product_version_at_generation").Int()),
			"selectionReason":            upstream.Text(step, "selectionReason", "selection_reason"),
		})
	}
	raw, err := json.Marshal(items)
	if err != nil {
		return nil
	}
	return gjson.ParseBytes(raw).Array()
}

func (h *Handler) localProductsForSteps(ctx context.Context, userID string, groups ...[]gjson.Result) (map[string]*product, error) {
	out := map[string]*product{}
	seen := map[string]struct{}{}
	for _, steps := range groups {
		for _, step := range steps {
			id := upstream.Text(step, "cabinetProductId", "cabinet_product_id")
			if id == "" {
				continue
			}
			if _, ok := seen[id]; ok {
				continue
			}
			seen[id] = struct{}{}
			p, ok, err := h.localGet(ctx, userID, id)
			if err != nil {
				return nil, err
			}
			if ok && p != nil && p.ID != "" {
				out[p.ID] = p
			}
		}
	}
	return out, nil
}

// generationOf 提取方案生成状态对象，缺失时返回标准默认空闲态。
func generationOf(data gjson.Result) map[string]any {
	g := upstream.Object(data, "generation")
	if !g.Exists() {
		return map[string]any{"status": "idle", "taskId": nil, "errorCode": nil, "retryable": false}
	}
	if m, ok := g.Value().(map[string]any); ok {
		return m
	}
	return map[string]any{"status": "idle", "taskId": nil, "errorCode": nil, "retryable": false}
}

// collectProductIDs 遍历早晚步骤提取去重后的 cabinetProductId 切片，保持出现顺序。
func collectProductIDs(plan gjson.Result) []string {
	seen := map[string]struct{}{}
	var ids []string
	for _, key := range []string{"morning_steps", "morningSteps", "evening_steps", "eveningSteps"} {
		for _, step := range plan.Get(key).Array() {
			id := upstream.Text(step, "cabinet_product_id", "cabinetProductId")
			if id == "" {
				continue
			}
			if _, ok := seen[id]; ok {
				continue
			}
			seen[id] = struct{}{}
			ids = append(ids, id)
		}
	}
	return ids
}

// batchProducts 调用 skin_vault 批量获取接口（:batch-get）并按产品 ID 建索引。
// 第二个返回值 bool 表示是否发生下游异常（true 时触发调用方的优雅降级逻辑）。
func (h *Handler) batchProducts(ctx context.Context, userID string, ids []string) (map[string]*product, bool) {
	out := map[string]*product{}
	if len(ids) == 0 {
		return out, false
	}
	anyIDs := make([]any, 0, len(ids))
	for _, id := range ids {
		anyIDs = append(anyIDs, id)
	}
	doc, err := h.call(ctx, "POST", upstream.Request{
		Path:     "/api/v2/cabinet/products:batch-get",
		Body:     map[string]any{"user_id": userID, "product_ids": anyIDs},
		NotFound: notFoundProduct,
	})
	if err != nil {
		return out, true
	}
	data := doc.Get("data")
	if !data.IsObject() {
		data = doc
	}
	for _, item := range upstream.Array(data, "products") {
		if p := productOf(item); p != nil && p.ID != "" {
			out[p.ID] = p
		}
	}
	return out, false
}

// projectSteps 将原始护理步骤投影为前端 todayItem 列表，并结合批量查询的产品字典计算实时状态。
func projectSteps(steps []gjson.Result, products map[string]*product, businessDate string, vaultDown bool) []*todayItem {
	out := make([]*todayItem, 0, len(steps))
	for i, step := range steps {
		id := upstream.Text(step, "cabinet_product_id", "cabinetProductId")
		item := &todayItem{
			StepID:                     cmpOr(upstream.Text(step, "step_id", "stepId"), "step-"+itoa(i+1)),
			StepOrder:                  int(cmpOrInt(step.Get("step_order").Int(), step.Get("stepOrder").Int(), int64(i+1))),
			StepTitle:                  upstream.Text(step, "title", "step_title", "stepTitle"),
			Usage:                      upstream.Text(step, "usage"),
			Effect:                     upstream.Text(step, "effect"),
			FocusArea:                  upstream.Text(step, "focus_area", "focusArea"),
			CabinetProductID:           id,
			ProductVersionAtGeneration: int(cmpOrInt(step.Get("product_version_at_generation").Int(), step.Get("productVersionAtGeneration").Int())),
			SelectionReason:            upstream.Text(step, "selection_reason", "selectionReason"),
			ChangeStatus:               "unchanged",
		}
		// 1. 未关联柜内产品的通用护理步骤（如“防晒/温水洗脸”）。
		if id == "" {
			item.Availability = "general_step"
			out = append(out, item)
			continue
		}
		// 2. 护肤柜服务不可用时的降级分支。
		if vaultDown {
			item.Availability, item.ChangeStatus = "unknown", "unknown"
			out = append(out, item)
			continue
		}
		// 3. 产品已被删除或未在批量结果中返回。
		p := products[id]
		item.Product = p
		if p == nil {
			item.Availability = "missing"
			out = append(out, item)
			continue
		}
		// 4. 计算可用性状态，并比对方案生成时的产品版本快照是否已发生变更。
		item.Availability = productAvailability(p, businessDate)
		if item.ProductVersionAtGeneration > 0 && p.Version != item.ProductVersionAtGeneration {
			item.ChangeStatus = "changed"
		}
		out = append(out, item)
	}
	return out
}

// productAvailability 根据产品入柜状态、确认状态、使用状态及有效期评估今日可用性：
//   - 未入柜 -> not_recorded；
//   - 身份或使用状态未经过用户确认 -> unconfirmed；
//   - paused / finished / unopened -> 原样透出；
//   - using -> 优先比对开封保质期（OpenedExpiry），缺省比对包装有效期（ExpirationDate），
//     若日期前缀（YYYY-MM-DD）严格早于 businessDate 则判定为 expired，否则返回 available。
func productAvailability(p *product, businessDate string) string {
	if !p.InCabinet {
		return "not_recorded"
	}
	if p.IdentityStatus != "confirmed" || p.UsageStatusSource != "user_confirmed" {
		return "unconfirmed"
	}
	switch p.UsageStatus {
	case "paused", "finished", "unopened":
		return p.UsageStatus
	case "using":
		exp := p.OpenedExpiry
		if exp == "" {
			exp = p.ExpirationDate
		}
		if len(exp) >= 10 && exp[:10] < businessDate {
			return "expired"
		}
		return "available"
	}
	return "unconfirmed"
}

// cmpOr 返回第一个非空字符串（兼容辅助函数）。
func cmpOr(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// cmpOrInt 返回参数列表中第一个非零 int64 值，全部为零时返回 0。
func cmpOrInt(vals ...int64) int64 {
	for _, v := range vals {
		if v != 0 {
			return v
		}
	}
	return 0
}

// itoa 将整数格式化为十进制字符串。
func itoa(n int) string { return strconv.Itoa(n) }
