package skinanalysis

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

// cardModel is the chat analysis card the mini program renders.
type cardModel struct {
	AnalysisID string           `json:"analysisId,omitempty"`
	ImageURL   string           `json:"imageUrl,omitempty"`
	Content    string           `json:"content,omitempty"`
	CardIntro  string           `json:"cardIntro,omitempty"`
	Results    []map[string]any `json:"results,omitempty"`
	Advice     string           `json:"advice,omitempty"`
}

// firstCard is the card of the first skin_analysis_result content in a list
// answer, or nil.
func firstCard(doc gjson.Result) *cardModel {
	for _, item := range upstream.Array(doc, "service_contents", "contents") {
		if c := cardFromRecord(item); c != nil {
			return c
		}
	}
	return nil
}

// cardFromRecord is nil for a record of another content type. Older
// processor versions leave results, image and advice out of the formatted
// content; they are then taken from the decoded signals.
func cardFromRecord(r gjson.Result) *cardModel {
	if !r.IsObject() {
		return nil
	}
	if t := upstream.Text(r, "content_type", "contentType"); t != "" && t != "skin_analysis_result" {
		return nil
	}
	id, summary := upstream.Text(r, "id", "content_id"), upstream.Text(r, "summary")
	p := formatted(r)
	signals := upstream.Array(upstream.Object(p, "decode_json", "decodeJson"), "signals")
	if len(signals) == 0 {
		signals = upstream.Array(p, "signals")
	}
	results := upstream.Objects(upstream.Array(p, "results"))
	if len(results) == 0 {
		results = resultsFromSignals(signals)
	}
	return &cardModel{
		AnalysisID: cmp.Or(upstream.Text(p, "analysisId"), id, upstream.Text(p, "analysis_id")),
		ImageURL:   cmp.Or(upstream.Text(p, "imageUrl"), signalImage(signals), upstream.Text(p, "image_url")),
		Content:    cmp.Or(upstream.Text(p, "content"), summary, upstream.Text(p, "summary")),
		CardIntro:  cmp.Or(upstream.Text(p, "cardIntro"), "初步分析结果"),
		Results:    results,
		Advice:     cmp.Or(upstream.Text(p, "advice"), signalAdvice(signals), upstream.Text(p, "suggestion")),
	}
}

// formatted is the record's formatted content: an object, or the first
// object of an array, possibly sent as a JSON string.
func formatted(r gjson.Result) gjson.Result {
	for _, path := range []string{"formatted_content_json", "content_json"} {
		v := upstream.Doc(r.Get(path))
		if v.IsObject() {
			return v
		}
		for _, item := range v.Array() {
			if item.IsObject() {
				return item
			}
		}
	}
	return gjson.Result{}
}

func resultsFromSignals(signals []gjson.Result) []map[string]any {
	var out []map[string]any
	for _, s := range signals {
		if !s.IsObject() {
			continue
		}
		out = append(out, map[string]any{
			"label": cmp.Or(upstream.Text(s, "label", "name", "signalCode", "signal_code"), "皮肤信号"),
			"value": cmp.Or(upstream.Text(s, "value", "locationText", "location_text", "severity"), upstream.Text(s, "aiLevelDetail", "ai_level_detail")),
			"color": cmp.Or(upstream.Text(s, "color"), "#E58A8A"),
		})
	}
	return out
}

func signalImage(signals []gjson.Result) string {
	for _, s := range signals {
		for _, img := range upstream.Array(s, "images") {
			if u := upstream.Text(img, "url", "imageUrl", "image_url"); u != "" {
				return u
			}
		}
	}
	return ""
}

func signalAdvice(signals []gjson.Result) string {
	for _, s := range signals {
		if a := upstream.Text(s, "advice", "suggestion", "aiLevelDetail", "ai_level_detail"); a != "" {
			return a
		}
	}
	return ""
}
