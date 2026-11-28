package deepreport

import (
	"cmp"
	"context"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"
)

var (
	shanghaiZone       = time.FixedZone("Asia/Shanghai", 8*3600)
	reSummaryHeading   = regexp.MustCompile(`#{1,6}\s*`)
	reSummaryFootnote  = regexp.MustCompile(`\[\^\d+\]`)
	reSummaryTableHead = regexp.MustCompile(`\|\s*信号名称\s*\|\s*分布区域\s*\|\s*核心机制\s*\|`)
	reSummaryTableSep  = regexp.MustCompile(`\|[-:\s|]+\|`)
	reSummarySpaces    = regexp.MustCompile(`\s+`)
)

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
		SELECT report_id, payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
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
		var reportID, payloadText, createdAtShanghai string
		if err := rows.Scan(&reportID, &payloadText, &createdAtShanghai); err != nil {
			return nil, false, err
		}
		s := normalizeLocalSimpleReport(reportID, payloadText, createdAtShanghai)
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
	rawSummary := cmp.Or(upstreamText(report, "summary", "result_summary"), summary)
	return &detail{
		ReportID:     cmp.Or(upstreamText(report, "reportId", "report_id", "task_id"), reportID),
		Summary:      cleanLocalReportSummary(rawSummary, report, simpleFrom(report).SignalNames),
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
