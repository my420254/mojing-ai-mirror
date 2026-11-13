package skindiary

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

type diary struct {
	ContentID       string           `json:"contentId,omitempty"`
	ID              string           `json:"id,omitempty"`
	State           string           `json:"state"`
	StateLabel      string           `json:"stateLabel"`
	Summary         string           `json:"summary"`
	IsYesterday     bool             `json:"isYesterday"`
	AnalyzedAt      string           `json:"analyzedAt"`
	Chips           []map[string]any `json:"chips"`
	MorningSteps    []map[string]any `json:"morningSteps"`
	EveningSteps    []map[string]any `json:"eveningSteps"`
	SourceImageURLs []string         `json:"sourceImageUrls"`
}

type history struct {
	List  []*diary `json:"list"`
	Total int      `json:"total"`
}

var stateLabels = map[string]string{
	"concern":     "今日有情况！",
	"fluctuating": "今日出现波动～",
	"stable":      "今日状态稳定！",
	"improving":   "解锁好皮肤！",
	"excellent":   "皮肤状态太棒啦！",
}

// diaries reads a list or by-request answer: render views from the current
// service, service contents from services that predate render views.
func diaries(doc gjson.Result) []*diary {
	items := upstream.Array(doc, "render_views", "service_contents", "contents")
	out := make([]*diary, 0, len(items))
	for _, item := range items {
		if d := fromRecord(item); d != nil {
			out = append(out, d)
		}
	}
	return out
}

// fromRecord is nil for a record that is not a skin diary.
func fromRecord(r gjson.Result) *diary {
	if !r.IsObject() {
		return nil
	}
	if upstream.Text(r, "state") != "" && upstream.Text(r, "service_content_id", "serviceContentId") != "" {
		return fromDisplay(r, upstream.Text(r, "id", "render_view_id", "renderViewId"),
			upstream.Text(r, "service_content_id", "serviceContentId"), upstream.Text(r, "summary"), "")
	}
	return fromServiceContent(r)
}

// fromServiceContent reads the nested service-content record. Its display
// block holds the diary; the surrounding fields fill what the block lacks.
func fromServiceContent(r gjson.Result) *diary {
	fields := upstream.Object(r, "content")
	if t := cmp.Or(upstream.Text(r, "content_type", "contentType"), upstream.Text(fields, "content_type", "contentType")); t != "" && t != "skin_diary" {
		return nil
	}
	contentJSON := upstream.Object(r, "content_json", "formatted_content_json")
	if !contentJSON.Exists() {
		contentJSON = upstream.Object(upstream.Object(r, "data"), "content_json", "formatted_content_json")
	}
	display := upstream.Object(contentJSON, "display", "display_result")
	if !display.Exists() {
		display = contentJSON
	}
	timestamps := upstream.Object(r, "timestamps")
	id := cmp.Or(upstream.Text(r, "id", "content_id"), upstream.Text(upstream.Object(r, "identity"), "id", "content_id"))
	summary := cmp.Or(upstream.Text(fields, "summary"), upstream.Text(r, "summary"))
	analyzedAt := cmp.Or(
		upstream.Text(upstream.Object(contentJSON, "result"), "analyzedAt", "analyzed_at"),
		upstream.Text(timestamps, "updated_at"), upstream.Text(timestamps, "created_at"),
		upstream.Text(r, "updated_at"), upstream.Text(r, "created_at"),
		upstream.Text(fields, "content_date"), upstream.Text(r, "content_date"),
	)
	return fromDisplay(display, id, id, summary, analyzedAt)
}

func fromDisplay(p gjson.Result, id, contentID, summary, analyzedAt string) *diary {
	state := upstream.Text(p, "state")
	if _, known := stateLabels[state]; !known {
		state = "stable"
	}
	d := &diary{
		ID:           id,
		ContentID:    contentID,
		State:        state,
		StateLabel:   cmp.Or(upstream.Text(p, "stateLabel", "state_label"), stateLabels[state]),
		Summary:      cmp.Or(upstream.Text(p, "summary", "content_summary"), summary),
		IsYesterday:  p.Get("isYesterday").Bool() || p.Get("is_yesterday").Bool(),
		AnalyzedAt:   cmp.Or(upstream.Text(p, "analyzedAt", "analyzed_at", "updated_at", "created_at", "content_date"), analyzedAt),
		Chips:        upstream.Objects(upstream.Array(p, "chips")),
		MorningSteps: upstream.Objects(upstream.Array(p, "morningSteps", "morning_steps")),
		EveningSteps: upstream.Objects(upstream.Array(p, "eveningSteps", "evening_steps")),
	}
	if urls := upstream.Array(p, "sourceImageUrls", "source_image_urls"); urls != nil {
		d.SourceImageURLs = upstream.Texts(urls)
	}
	return d
}
