package skinanalysis

import (
	"testing"

	"github.com/google/go-cmp/cmp"
	"github.com/tidwall/gjson"
)

func TestCardDerivesFieldsFromSignals(t *testing.T) {
	got := cardFromRecord(gjson.Parse(`{"id":"a1","summary":"偏油","formatted_content_json":{"decode_json":
		{"signals":[{"signal_code":"oil","location_text":"T区","images":[{"url":"u1"}]},{"label":"红","severity":2,"advice":"保湿"}]}}}`))
	want := &cardModel{
		AnalysisID: "a1", ImageURL: "u1", Content: "偏油", CardIntro: "初步分析结果", Advice: "保湿",
		Results: []map[string]any{
			{"label": "oil", "value": "T区", "color": "#E58A8A"},
			{"label": "红", "value": "2", "color": "#E58A8A"},
		},
	}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Fatalf("card (-want +got):\n%s", diff)
	}
}

func TestFormattedContentSentAsString(t *testing.T) {
	got := cardFromRecord(gjson.Parse(`{"id":"a2","content_json":"[{\"content\":\"文本\",\"results\":[{\"label\":\"l\"}]}]"}`))
	if got == nil || got.Content != "文本" || len(got.Results) != 1 {
		t.Fatalf("card = %+v", got)
	}
}

func TestContentOfAnotherTypeIsAbsent(t *testing.T) {
	if cardFromRecord(gjson.Parse(`{"id":"x","content_type":"skin_diary"}`)) != nil {
		t.Fatal("skin_diary content accepted")
	}
	if firstCard(gjson.Parse(`{"service_contents":["x",{"content_type":"other"}]}`)) != nil {
		t.Fatal("no skin analysis content expected")
	}
}
