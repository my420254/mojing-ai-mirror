// Package deepreport serves /api/mojing/deep-reports against the deep-research
// service, with signed media rewritten and optional skin-processor page
// fallback for incomplete historical reports.
package deepreport

import (
	"cmp"
	"context"
	"errors"
	"log/slog"
	"strings"

	"github.com/gin-gonic/gin"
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
	research *upstream.Client
	stable   *media.Stable
	pool     *pgxpool.Pool
	logger   *slog.Logger
}

func New(pool *pgxpool.Pool, research *upstream.Client, stable *media.Stable, logger *slog.Logger) *Handler {
	return &Handler{pool: pool, research: research, stable: stable, logger: logger}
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
	out, err := h.localList(ctx, userID, limit, offset)
	if err != nil {
		return nil, err
	}
	if out == nil {
		return &listModel{Reports: []*simple{}, Limit: limit, Offset: offset, Total: 0}, nil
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
		d, err := h.localDetail(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		if d == nil {
			return nil, httpx.NotFound(notFound)
		}
		return d, nil
	})
}

func (h *Handler) markRead(c *gin.Context) {
	var uri reportURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		mr, err := h.localMarkRead(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		if mr == nil {
			return nil, httpx.NotFound(notFound)
		}
		return mr, nil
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
		gc, err := h.localGrowth(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		if gc == nil {
			return nil, httpx.NotFound(notFound)
		}
		return gc, nil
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
		d, err := h.localDetail(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		if d == nil {
			return nil, httpx.NotFound(notFound)
		}
		reportID := d.ReportID
		newReportID, err := h.submitRegenerate(ctx, userID, reportID, gjson.Result{}, body.FocusTags)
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

func (h *Handler) post(ctx context.Context, req upstream.Request) (gjson.Result, error) {
	req.MapError = mapUpstreamError
	return h.research.Post(ctx, req)
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil {
		httpx.AppJSON(c, nil, httpx.Unavailable("DEEP_REPORT_STORE_UNAVAILABLE"))
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
