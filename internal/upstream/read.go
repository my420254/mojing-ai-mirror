package upstream

import (
	"strings"

	"github.com/tidwall/gjson"
)

// Doc 返回 r 本身；若某个数据库 JSON 字段被下游服务以 JSON 字符串形式返回
// （例如 "{\"score\": 80}"），则自动二次解析并返回内部 JSON 文档。
func Doc(r gjson.Result) gjson.Result {
	if r.Type == gjson.String && gjson.Valid(r.Str) {
		return gjson.Parse(r.Str)
	}
	return r
}

// Object 按候选路径顺序查找，返回第一个值为 JSON 对象的结果（兼容字符串编码的 JSON 对象）。
// 若所有候选路径均未命中对象，返回零值 gjson.Result{}。
func Object(r gjson.Result, paths ...string) gjson.Result {
	for _, p := range paths {
		if v := Doc(r.Get(p)); v.IsObject() {
			return v
		}
	}
	return gjson.Result{}
}

// Array 按候选路径顺序查找，返回第一个值为 JSON 数组的切片（兼容字符串编码的 JSON 数组）。
// 若所有候选路径均未命中数组，返回 nil。
func Array(r gjson.Result, paths ...string) []gjson.Result {
	for _, p := range paths {
		if v := Doc(r.Get(p)); v.IsArray() {
			return v.Array()
		}
	}
	return nil
}

// Text 按候选路径顺序查找，返回第一个非空白字符串或数字（自动去除首尾空白）。
// 布尔、null、对象或数组字段会被跳过；全部未命中时返回空字符串。
func Text(r gjson.Result, paths ...string) string {
	for _, p := range paths {
		if s := scalar(r.Get(p)); s != "" {
			return s
		}
	}
	return ""
}

// scalar 仅提取字符串与数值类型的标量文本并做 TrimSpace，防止对象/数组被 String() 误转为文本。
func scalar(v gjson.Result) string {
	if v.Type != gjson.String && v.Type != gjson.Number {
		return ""
	}
	return strings.TrimSpace(v.String())
}

// Objects 将 gjson.Result 切片中的每个 JSON 对象元素解码为 map[string]any，
// 自动过滤非对象元素，且保证返回值永不为 nil（至少为空切片 []map[string]any{}），
// 避免前端收到 JSON null 而导致遍历报错。
func Objects(items []gjson.Result) []map[string]any {
	out := make([]map[string]any, 0, len(items))
	for _, item := range items {
		if m, ok := item.Value().(map[string]any); ok {
			out = append(out, m)
		}
	}
	return out
}

// Texts 从 gjson.Result 切片中提取所有非空白字符串或数值并去除首尾空白，
// 自动丢弃空串与非标量元素，保证返回值永不为 nil。
func Texts(items []gjson.Result) []string {
	out := make([]string, 0, len(items))
	for _, item := range items {
		if s := scalar(item); s != "" {
			out = append(out, s)
		}
	}
	return out
}
