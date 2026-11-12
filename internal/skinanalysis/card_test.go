package skinanalysis

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"

	"mojing-backend/internal/jsonx"
)

func decode(t *testing.T, s string) jsonx.Object {
	t.Helper()
	var out jsonx.Object
	dec := json.NewDecoder(strings.NewReader(s))
	dec.UseNumber()
	if err := dec.Decode(&out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestCardDerivesFieldsFromSignals(t *testing.T) {
	c := contentFromRecord(decode(t, `{"id":"a1","summary":"偏油","formatted_content_json":{"decode_json":
		{"signals":[{"signal_code":"oil","location_text":"T区","images":[{"url":"u1"}]},{"label":"红","severity":2,"advice":"保湿"}]}}}`))
	got := card(c)
	want := cardModel{
		AnalysisID: "a1", ImageURL: "u1", Content: "偏油", CardIntro: "初步分析结果", Advice: "保湿",
		Results: []jsonx.Object{
			{"label": "oil", "value": "T区", "color": "#E58A8A"},
			{"label": "红", "value": "2", "color": "#E58A8A"},
		},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("card =\n%+v\nwant\n%+v", got, want)
	}
}

func TestContentOfAnotherTypeIsAbsent(t *testing.T) {
	if contentFromRecord(decode(t, `{"id":"x","content_type":"skin_diary"}`)) != nil {
		t.Fatal("skin_diary content accepted")
	}
	if firstContent(decode(t, `{"service_contents":["x",{"content_type":"other"}]}`)) != nil {
		t.Fatal("no skin analysis content expected")
	}
}
