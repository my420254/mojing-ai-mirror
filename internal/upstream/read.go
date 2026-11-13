package upstream

import (
	"strings"

	"github.com/tidwall/gjson"
)

// Doc is r itself, or the document r encodes when a JSON column was sent as
// a string.
func Doc(r gjson.Result) gjson.Result {
	if r.Type == gjson.String && gjson.Valid(r.Str) {
		return gjson.Parse(r.Str)
	}
	return r
}

// Object is the first of paths holding an object (possibly string-encoded).
func Object(r gjson.Result, paths ...string) gjson.Result {
	for _, p := range paths {
		if v := Doc(r.Get(p)); v.IsObject() {
			return v
		}
	}
	return gjson.Result{}
}

// Array is the first of paths holding an array (possibly string-encoded).
func Array(r gjson.Result, paths ...string) []gjson.Result {
	for _, p := range paths {
		if v := Doc(r.Get(p)); v.IsArray() {
			return v.Array()
		}
	}
	return nil
}

// Text is the first of paths holding a non-blank string or a number, trimmed.
func Text(r gjson.Result, paths ...string) string {
	for _, p := range paths {
		if s := scalar(r.Get(p)); s != "" {
			return s
		}
	}
	return ""
}

func scalar(v gjson.Result) string {
	if v.Type != gjson.String && v.Type != gjson.Number {
		return ""
	}
	return strings.TrimSpace(v.String())
}

// Objects keeps the object items of items, decoded; never nil.
func Objects(items []gjson.Result) []map[string]any {
	out := make([]map[string]any, 0, len(items))
	for _, item := range items {
		if m, ok := item.Value().(map[string]any); ok {
			out = append(out, m)
		}
	}
	return out
}

// Texts are the string or number items of items, trimmed, blanks dropped.
func Texts(items []gjson.Result) []string {
	out := make([]string, 0, len(items))
	for _, item := range items {
		if s := scalar(item); s != "" {
			out = append(out, s)
		}
	}
	return out
}
