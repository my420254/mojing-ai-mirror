package skinanalysis

import "mojing-backend/internal/jsonx"

// content is one skin_analysis_result service content of the skin processor.
type content struct {
	ID      string
	Summary string
	JSON    jsonx.Object
}

// cardModel is the chat analysis card the mini program renders.
type cardModel struct {
	AnalysisID string         `json:"analysisId,omitempty"`
	ImageURL   string         `json:"imageUrl,omitempty"`
	Content    string         `json:"content,omitempty"`
	CardIntro  string         `json:"cardIntro,omitempty"`
	Results    []jsonx.Object `json:"results,omitempty"`
	Advice     string         `json:"advice,omitempty"`
}

// contentFromRecord accepts a record of another content type as absent.
func contentFromRecord(record jsonx.Object) *content {
	if len(record) == 0 {
		return nil
	}
	if t := jsonx.String(record, "content_type", "contentType"); t != "" && t != "skin_analysis_result" {
		return nil
	}
	return &content{
		ID:      jsonx.String(record, "id", "content_id"),
		Summary: jsonx.String(record, "summary"),
		JSON:    jsonx.MapOrFirstOfArray(record, "formatted_content_json", "content_json"),
	}
}

func firstContent(raw jsonx.Object) *content {
	for _, record := range jsonx.Objects(jsonx.Array(raw, "service_contents", "contents")) {
		if c := contentFromRecord(record); c != nil {
			return c
		}
	}
	return nil
}

// card fills the fields older processor versions leave out: results, image
// and advice come from the decoded signals when absent.
func card(c *content) cardModel {
	p := jsonx.Clone(c.JSON)
	jsonx.SetDefault(p, "analysisId", c.ID)
	jsonx.SetDefault(p, "content", c.Summary)
	jsonx.SetDefault(p, "summary", c.Summary)
	signals := jsonx.Array(jsonx.Map(p, "decode_json", "decodeJson"), "signals")
	if len(signals) == 0 {
		signals = jsonx.Array(p, "signals")
	}
	if len(jsonx.Array(p, "results")) == 0 && len(signals) > 0 {
		p["results"] = resultsFromSignals(signals)
	}
	jsonx.SetDefault(p, "imageUrl", signalImage(signals))
	jsonx.SetDefault(p, "advice", signalAdvice(signals))
	jsonx.SetDefault(p, "cardIntro", "初步分析结果")
	return cardModel{
		AnalysisID: jsonx.FirstNonEmpty(jsonx.String(p, "analysisId", "analysis_id"), c.ID),
		ImageURL:   jsonx.String(p, "imageUrl", "image_url"),
		Content:    jsonx.FirstNonEmpty(jsonx.String(p, "content", "summary"), c.Summary),
		CardIntro:  jsonx.String(p, "cardIntro", "card_intro"),
		Results:    jsonx.Objects(jsonx.Array(p, "results")),
		Advice:     jsonx.String(p, "advice", "suggestion"),
	}
}

func resultsFromSignals(signals []any) []any {
	out := make([]any, 0, len(signals))
	for _, s := range jsonx.Objects(signals) {
		out = append(out, jsonx.Object{
			"label": jsonx.FirstNonEmpty(jsonx.String(s, "label", "name", "signalCode", "signal_code"), "皮肤信号"),
			"value": jsonx.FirstNonEmpty(jsonx.String(s, "value", "locationText", "location_text", "severity"), jsonx.String(s, "aiLevelDetail", "ai_level_detail")),
			"color": jsonx.FirstNonEmpty(jsonx.String(s, "color"), "#E58A8A"),
		})
	}
	return out
}

func signalImage(signals []any) string {
	for _, s := range jsonx.Objects(signals) {
		for _, img := range jsonx.Objects(jsonx.Array(s, "images")) {
			if u := jsonx.String(img, "url", "imageUrl", "image_url"); u != "" {
				return u
			}
		}
	}
	return ""
}

func signalAdvice(signals []any) string {
	for _, s := range jsonx.Objects(signals) {
		if a := jsonx.String(s, "advice", "suggestion", "aiLevelDetail", "ai_level_detail"); a != "" {
			return a
		}
	}
	return ""
}
