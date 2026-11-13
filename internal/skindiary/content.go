package skindiary

import (
	"strings"

	"mojing-backend/internal/jsonx"
)

// content is one diary as the skin diary service returned it: either a render
// view (flat, carries state and service_content_id) or, from services that
// predate render views, a nested service content of type skin_diary.
type content struct {
	ID      string
	Summary string
	Payload jsonx.Object
}

type diary struct {
	ContentID       string         `json:"contentId,omitempty"`
	ID              string         `json:"id,omitempty"`
	State           string         `json:"state"`
	StateLabel      string         `json:"stateLabel"`
	Summary         string         `json:"summary"`
	IsYesterday     bool           `json:"isYesterday"`
	AnalyzedAt      string         `json:"analyzedAt"`
	Chips           []jsonx.Object `json:"chips"`
	MorningSteps    []jsonx.Object `json:"morningSteps"`
	EveningSteps    []jsonx.Object `json:"eveningSteps"`
	SourceImageURLs []string       `json:"sourceImageUrls"`
}

type history struct {
	List  []*diary `json:"list"`
	Total int      `json:"total"`
}

func contentsFromRaw(raw jsonx.Object) []*content {
	items := jsonx.Array(raw, "render_views", "service_contents", "contents")
	out := make([]*content, 0, len(items))
	for _, record := range jsonx.Objects(items) {
		if c := contentFromRecord(record); c != nil {
			out = append(out, c)
		}
	}
	return out
}

func contentFromRecord(record jsonx.Object) *content {
	if len(record) == 0 {
		return nil
	}
	if jsonx.String(record, "state") != "" && jsonx.String(record, "service_content_id", "serviceContentId") != "" {
		return &content{
			ID:      jsonx.String(record, "id", "render_view_id", "renderViewId"),
			Summary: jsonx.String(record, "summary"),
			Payload: jsonx.Clone(record),
		}
	}
	identity := jsonx.Map(record, "identity")
	fields := jsonx.Map(record, "content")
	data := jsonx.Map(record, "data")
	timestamps := jsonx.Map(record, "timestamps")

	contentType := jsonx.FirstNonEmpty(jsonx.String(record, "content_type", "contentType"), jsonx.String(fields, "content_type", "contentType"))
	if contentType != "" && contentType != "skin_diary" {
		return nil
	}
	contentJSON := jsonx.Map(record, "content_json", "formatted_content_json")
	if len(contentJSON) == 0 {
		contentJSON = jsonx.Map(data, "content_json", "formatted_content_json")
	}
	payload := jsonx.Clone(jsonx.Map(contentJSON, "display", "display_result"))
	if len(payload) == 0 {
		payload = jsonx.Clone(contentJSON)
	}
	result := jsonx.Map(contentJSON, "result")
	id := jsonx.FirstNonEmpty(jsonx.String(record, "id", "content_id"), jsonx.String(identity, "id", "content_id"))
	summary := jsonx.FirstNonEmpty(jsonx.String(fields, "summary"), jsonx.String(record, "summary"))

	payload["service_content_id"] = id
	jsonx.SetDefault(payload, "summary", summary)
	jsonx.SetDefault(payload, "content_summary", summary)
	jsonx.SetDefault(payload, "created_at", jsonx.String(timestamps, "created_at"), jsonx.String(record, "created_at"))
	jsonx.SetDefault(payload, "updated_at", jsonx.String(timestamps, "updated_at"), jsonx.String(record, "updated_at"))
	jsonx.SetDefault(payload, "analyzedAt", jsonx.String(result, "analyzedAt", "analyzed_at"), jsonx.String(timestamps, "updated_at"), jsonx.String(timestamps, "created_at"))
	jsonx.SetDefault(payload, "content_date", jsonx.String(fields, "content_date"), jsonx.String(record, "content_date"))

	return &content{
		ID:      id,
		Summary: jsonx.FirstNonEmpty(summary, jsonx.String(payload, "summary", "content_summary")),
		Payload: payload,
	}
}

func diaryFromContent(c *content) *diary {
	p := c.Payload
	state := normalizeState(jsonx.String(p, "state"))
	return &diary{
		ID:              c.ID,
		ContentID:       jsonx.String(p, "service_content_id", "serviceContentId"),
		State:           state,
		StateLabel:      jsonx.FirstNonEmpty(jsonx.String(p, "stateLabel", "state_label"), stateLabel(state)),
		Summary:         jsonx.FirstNonEmpty(jsonx.String(p, "summary", "content_summary"), c.Summary),
		IsYesterday:     jsonx.Bool(p, "isYesterday", "is_yesterday"),
		AnalyzedAt:      jsonx.String(p, "analyzedAt", "analyzed_at", "updated_at", "created_at", "content_date"),
		Chips:           jsonx.Objects(jsonx.Array(p, "chips")),
		MorningSteps:    jsonx.Objects(jsonx.Array(p, "morningSteps", "morning_steps")),
		EveningSteps:    jsonx.Objects(jsonx.Array(p, "eveningSteps", "evening_steps")),
		SourceImageURLs: jsonx.StringSlice(p, "sourceImageUrls", "source_image_urls"),
	}
}

func normalizeState(state string) string {
	switch s := strings.TrimSpace(state); s {
	case "concern", "fluctuating", "stable", "improving", "excellent":
		return s
	default:
		return "stable"
	}
}

func stateLabel(state string) string {
	switch state {
	case "concern":
		return "今日有情况！"
	case "fluctuating":
		return "今日出现波动～"
	case "improving":
		return "解锁好皮肤！"
	case "excellent":
		return "皮肤状态太棒啦！"
	default:
		return "今日状态稳定！"
	}
}
