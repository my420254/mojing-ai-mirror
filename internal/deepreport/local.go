package deepreport

import (
	"cmp"
	"context"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"
)

// WithStore attaches a local PostgreSQL pool. Once attached, report reads use
// backend.deep_reports only.
func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

func (h *Handler) localList(ctx context.Context, userID string, limit, offset int) (*listModel, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var total int
	if err := h.pool.QueryRow(ctx, `
		SELECT count(*) FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false`, userID).Scan(&total); err != nil {
		return nil, false, err
	}
	if total == 0 {
		return &listModel{Reports: []*simple{}, Limit: limit, Offset: offset, Total: 0}, true, nil
	}
	rows, err := h.pool.Query(ctx, `
		SELECT report_id, payload_json::text
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at DESC
		LIMIT $2 OFFSET $3`, userID, limit, offset)
	if err != nil {
		return nil, false, err
	}
	defer rows.Close()

	out := &listModel{Reports: make([]*simple, 0, limit), Limit: limit, Offset: offset, Total: total}
	for rows.Next() {
		var reportID, payloadText string
		if err := rows.Scan(&reportID, &payloadText); err != nil {
			return nil, false, err
		}
		s := simpleFrom(gjson.Parse(payloadText))
		s.ReportID = cmp.Or(s.ReportID, reportID)
		if h.stable != nil && s.SkinImageURL != "" {
			urls := []string{s.SkinImageURL}
			h.stable.Rewrite(ctx, userID, urls)
			s.SkinImageURL = urls[0]
		}
		out.Reports = append(out.Reports, s)
	}
	return out, true, rows.Err()
}

func (h *Handler) localDetail(ctx context.Context, userID, reportID string) (*detail, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText, contentMD, summary, createdAt string
	var readStatus int
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text, content_markdown, summary, read_status, to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false AND (report_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`, userID, reportID).Scan(&payloadText, &contentMD, &summary, &readStatus, &createdAt)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	report := gjson.Parse(payloadText)
	content := cmp.Or(upstreamText(report, "content", "report_markdown", "markdown_report"), contentMD)
	md, refs := projectMarkdown(content)
	page := pageDataOf(report, gjson.Result{}, md != "")
	skinImg := upstreamText(report, "skinImageUrl", "skin_image_url", "cover_url")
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
		ReportID:     cmp.Or(upstreamText(report, "reportId", "report_id", "task_id"), reportID),
		Summary:      cmp.Or(upstreamText(report, "summary", "result_summary"), summary),
		Content:      content,
		ReadStatus:   readStatus,
		CreateTime:   cmp.Or(upstreamText(report, "createTime", "created_at", "updated_at"), createdAt),
		HasOverview:  md != "",
		MarkdownBody: md,
		References:   refs,
		PageData:     page,
		SkinImageURL: skinImg,
	}, true, nil
}

func (h *Handler) localMarkRead(ctx context.Context, userID, reportID string) (*markRead, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	tag, err := h.pool.Exec(ctx, `
		UPDATE backend.deep_reports
		SET read_status = 1,
		    payload_json = jsonb_set(payload_json, '{readStatus}', '1'::jsonb, true),
		    updated_at = NOW()
		WHERE user_id = $1::uuid AND deleted = false AND (report_id = $2 OR task_id = $2)`, userID, reportID)
	if err != nil {
		return nil, false, err
	}
	if tag.RowsAffected() == 0 {
		return nil, false, nil
	}
	return &markRead{ReportID: reportID, ReadStatus: 1}, true, nil
}

func (h *Handler) localGrowth(ctx context.Context, userID, reportID string) (*growthChart, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	rows, err := h.pool.Query(ctx, `
		SELECT report_id, COALESCE(task_id, ''), payload_json::text, created_at,
		       to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
		FROM backend.deep_reports
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at ASC`, userID)
	if err != nil {
		return nil, false, err
	}
	defer rows.Close()

	var points []*growthPoint
	var times []time.Time
	selected := -1
	for rows.Next() {
		var rid, taskID, payloadText, createdAt string
		var createdTS time.Time
		if err := rows.Scan(&rid, &taskID, &payloadText, &createdTS, &createdAt); err != nil {
			return nil, false, err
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
			ReportID:        cmp.Or(upstreamText(report, "reportId", "report_id", "task_id"), rid),
			CreateTime:      cmp.Or(upstreamText(report, "createTime", "created_at", "updated_at"), createdAt),
			RadarDimensions: radarFromOverview(overview),
		})
		times = append(times, createdTS)
	}
	if err := rows.Err(); err != nil {
		return nil, false, err
	}
	if len(points) == 0 {
		return nil, false, nil
	}
	// 成长图只展示到当前查看的这份报告为止；未指定/未命中（如 "latest"）时取全部。
	if selected < 0 {
		selected = len(points) - 1
	}
	points = points[:selected+1]
	firstTime := times[0].UTC().Format("2006-01-02T15:04:05.000000Z")
	// dayNumber = 当前报告距首份报告的自然日数（首份为 Day 0）。
	day := int(times[selected].Sub(times[0]).Hours() / 24)
	return &growthChart{
		Points:              points,
		DayNumber:           day,
		IsFirstReport:       selected == 0,
		FirstDeepReportTime: firstTime,
	}, true, nil
}

func upstreamText(doc gjson.Result, keys ...string) string {
	for _, k := range keys {
		if v := doc.Get(k); v.Exists() && v.String() != "" {
			return v.String()
		}
	}
	return ""
}
