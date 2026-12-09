// Package deepreport serves /api/mojing/deep-reports from backend.deep_reports,
// rewrites signed media URLs, and submits regeneration tasks to deep-research.
package deepreport

import (
	"cmp"
	"context"
	"errors"
	"io"
	"log/slog"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

const (
	notFound       = "DEEP_REPORT_NOT_FOUND"
	dailyReportCap = 2
)

var (
	shanghaiZone       = time.FixedZone("Asia/Shanghai", 8*3600)
	reSummaryHeading   = regexp.MustCompile(`#{1,6}\s*`)
	reSummaryFootnote  = regexp.MustCompile(`\[\^\d+\]`)
	reSummaryTableHead = regexp.MustCompile(`\|\s*信号名称\s*\|\s*分布区域\s*\|\s*核心机制\s*\|`)
	reSummaryTableSep  = regexp.MustCompile(`\|[-:\s|]+\|`)
	reSummarySpaces    = regexp.MustCompile(`\s+`)
)

type Handler struct {
	research *upstream.Client
	stable   *media.Stable
	pool     *pgxpool.Pool
	logger   *slog.Logger
}

func New(pool *pgxpool.Pool, research *upstream.Client, stable *media.Stable, logger *slog.Logger) *Handler {
	return &Handler{pool: pool, research: research, stable: stable, logger: logger}
}

func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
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
	var total int
	if err := h.pool.QueryRow(ctx, `
		SELECT count(*) FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false`, userID).Scan(&total); err != nil {
		return nil, err
	}
	if total == 0 {
		return &listModel{Reports: []*simple{}, Limit: limit, Offset: offset, Total: 0}, nil
	}
	rows, err := h.pool.Query(ctx, `
		SELECT report_id, payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at DESC
		LIMIT $2 OFFSET $3`, userID, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := &listModel{Reports: make([]*simple, 0, limit), Limit: limit, Offset: offset, Total: total}
	for rows.Next() {
		var reportID, payloadText, createdAtShanghai string
		if err := rows.Scan(&reportID, &payloadText, &createdAtShanghai); err != nil {
			return nil, err
		}
		s := normalizeLocalSimpleReport(reportID, payloadText, createdAtShanghai)
		if h.stable != nil && s.SkinImageURL != "" {
			urls := []string{s.SkinImageURL}
			h.stable.Rewrite(ctx, userID, urls)
			s.SkinImageURL = urls[0]
		}
		out.Reports = append(out.Reports, s)
	}
	return out, rows.Err()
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
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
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
	if err := c.ShouldBindJSON(&body); err != nil && !errors.Is(err, io.EOF) {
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
		reportID := d.ReportID
		newReportID, err := h.submitRegenerate(ctx, userID, reportID, gjson.Result{}, body.FocusTags)
		if err != nil {
			return nil, err
		}
		return &regenerate{ReportID: cmp.Or(newReportID, reportID), Status: "queued"}, nil
	})
}

func (h *Handler) localDetail(ctx context.Context, userID, reportID string) (*detail, error) {
	var payloadText, contentMD, summary, createdAt string
	var readStatus int
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text, content_markdown, summary, read_status, to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false AND (report_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`, userID, reportID).Scan(&payloadText, &contentMD, &summary, &readStatus, &createdAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	report := gjson.Parse(payloadText)
	content := cmp.Or(upstream.Text(report, "content", "report_markdown", "markdown_report"), contentMD)
	md, refs := projectMarkdown(content)
	page := pageDataOf(report, gjson.Result{}, md != "")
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
	rawSummary := cmp.Or(upstream.Text(report, "summary", "result_summary"), summary)
	return &detail{
		ReportID:     cmp.Or(upstream.Text(report, "reportId", "report_id", "task_id"), reportID),
		Summary:      cleanLocalReportSummary(rawSummary, report, simpleFrom(report).SignalNames),
		Content:      content,
		ReadStatus:   readStatus,
		CreateTime:   cmp.Or(upstream.Text(report, "createTime", "created_at", "updated_at"), createdAt),
		HasOverview:  md != "",
		MarkdownBody: md,
		References:   refs,
		PageData:     page,
		SkinImageURL: skinImg,
	}, nil
}

func (h *Handler) localMarkRead(ctx context.Context, userID, reportID string) (*markRead, error) {
	tag, err := h.pool.Exec(ctx, `
		UPDATE backend.deep_reports
		SET read_status = 1,
		    payload_json = jsonb_set(payload_json, '{readStatus}', '1'::jsonb, true),
		    updated_at = NOW()
		WHERE user_id = $1::uuid AND deleted = false AND (report_id = $2 OR task_id = $2)`, userID, reportID)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		return nil, nil
	}
	return &markRead{ReportID: reportID, ReadStatus: 1}, nil
}

func (h *Handler) localGrowth(ctx context.Context, userID, reportID string) (*growthChart, error) {
	rows, err := h.pool.Query(ctx, `
		SELECT report_id, COALESCE(task_id, ''), payload_json::text, created_at,
		       to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at ASC`, userID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var points []*growthPoint
	var times []time.Time
	selected := -1
	for rows.Next() {
		var rid, taskID, payloadText, createdAt string
		var createdTS time.Time
		if err := rows.Scan(&rid, &taskID, &payloadText, &createdTS, &createdAt); err != nil {
			return nil, err
		}
		report := gjson.Parse(payloadText)
		overview := report.Get("pageData.overview")
		if !overview.Exists() {
			overview = report.Get("overview")
		}
		if !overview.Exists() {
			overview = report.Get("overview_json")
		}
		if reportID != "" && (rid == reportID || taskID == reportID) {
			selected = len(points)
		}
		points = append(points, &growthPoint{
			ReportID:        cmp.Or(upstream.Text(report, "reportId", "report_id", "task_id"), rid),
			CreateTime:      cmp.Or(upstream.Text(report, "createTime", "created_at", "updated_at"), createdAt),
			RadarDimensions: radarFromOverview(overview),
		})
		times = append(times, createdTS)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(points) == 0 {
		return nil, nil
	}
	if selected < 0 {
		selected = len(points) - 1
	}
	points = points[:selected+1]
	firstTime := times[0].UTC().Format("2006-01-02T15:04:05.000000Z")
	day := int(times[selected].Sub(times[0]).Hours() / 24)
	return &growthChart{
		Points:              points,
		DayNumber:           day,
		IsFirstReport:       selected == 0,
		FirstDeepReportTime: firstTime,
	}, nil
}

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
	doc, err := h.research.Post(ctx, upstream.Request{
		Path:     "/api/deep-report/generate",
		MapError: mapUpstreamError,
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

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil {
		httpx.AppJSON(c, nil, httpx.Unavailable("DEEP_REPORT_STORE_UNAVAILABLE"))
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}

func formatLocalReportCreateTime(rawCreateTime, dbCreatedAtShanghai string) string {
	raw := strings.TrimSpace(rawCreateTime)
	for _, layout := range []string{time.RFC3339Nano, time.RFC3339, "2006-01-02 15:04:05"} {
		if layout == "2006-01-02 15:04:05" {
			if t, err := time.ParseInLocation(layout, raw, shanghaiZone); err == nil {
				return t.Format("2006-01-02 15:04:05")
			}
			continue
		}
		if t, err := time.Parse(layout, raw); err == nil {
			return t.In(shanghaiZone).Format("2006-01-02 15:04:05")
		}
	}
	if strings.TrimSpace(dbCreatedAtShanghai) != "" {
		return strings.TrimSpace(dbCreatedAtShanghai)
	}
	return raw
}

func cleanLocalReportSummary(rawSummary string, doc gjson.Result, sigNames []string) string {
	raw := strings.TrimSpace(rawSummary)
	hasMarkdownNoise := strings.Contains(raw, "#") || strings.Contains(raw, "|") || strings.Contains(raw, "[^")
	if !hasMarkdownNoise && raw != "" {
		return raw
	}
	intro := strings.TrimSpace(doc.Get("overview_json.introText").String())
	if intro == "" {
		intro = strings.TrimSpace(doc.Get("pageData.overview.introText").String())
	}
	filteredSigs := make([]string, 0, 3)
	for _, name := range sigNames {
		n := strings.TrimSpace(name)
		if n == "" || n == "大美女" || n == "大帅哥" {
			continue
		}
		filteredSigs = append(filteredSigs, n)
		if len(filteredSigs) >= 3 {
			break
		}
	}
	if intro != "" {
		if len(filteredSigs) > 0 {
			return intro + " 重点关注：" + strings.Join(filteredSigs, "、")
		}
		return intro
	}
	cleaned := reSummaryFootnote.ReplaceAllString(raw, "")
	cleaned = reSummaryTableHead.ReplaceAllString(cleaned, " ")
	cleaned = reSummaryTableSep.ReplaceAllString(cleaned, " ")
	cleaned = reSummaryHeading.ReplaceAllString(cleaned, "")
	cleaned = strings.ReplaceAll(cleaned, "|", " ")
	cleaned = strings.NewReplacer("**", "", "__", "", "`", "").Replace(cleaned)
	cleaned = strings.TrimSpace(reSummarySpaces.ReplaceAllString(cleaned, " "))
	if cleaned == "" {
		return "已完成五维肤质评估、成因解析与分阶护理方案。"
	}
	if utf8.RuneCountInString(cleaned) > 80 {
		runes := []rune(cleaned)
		return string(runes[:80]) + "…"
	}
	return cleaned
}

func normalizeLocalSimpleReport(reportID, payloadText, dbCreatedAtShanghai string) *simple {
	doc := gjson.Parse(payloadText)
	s := simpleFrom(doc)
	s.ReportID = cmp.Or(s.ReportID, reportID)
	s.CreateTime = formatLocalReportCreateTime(s.CreateTime, dbCreatedAtShanghai)
	s.Summary = cleanLocalReportSummary(s.Summary, doc, s.SignalNames)
	return s
}
