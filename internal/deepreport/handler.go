// Package deepreport serves /api/mojing/deep-reports against the deep-research
// service, with signed media rewritten and optional skin-processor page
// fallback for incomplete historical reports.
package deepreport

import (
	"cmp"
	"context"
	"errors"
	"log/slog"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/go-resty/resty/v2"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

const notFound = "DEEP_REPORT_NOT_FOUND"

type Handler struct {
	research  *upstream.Client
	processor *upstream.Client
	stable    *media.Stable
	agent     *resty.Client
	pool      *pgxpool.Pool
	logger    *slog.Logger
}

func New(research, processor *upstream.Client, stable *media.Stable, agentBaseURL string, logger *slog.Logger) *Handler {
	var agent *resty.Client
	if base := strings.TrimRight(strings.TrimSpace(agentBaseURL), "/"); base != "" {
		agent = resty.New().SetBaseURL(base).SetTimeout(10*time.Minute).
			SetHeader("Accept", "text/event-stream").SetHeader("Content-Type", "application/json").
			SetResponseBodyLimit(1 << 20)
	}
	return &Handler{research: research, processor: processor, stable: stable, agent: agent, logger: logger}
}

func (h *Handler) WithInternalToken(token string) *Handler {
	if tok := strings.TrimSpace(token); tok != "" && h.agent != nil {
		h.agent.SetAuthToken(tok).SetHeader("X-Mojing-Internal-Token", tok)
	}
	return h
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/deep-reports", h.list)
	g.GET("/deep-reports/:report_id", h.detail)
	g.POST("/deep-reports/:report_id/read", h.markRead)
	g.GET("/deep-reports/:report_id/growth-chart", h.growth)
	g.POST("/deep-reports/:report_id/regenerate", h.regenerate)
}

type listQuery struct {
	Limit  int `form:"limit,default=20" binding:"min=1,max=100"`
	Offset int `form:"offset" binding:"min=0"`
}

type reportURI struct {
	ID string `uri:"report_id" binding:"notblank"`
}

type regenerateBody struct {
	FocusTags []string `json:"focusTags"`
}

func (h *Handler) list(c *gin.Context) {
	var q listQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		return h.listReports(ctx, userID, q.Limit, q.Offset)
	})
}

func (h *Handler) listReports(ctx context.Context, userID string, limit, offset int) (*listModel, error) {
	if h.pool != nil {
		out, ok, err := h.localList(ctx, userID, limit, offset)
		if err != nil {
			return nil, err
		}
		if !ok || out == nil {
			return &listModel{Reports: []*simple{}, Limit: limit, Offset: offset, Total: 0}, nil
		}
		return out, nil
	}
	if !h.research.Configured() {
		return &listModel{Reports: []*simple{}, Limit: limit, Offset: offset, Total: 0}, nil
	}
	doc, err := h.get(ctx, upstream.Request{
		Path:     "/api/deep-report/reports",
		Query:    url.Values{"user_id": {userID}, "limit": {strconv.Itoa(limit)}, "offset": {strconv.Itoa(offset)}},
		NotFound: notFound,
	})
	if err != nil {
		return nil, err
	}
	data := payload(doc, "data")
	items := upstream.Array(data, "reports", "list", "items")
	out := &listModel{Reports: make([]*simple, 0, len(items)), Limit: limit, Offset: offset}
	for _, item := range items {
		s := simpleFrom(item)
		urls := []string{s.SkinImageURL}
		h.stable.Rewrite(ctx, userID, urls)
		s.SkinImageURL = urls[0]
		out.Reports = append(out.Reports, s)
	}
	out.Total = intOf(data, "total", "count")
	if out.Total == 0 {
		out.Total = len(out.Reports)
	}
	return out, nil
}

func (h *Handler) detail(c *gin.Context) {
	var uri reportURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			d, ok, err := h.localDetail(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok || d == nil {
				return nil, httpx.NotFound(notFound)
			}
			return d, nil
		}
		if !h.research.Configured() {
			return nil, httpx.NotFound(notFound)
		}
		doc, err := h.get(ctx, upstream.Request{
			Path: "/api/deep-report/reports/{id}", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFound,
		})
		if err != nil {
			return nil, err
		}
		report := payload(doc, "data", "report")
		content := upstream.Text(report, "content", "report_markdown", "markdown_report")
		md, refs := projectMarkdown(content)
		page := pageDataOf(report, h.skinPage(ctx, userID, report), md != "")
		skinImg := upstream.Text(report, "skinImageUrl", "skin_image_url", "cover_url")
		if h.stable != nil && skinImg != "" {
			urls := []string{skinImg}
			h.stable.Rewrite(ctx, userID, urls)
			skinImg = urls[0]
		}
		if h.stable != nil {
			page, _ = h.stable.RewriteValue(ctx, userID, page).(map[string]any)
		}
		ensureOverviewSignalImage(page, skinImg)
		return &detail{
			ReportID: cmp.Or(upstream.Text(report, "reportId", "report_id", "task_id"), uri.ID),
			Summary:  upstream.Text(report, "summary", "result_summary"), Content: content,
			ReadStatus:  intOf(report, "readStatus", "read_status"),
			CreateTime:  upstream.Text(report, "createTime", "created_at", "updated_at"),
			HasOverview: md != "", MarkdownBody: md, References: refs, PageData: page, SkinImageURL: skinImg,
		}, nil
	})
}

func (h *Handler) markRead(c *gin.Context) {
	var uri reportURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			mr, ok, err := h.localMarkRead(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok || mr == nil {
				return nil, httpx.NotFound(notFound)
			}
			return mr, nil
		}
		if !h.research.Configured() {
			return nil, httpx.NotFound(notFound)
		}
		doc, err := h.post(ctx, upstream.Request{
			Path: "/api/deep-report/reports/{id}/read", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFound,
		})
		if err != nil {
			return nil, err
		}
		data := payload(doc, "data")
		return &markRead{
			ReportID:   cmp.Or(upstream.Text(data, "reportId", "report_id"), uri.ID),
			ReadStatus: intOf(data, "readStatus", "read_status"),
		}, nil
	})
}

func (h *Handler) growth(c *gin.Context) {
	var uri reportURI
	var q struct {
		Limit int `form:"limit,default=50" binding:"min=1,max=100"`
	}
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	_ = c.ShouldBindQuery(&q) // limit is currently unused by HotGo's chart shape
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			gc, ok, err := h.localGrowth(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok || gc == nil {
				return nil, httpx.NotFound(notFound)
			}
			return gc, nil
		}
		if !h.research.Configured() {
			return nil, httpx.NotFound(notFound)
		}
		doc, err := h.get(ctx, upstream.Request{
			Path: "/api/deep-report/reports/{id}", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFound,
		})
		if err != nil {
			return nil, err
		}
		report := payload(doc, "data", "report")
		day := intOf(report, "dayNumber", "day_number")
		if day <= 0 {
			day = 1
		}
		overview := upstream.Object(report, "pageData.overview", "overview", "overview_json")
		return &growthChart{
			Points: []*growthPoint{{
				ReportID:        cmp.Or(upstream.Text(report, "reportId", "report_id", "task_id"), uri.ID),
				CreateTime:      upstream.Text(report, "createTime", "created_at", "updated_at"),
				RadarDimensions: radarFromOverview(overview),
			}},
			DayNumber: day, IsFirstReport: day <= 1,
			FirstDeepReportTime: cmp.Or(upstream.Text(report, "firstReportTime", "first_report_time"), upstream.Text(report, "createTime", "created_at")),
		}, nil
	})
}

func (h *Handler) regenerate(c *gin.Context) {
	var uri reportURI
	var body regenerateBody
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	_ = c.ShouldBindJSON(&body)
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			d, ok, err := h.localDetail(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok || d == nil {
				return nil, httpx.NotFound(notFound)
			}
			newReportID, err := h.submitRegenerate(ctx, userID, d.ReportID, gjson.Result{}, body.FocusTags)
			if err != nil {
				return nil, err
			}
			return &regenerate{ReportID: cmp.Or(newReportID, d.ReportID), Status: "queued"}, nil
		}
		if !h.research.Configured() {
			return nil, httpx.NotFound(notFound)
		}
		doc, err := h.get(ctx, upstream.Request{
			Path: "/api/deep-report/reports/{id}", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFound,
		})
		if err != nil {
			return nil, err
		}
		report := payload(doc, "data", "report")
		reportID := cmp.Or(upstream.Text(report, "reportId", "report_id", "task_id"), uri.ID)
		newReportID, err := h.submitRegenerate(ctx, userID, reportID, report, body.FocusTags)
		if err != nil {
			return nil, err
		}
		return &regenerate{ReportID: cmp.Or(newReportID, reportID), Status: "queued"}, nil
	})
}

const dailyReportCap = 2

func (h *Handler) submitRegenerate(ctx context.Context, userID, _ string, report gjson.Result, focusTags []string) (string, error) {
	if h.research == nil || !h.research.Configured() {
		return "", httpx.Business("DEEP_RESEARCH_UNAVAILABLE")
	}
	sourceImg := upstream.Text(report, "skinImageUrl", "skin_image_url")
	if h.pool != nil {
		var todayCount int
		err := h.pool.QueryRow(ctx, `
			SELECT COUNT(*) FROM backend.deep_reports
			WHERE user_id = $1::uuid AND deleted = FALSE
			  AND (created_at AT TIME ZONE 'Asia/Shanghai')::date
			      = (NOW() AT TIME ZONE 'Asia/Shanghai')::date`, userID).Scan(&todayCount)
		if err != nil {
			return "", httpx.Business("深度报告查询失败，请稍后再试")
		}
		if todayCount >= dailyReportCap {
			return "", httpx.Business("今天的深度报告和一次重新生成都已经用过了，请打开已有报告。")
		}
		if sourceImg == "" {
			err := h.pool.QueryRow(ctx, `
				SELECT image_url FROM backend.skin_analyses
				WHERE user_id = $1::uuid AND deleted = FALSE AND image_url <> ''
				ORDER BY created_at DESC LIMIT 1`, userID).Scan(&sourceImg)
			if err != nil && !errors.Is(err, pgx.ErrNoRows) {
				return "", httpx.Business("测肤记录查询失败，请稍后再试")
			}
		}
		if strings.TrimSpace(sourceImg) == "" {
			return "", httpx.Business("请先拍一张清晰的正面自拍，再重新生成深度报告。")
		}
	}
	topic := "综合肤质与屏障修护"
	if len(focusTags) > 0 {
		topic = "重点关注：" + strings.Join(focusTags, "、")
	}
	doc, err := h.post(ctx, upstream.Request{
		Path: "/api/deep-report/generate",
		Body: map[string]any{
			"user_id":    userID,
			"topic":      topic,
			"image_url":  sourceImg,
			"focus_tags": focusTags,
		},
	})
	if err != nil {
		return "", err
	}
	newID := strings.TrimSpace(upstream.Text(doc, "report_id", "reportId", "data.reportId", "data.report_id"))
	if newID == "" {
		return "", httpx.Business("深度报告生成失败，请稍后重试")
	}
	return newID, nil
}

func (h *Handler) skinPage(ctx context.Context, userID string, report gjson.Result) gjson.Result {
	if h.processor == nil || !h.processor.Configured() {
		return gjson.Result{}
	}
	track := upstream.Object(report, "pageData.track", "track", "track_json")
	taskID := upstream.Text(track, "image_analysis_task_id", "imageAnalysisTaskId")
	if taskID == "" {
		return gjson.Result{}
	}
	doc, err := h.processor.Get(ctx, upstream.Request{
		Path:       "/skin-analysis/service-contents/by-task/{task_id}",
		PathParams: map[string]string{"task_id": taskID},
		Query:      url.Values{"user_id": {userID}}, NotFound: "SKIN_ANALYSIS_NOT_FOUND",
	})
	if err != nil {
		return gjson.Result{}
	}
	items := upstream.Array(doc, "service_contents", "contents")
	if len(items) == 0 {
		return gjson.Result{}
	}
	r := items[0]
	p := upstream.Doc(r.Get("formatted_content_json"))
	if !p.IsObject() {
		p = upstream.Doc(r.Get("content_json"))
	}
	if p.IsArray() {
		for _, item := range p.Array() {
			if item.IsObject() {
				p = item
				break
			}
		}
	}
	return p
}

func (h *Handler) get(ctx context.Context, req upstream.Request) (gjson.Result, error) {
	req.MapError = mapUpstreamError
	return h.research.Get(ctx, req)
}

func (h *Handler) post(ctx context.Context, req upstream.Request) (gjson.Result, error) {
	req.MapError = mapUpstreamError
	return h.research.Post(ctx, req)
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil && !h.research.Configured() {
		httpx.AppJSON(c, nil, h.research.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
