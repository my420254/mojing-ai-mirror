package skinanalysis

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

// cardModel 是微信小程序端在对话流中渲染的“肌肤分析卡片”标准化视图模型。
// 所有字段均采用 camelCase JSON 标签并带 omitempty，以兼容旧版前端卡片渲染契约。
type cardModel struct {
	AnalysisID string           `json:"analysisId,omitempty"` // 皮肤分析结果唯一标识（优先取 formatted 内 analysisId，回退记录 id/content_id）
	ImageURL   string           `json:"imageUrl,omitempty"`   // 展示的面部/病灶分析图片 URL（缺失时从 signals[0].images 提取）
	Content    string           `json:"content,omitempty"`    // 卡片主文案摘要
	CardIntro  string           `json:"cardIntro,omitempty"`  // 卡片引导标题，默认兜底为“初步分析结果”
	Results    []map[string]any `json:"results,omitempty"`    // 结构化信号标签列表（含 label/value/color），用于前端标签渲染
	Advice     string           `json:"advice,omitempty"`     // 综合护理建议文本（缺失时回退取 signals 中的 advice/suggestion/aiLevelDetail）
}

// firstCard 从下游列表响应（如 service_contents 或 contents 数组）中提取第一条
// 属于 skin_analysis_result 类型的记录并标准化为 cardModel；若无匹配则返回 nil。
func firstCard(doc gjson.Result) *cardModel {
	for _, item := range upstream.Array(doc, "service_contents", "contents") {
		if c := cardFromRecord(item); c != nil {
			return c
		}
	}
	return nil
}

// cardFromRecord 将单条下游记录转换为 cardModel；若记录不是对象或 content_type
// 明确不属于 skin_analysis_result（例如混在同一请求下的其他服务内容），则返回 nil。
//
// 兼容逻辑说明：早期版本的 skin_processor 不会把 results、imageUrl 和 advice
// 预先格式化进 formatted_content_json，此时需要从 decode_json.signals（或顶层 signals）
// 中提取信号列表并现场合成前端卡片所需的结构。
func cardFromRecord(r gjson.Result) *cardModel {
	if !r.IsObject() {
		return nil
	}
	// 仅过滤“明确存在且不为 skin_analysis_result”的记录；若字段缺失则宽容按分析结果处理。
	if t := upstream.Text(r, "content_type", "contentType"); t != "" && t != "skin_analysis_result" {
		return nil
	}
	id, summary := upstream.Text(r, "id", "content_id"), upstream.Text(r, "summary")
	p := formatted(r)
	// 优先从 decode_json/decodeJson.signals 读取解码信号；若不存在则回退读取 formatted 顶层 signals。
	signals := upstream.Array(upstream.Object(p, "decode_json", "decodeJson"), "signals")
	if len(signals) == 0 {
		signals = upstream.Array(p, "signals")
	}
	// 优先使用新版直接提供的 results 数组；为空时依据 signals 列表合成兜底标签。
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

// formatted 提取记录中的格式化内容块：按顺序探测 formatted_content_json 与 content_json
// （通过 upstream.Doc 自动兼容 JSON 字符串编码）。若结果为数组，则返回其中的第一个 JSON 对象。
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

// resultsFromSignals 将原始信号数组转换为小程序卡片展示用的 {label, value, color} 字典列表。
// 当颜色字段缺失时统一使用默认珊瑚红 "#E58A8A"。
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

// signalImage 遍历信号列表，提取第一个可用信号图片 URL 作为卡片主图兜底。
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

// signalAdvice 遍历信号列表，提取第一条非空护理建议或 AI 分级说明作为卡片建议兜底。
func signalAdvice(signals []gjson.Result) string {
	for _, s := range signals {
		if a := upstream.Text(s, "advice", "suggestion", "aiLevelDetail", "ai_level_detail"); a != "" {
			return a
		}
	}
	return ""
}
