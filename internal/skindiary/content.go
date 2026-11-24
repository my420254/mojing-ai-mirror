package skindiary

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

// diary 是返回给微信小程序前端的标准化“肌肤日记”视图模型。
// 同时兼容新版 render_views 扁平结构和旧版嵌套 service_contents 结构。
type diary struct {
	ContentID       string           `json:"contentId,omitempty"` // 关联的原始内容记录 ID（service_content_id）
	ID              string           `json:"id,omitempty"`        // 渲染视图或记录自身 ID
	State           string           `json:"state"`               // 肌肤状态枚举：concern / fluctuating / stable / improving / excellent
	StateLabel      string           `json:"stateLabel"`          // 中文状态标题（如“今日状态稳定！”）
	Summary         string           `json:"summary"`             // 日记摘要文案
	IsYesterday     bool             `json:"isYesterday"`         // 是否为昨日数据补录/展示标记
	AnalyzedAt      string           `json:"analyzedAt"`          // 分析时间或日记日期
	Chips           []map[string]any `json:"chips"`               // 状态标签列表
	MorningSteps    []map[string]any `json:"morningSteps"`        // 早间护理建议步骤
	EveningSteps    []map[string]any `json:"eveningSteps"`        // 晚间护理建议步骤
	SourceImageURLs []string         `json:"sourceImageUrls"`     // 原始自拍/镜面照片 URL（返回前会被 media.Stable 重写为持久链接）
}

// history 是肌肤日记分页历史列表的响应包装。
type history struct {
	List  []*diary `json:"list"`
	Total int      `json:"total"`
}

// stateLabels 将后端肌肤状态枚举映射为小程序前端展示的默认中文标题。
// 若上游未显式返回 stateLabel 或返回了未知 state，则会兜底归入 "stable"。
var stateLabels = map[string]string{
	"concern":     "今日有情况！",
	"fluctuating": "今日出现波动～",
	"stable":      "今日状态稳定！",
	"improving":   "解锁好皮肤！",
	"excellent":   "皮肤状态太棒啦！",
}

// diaries 从列表或 by-request 响应文档中解析所有肌肤日记条目。
// 优先探测新版 skin_diary 的 render_views 数组，回退探测旧版 service_contents / contents 数组。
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

// fromRecord 判断并转换单条记录；若非 JSON 对象或不属于肌肤日记类型，返回 nil。
// 双协议分支识别：
//   - 若记录同时存在 state 与 service_content_id/serviceContentId，判定为新版扁平 RenderView；
//   - 否则按旧版嵌套 ServiceContent 记录解析。
func fromRecord(r gjson.Result) *diary {
	if !r.IsObject() {
		return nil
	}
	if upstream.Text(r, "state") != "" && upstream.Text(r, "service_content_id", "serviceContentId", "contentId", "content_id", "id") != "" {
		return fromDisplay(r, upstream.Text(r, "id", "render_view_id", "renderViewId", "diary_id"),
			upstream.Text(r, "service_content_id", "serviceContentId", "contentId", "content_id", "id"), upstream.Text(r, "summary"), "")
	}
	return fromServiceContent(r)
}

// fromServiceContent 解析旧版嵌套的 service_content 记录。
// 真正用于展示的字段位于 content_json/formatted_content_json 下的 display/display_result 块，
// 而 id、summary、analyzedAt 等元信息若在展示块中缺失，则从外层 content / timestamps / identity 回退补齐。
func fromServiceContent(r gjson.Result) *diary {
	fields := upstream.Object(r, "content")
	// 明确标识了其他 content_type 的记录直接忽略，避免混入非日记内容。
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

// fromDisplay 从展示对象 p 构造标准化 *diary，并使用外层 fallback 值补齐缺省字段。
// 未知的 state 值会强制归一化为 "stable"，保证前端状态图标与配色不出错。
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
