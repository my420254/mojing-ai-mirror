package skincarecabinet

import (
	"context"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

type todayModel struct {
	BusinessDate    string           `json:"businessDate"`
	Timezone        string           `json:"timezone"`
	PlanStatus      string           `json:"planStatus"`
	DiaryID         string           `json:"diaryId,omitempty"`
	PlanVersion     int              `json:"planVersion,omitempty"`
	DiaryStateLabel string           `json:"diaryStateLabel"`
	Morning         []*todayItem     `json:"morning"`
	Evening         []*todayItem     `json:"evening"`
	HasPlacement    bool             `json:"hasPlacement"`
	RequiresReview  bool             `json:"requiresReview"`
	Generation      map[string]any   `json:"generation"`
	Warnings        []map[string]any `json:"warnings,omitempty"`
}

type todayItem struct {
	StepID                     string   `json:"stepId"`
	StepOrder                  int      `json:"stepOrder"`
	StepTitle                  string   `json:"stepTitle"`
	Usage                      string   `json:"usage,omitempty"`
	Effect                     string   `json:"effect,omitempty"`
	FocusArea                  string   `json:"focusArea,omitempty"`
	CabinetProductID           string   `json:"cabinetProductId,omitempty"`
	ProductVersionAtGeneration int      `json:"productVersionAtGeneration,omitempty"`
	SelectionReason            string   `json:"selectionReason,omitempty"`
	Product                    *product `json:"product"`
	Availability               string   `json:"availability"`
	ChangeStatus               string   `json:"changeStatus"`
}

func (h *Handler) today(c *gin.Context) {
	var q struct {
		DiaryID string `form:"diaryId"`
		Date    string `form:"date"`
	}
	_ = c.ShouldBindQuery(&q)
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.diary == nil || !h.diary.Configured() {
			return nil, httpx.Business("SKIN_DIARY_BASE_URL_REQUIRED")
		}
		loc := h.loc
		if loc == nil {
			loc = time.Local
		}
		date := strings.TrimSpace(q.Date)
		if date == "" {
			date = time.Now().In(loc).Format("2006-01-02")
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
		ids := collectProductIDs(plan)
		products, warn := h.batchProducts(ctx, userID, ids)
		if warn {
			out.Warnings = append(out.Warnings, map[string]any{"code": "CABINET_UNAVAILABLE", "retryable": true})
		}
		out.Morning = projectSteps(upstream.Array(plan, "morning_steps", "morningSteps"), products, date, warn)
		out.Evening = projectSteps(upstream.Array(plan, "evening_steps", "eveningSteps"), products, date, warn)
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
		if id == "" {
			item.Availability = "general_step"
			out = append(out, item)
			continue
		}
		if vaultDown {
			item.Availability, item.ChangeStatus = "unknown", "unknown"
			out = append(out, item)
			continue
		}
		p := products[id]
		item.Product = p
		if p == nil {
			item.Availability = "missing"
			out = append(out, item)
			continue
		}
		item.Availability = productAvailability(p, businessDate)
		if item.ProductVersionAtGeneration > 0 && p.Version != item.ProductVersionAtGeneration {
			item.ChangeStatus = "changed"
		}
		out = append(out, item)
	}
	return out
}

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

func cmpOr(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

func cmpOrInt(vals ...int64) int64 {
	for _, v := range vals {
		if v != 0 {
			return v
		}
	}
	return 0
}

func itoa(n int) string { return strconv.Itoa(n) }
