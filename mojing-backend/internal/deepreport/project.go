package deepreport

import (
	"regexp"
	"strconv"
	"strings"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

type simple struct {
	ReportID     string   `json:"reportId"`
	Summary      string   `json:"summary,omitempty"`
	ReadStatus   int      `json:"readStatus,omitempty"`
	CreateTime   string   `json:"createTime,omitempty"`
	OverallScore int      `json:"overallScore,omitempty"`
	SignalNames  []string `json:"signalNames,omitempty"`
	SkinImageURL string   `json:"skinImageUrl,omitempty"`
}

type reference struct {
	Index int    `json:"index"`
	Title string `json:"title"`
	URL   string `json:"url"`
}

type detail struct {
	ReportID     string         `json:"reportId"`
	Summary      string         `json:"summary,omitempty"`
	Content      string         `json:"content,omitempty"`
	ReadStatus   int            `json:"readStatus,omitempty"`
	CreateTime   string         `json:"createTime,omitempty"`
	HasOverview  bool           `json:"hasOverview"`
	MarkdownBody string         `json:"markdownBody,omitempty"`
	References   []*reference   `json:"references"`
	PageData     map[string]any `json:"pageData,omitempty"`
	SkinImageURL string         `json:"skinImageUrl,omitempty"`
}

func ensureOverviewSignalImage(page map[string]any, imgURL string) {
	if page == nil || strings.TrimSpace(imgURL) == "" {
		return
	}
	overview, ok := page["overview"].(map[string]any)
	if !ok || overview == nil {
		return
	}
	signal, ok := overview["signal"].(map[string]any)
	if !ok || signal == nil {
		signal = map[string]any{}
		overview["signal"] = signal
	}
	if cur, _ := signal["imageUrl"].(string); strings.TrimSpace(cur) == "" {
		signal["imageUrl"] = imgURL
	}
}

type markRead struct {
	ReportID   string `json:"reportId"`
	ReadStatus int    `json:"readStatus"`
}

type growthPoint struct {
	ReportID        string           `json:"reportId"`
	CreateTime      string           `json:"createTime"`
	RadarDimensions []map[string]any `json:"radarDimensions"`
}

type growthChart struct {
	Points              []*growthPoint `json:"points"`
	DayNumber           int            `json:"dayNumber"`
	IsFirstReport       bool           `json:"isFirstReport"`
	FirstDeepReportTime string         `json:"firstDeepReportTime"`
}

type regenerate struct {
	ReportID string `json:"reportId"`
	Status   string `json:"status"`
}

type listModel struct {
	Reports []*simple `json:"reports"`
	Limit   int       `json:"limit"`
	Offset  int       `json:"offset"`
	Total   int       `json:"total"`
}

var (
	refDef   = regexp.MustCompile(`(?m)^\[\^(\d+)\]:\s*(.*?)\s*\|\s*(https?://\S+)\s*$`)
	refMark  = regexp.MustCompile(`\[\^(\d+)\]`)
	scoreRng = regexp.MustCompile(`(\d+(?:\.\d+)?)\s*[-~～至]\s*(\d+(?:\.\d+)?)\s*分`)
	scoreOne = regexp.MustCompile(`(\d+(?:\.\d+)?)\s*分`)
	levelOne = regexp.MustCompile(`([1-9])\s*级`)
)

func payload(doc gjson.Result, keys ...string) gjson.Result {
	for _, k := range keys {
		if v := doc.Get(k); v.IsObject() {
			return v
		}
	}
	return doc
}

func simpleFrom(r gjson.Result) *simple {
	return &simple{
		ReportID:     upstream.Text(r, "reportId", "report_id", "task_id"),
		Summary:      upstream.Text(r, "summary", "result_summary"),
		ReadStatus:   intOf(r, "readStatus", "read_status"),
		CreateTime:   upstream.Text(r, "createTime", "created_at", "updated_at"),
		OverallScore: intOf(r, "overallScore", "overall_score"),
		SignalNames:  upstream.Texts(upstream.Array(r, "signalNames", "signal_names")),
		SkinImageURL: upstream.Text(r, "skinImageUrl", "skin_image_url", "cover_url"),
	}
}

func intOf(r gjson.Result, keys ...string) int {
	for _, k := range keys {
		if v := r.Get(k); v.Exists() && v.Type != gjson.Null {
			return int(v.Int())
		}
	}
	return 0
}

func projectMarkdown(markdown string) (string, []*reference) {
	refs := make([]*reference, 0)
	for _, m := range refDef.FindAllStringSubmatch(markdown, -1) {
		idx, err := strconv.Atoi(m[1])
		if err != nil {
			continue
		}
		refs = append(refs, &reference{Index: idx, Title: strings.TrimSpace(m[2]), URL: strings.TrimSpace(m[3])})
	}
	body := refDef.ReplaceAllString(markdown, "")
	body = refMark.ReplaceAllString(body, "[[$1]](#ref-$1)")
	return strings.TrimSpace(body), refs
}

func asMap(r gjson.Result) map[string]any {
	if !r.IsObject() {
		return map[string]any{}
	}
	v, _ := r.Value().(map[string]any)
	if v == nil {
		return map[string]any{}
	}
	out := make(map[string]any, len(v))
	for k, val := range v {
		out[k] = val
	}
	return out
}

func pageDataOf(report, fallback gjson.Result, hasMarkdown bool) map[string]any {
	overview := mergeMaps(asMap(upstream.Object(report, "pageData.overview", "overview", "overview_json")), asMap(upstream.Object(fallback, "overview")))
	decode := mergeDecode(asMap(upstream.Object(report, "pageData.decode", "decode", "decode_json")), asMap(upstream.Object(fallback, "decode")))
	if curSignals, _ := decode["signals"].([]any); len(curSignals) == 0 {
		if topSignals := upstream.Array(report, "pageData.signals", "signals"); len(topSignals) > 0 {
			arr := make([]any, 0, len(topSignals))
			for _, item := range topSignals {
				arr = append(arr, item.Value())
			}
			decode["signals"] = arr
		}
	}
	secret := asMap(upstream.Object(report, "pageData.secret", "secret", "secret_json"))
	track := asMap(upstream.Object(report, "pageData.track", "track", "track_json"))
	if len(secret) == 0 {
		secret = asMap(upstream.Object(fallback, "secret"))
	}
	if len(track) == 0 {
		track = asMap(upstream.Object(fallback, "track"))
	}
	signals, _ := decode["signals"].([]any)
	if len(overview) == 0 && len(signals) > 0 {
		names := signalNames(signals)
		overview["introText"] = "本次深层分析已完成，五维概览指标暂未完整生成，可先查看“深层破译”和“魔法秘典”。"
		overview["signal"] = map[string]any{
			"count": len(signals), "tags": names,
			"footer": "本次共识别出" + strconv.Itoa(len(signals)) + "个重点肌肤信号，可前往深层破译查看完整分析。",
		}
	}
	overview["radarDimensions"] = normalizeRadar(asSlice(overview["radarDimensions"], overview["radar_dimensions"]))
	if _, ok := overview["hasDeepOverview"]; !ok {
		overview["hasDeepOverview"] = hasMarkdown
	}
	return map[string]any{"overview": overview, "decode": decode, "secret": secret, "track": track}
}

func mergeMaps(primary, fallback map[string]any) map[string]any {
	out := make(map[string]any, len(primary)+len(fallback))
	for k, v := range primary {
		out[k] = v
	}
	for k, v := range fallback {
		if empty(out[k]) {
			out[k] = v
		}
	}
	return out
}

func mergeDecode(primary, fallback map[string]any) map[string]any {
	out := mergeMaps(primary, fallback)
	primarySignals := asSlice(primary["signals"])
	fallbackSignals := asSlice(fallback["signals"])
	if len(primarySignals) == 0 {
		primarySignals, fallbackSignals = fallbackSignals, nil
	}
	byName := map[string]map[string]any{}
	for _, item := range fallbackSignals {
		if m, ok := item.(map[string]any); ok {
			if k := signalKey(m); k != "" {
				byName[k] = m
			}
		}
	}
	merged := make([]any, 0, len(primarySignals))
	for _, item := range primarySignals {
		m, ok := item.(map[string]any)
		if !ok {
			merged = append(merged, item)
			continue
		}
		cp := mergeMaps(m, matchingSignal(m, byName))
		name := firstStr(cp, "name", "label", "signalCode", "signal_code")
		cp["type"] = normalizeSignalType(firstStr(cp, "type", "category"), name)
		merged = append(merged, cp)
	}
	out["signals"] = merged
	return out
}

func matchingSignal(signal map[string]any, byName map[string]map[string]any) map[string]any {
	key := signalKey(signal)
	if m := byName[key]; m != nil {
		return m
	}
	for k, m := range byName {
		if key != "" && k != "" && (strings.Contains(key, k) || strings.Contains(k, key)) {
			return m
		}
	}
	return nil
}

func signalKey(signal map[string]any) string {
	name := strings.ToLower(firstStr(signal, "name", "label", "signalCode", "signal_code"))
	r := strings.NewReplacer("轻度", "", "中度", "", "重度", "", "严重", "",
		"（", "", "）", "", "(", "", ")", "", "【", "", "】", "",
		" ", "", "\t", "", "-", "", "_", "")
	return r.Replace(name)
}

func normalizeSignalType(value, name string) string {
	switch strings.ToLower(strings.TrimSpace(value)) {
	case "structural", "structure", "texture", "textural":
		return "structural"
	case "inflammatory", "inflammation", "vascular":
		return "inflammatory"
	case "pigment", "pigmentation", "pigmented":
		return "pigment"
	case "other":
		return "other"
	}
	for _, k := range []string{"黑头", "毛孔", "闭口", "粉刺", "皱纹", "细纹", "粗糙", "痘坑"} {
		if strings.Contains(name, k) {
			return "structural"
		}
	}
	for _, k := range []string{"痘痘", "痤疮", "丘疹", "泛红", "红血丝", "敏感", "红肿", "炎症"} {
		if strings.Contains(name, k) {
			return "inflammatory"
		}
	}
	for _, k := range []string{"色斑", "雀斑", "黄褐斑", "色沉", "暗沉", "痘印", "晒斑", "黑变"} {
		if strings.Contains(name, k) {
			return "pigment"
		}
	}
	return "other"
}

func normalizeRadar(items []any) []any {
	out := make([]any, 0, len(items))
	for _, item := range items {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		d := mergeMaps(m, nil)
		score := intVal(d["score"])
		level := firstStr(d, "level")
		if score <= 0 {
			score = scoreFromLevel(level)
		}
		status := firstStr(d, "status")
		if status == "" {
			status = statusFromLevel(level, score)
		}
		if score > 0 {
			d["score"] = score
		}
		if status != "" {
			d["status"] = status
		}
		if firstStr(d, "statusType", "status_type") == "" {
			d["statusType"] = statusType(status)
		}
		out = append(out, d)
	}
	return out
}

func scoreFromLevel(level string) int {
	if score, err := strconv.ParseFloat(strings.TrimSpace(level), 64); err == nil {
		return int(score)
	}
	if m := scoreRng.FindStringSubmatch(level); len(m) == 3 {
		a, _ := strconv.ParseFloat(m[1], 64)
		b, _ := strconv.ParseFloat(m[2], 64)
		return int((a + b) / 2)
	}
	if m := scoreOne.FindStringSubmatch(level); len(m) == 2 {
		s, _ := strconv.ParseFloat(m[1], 64)
		return int(s)
	}
	if m := levelOne.FindStringSubmatch(level); len(m) == 2 {
		n, _ := strconv.Atoi(m[1])
		return map[int]int{1: 95, 2: 85, 3: 70, 4: 50, 5: 25}[n]
	}
	switch {
	case strings.Contains(level, "超棒"), strings.Contains(level, "优秀"), strings.Contains(level, "低风险"):
		return 90
	case strings.Contains(level, "稳定"), strings.Contains(level, "良好"), strings.Contains(level, "中风险"):
		return 65
	case strings.Contains(level, "需留意"), strings.Contains(level, "轻度风险"):
		return 40
	case strings.Contains(level, "待提升"), strings.Contains(level, "高风险"):
		return 20
	}
	return 0
}

func statusFromLevel(level string, score int) string {
	for _, s := range []string{"超棒", "稳定", "需留意", "待提升"} {
		if strings.Contains(level, s) {
			return s
		}
	}
	switch {
	case score >= 75:
		return "超棒"
	case score >= 50:
		return "稳定"
	case score >= 25:
		return "需留意"
	case score > 0:
		return "待提升"
	}
	return ""
}

func statusType(status string) string {
	switch status {
	case "超棒":
		return "excellent"
	case "稳定":
		return "stable"
	case "需留意":
		return "attention"
	case "待提升":
		return "improve"
	}
	return ""
}

func radarFromOverview(overview gjson.Result) []map[string]any {
	items := normalizeRadar(func() []any {
		var out []any
		for _, r := range upstream.Array(overview, "radarDimensions", "radar_dimensions") {
			if m, ok := r.Value().(map[string]any); ok {
				out = append(out, m)
			}
		}
		return out
	}())
	out := make([]map[string]any, 0, len(items))
	for _, item := range items {
		if m, ok := item.(map[string]any); ok {
			out = append(out, m)
		}
	}
	return out
}

func signalNames(signals []any) []string {
	var names []string
	for _, item := range signals {
		switch v := item.(type) {
		case map[string]any:
			if n := firstStr(v, "name", "label"); n != "" {
				names = append(names, n)
			}
		case string:
			if n := strings.TrimSpace(v); n != "" {
				names = append(names, n)
			}
		}
	}
	return names
}

func asSlice(values ...any) []any {
	for _, v := range values {
		if s, ok := v.([]any); ok {
			return s
		}
	}
	return nil
}

func empty(v any) bool {
	switch t := v.(type) {
	case nil:
		return true
	case string:
		return strings.TrimSpace(t) == ""
	case []any:
		return len(t) == 0
	case map[string]any:
		return len(t) == 0
	}
	return false
}

func firstStr(m map[string]any, keys ...string) string {
	for _, k := range keys {
		switch v := m[k].(type) {
		case string:
			if s := strings.TrimSpace(v); s != "" {
				return s
			}
		}
	}
	return ""
}

func intVal(v any) int {
	switch t := v.(type) {
	case int:
		return t
	case int64:
		return int(t)
	case float64:
		return int(t)
	}
	return 0
}
