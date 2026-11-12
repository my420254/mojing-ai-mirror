// Package jsonx reads loosely typed JSON from the external services the way
// HotGo did: a field may arrive under several names, as a number or a string,
// or as a JSON document encoded in a string. Values must be decoded with
// UseNumber. Keys may be dotted paths ("a.b").
package jsonx

import (
	"encoding/json"
	"strconv"
	"strings"
)

type Object = map[string]any

func Lookup(raw Object, key string) any {
	var current any = raw
	for _, part := range strings.Split(key, ".") {
		obj, ok := current.(Object)
		if !ok {
			return nil
		}
		current = obj[part]
	}
	return current
}

// String is the first key holding a non-blank string or a number, trimmed.
func String(raw Object, keys ...string) string {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case string:
			if s := strings.TrimSpace(v); s != "" {
				return s
			}
		case json.Number:
			return v.String()
		case float64:
			return strconv.FormatFloat(v, 'f', -1, 64)
		case int:
			return strconv.Itoa(v)
		case int64:
			return strconv.FormatInt(v, 10)
		}
	}
	return ""
}

func FirstNonEmpty(values ...string) string {
	for _, v := range values {
		if s := strings.TrimSpace(v); s != "" {
			return s
		}
	}
	return ""
}

func Int(raw Object, keys ...string) int {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case int:
			return v
		case int64:
			return int(v)
		case float64:
			return int(v)
		case json.Number:
			if n, err := v.Int64(); err == nil {
				return int(n)
			}
		case string:
			if n, err := strconv.Atoi(strings.TrimSpace(v)); err == nil {
				return n
			}
		}
	}
	return 0
}

func Bool(raw Object, keys ...string) bool {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case bool:
			return v
		case string:
			s := strings.ToLower(strings.TrimSpace(v))
			return s == "true" || s == "1" || s == "yes"
		case json.Number:
			n, _ := v.Int64()
			return n != 0
		case float64:
			return v != 0
		}
	}
	return false
}

// Map is the first key holding an object or a string that decodes to one;
// never nil.
func Map(raw Object, keys ...string) Object {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case Object:
			return v
		case string:
			var decoded Object
			if json.Unmarshal([]byte(v), &decoded) == nil {
				return decoded
			}
		}
	}
	return Object{}
}

// MapOrFirstOfArray also accepts an array (or a string encoding one) and
// takes its first object; never nil.
func MapOrFirstOfArray(raw Object, keys ...string) Object {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case Object:
			return v
		case []any:
			if m := firstObject(v); m != nil {
				return m
			}
		case string:
			var decoded Object
			if json.Unmarshal([]byte(v), &decoded) == nil {
				return decoded
			}
			var list []any
			if json.Unmarshal([]byte(v), &list) == nil {
				if m := firstObject(list); m != nil {
					return m
				}
			}
		}
	}
	return Object{}
}

func firstObject(list []any) Object {
	for _, item := range list {
		if m, ok := item.(Object); ok {
			return m
		}
	}
	return nil
}

func Array(raw Object, keys ...string) []any {
	for _, key := range keys {
		if v, ok := Lookup(raw, key).([]any); ok {
			return v
		}
	}
	return nil
}

// Objects keeps the object items of list; never nil.
func Objects(list []any) []Object {
	out := make([]Object, 0, len(list))
	for _, item := range list {
		if m, ok := item.(Object); ok {
			out = append(out, m)
		}
	}
	return out
}

func StringSlice(raw Object, keys ...string) []string {
	for _, key := range keys {
		switch v := Lookup(raw, key).(type) {
		case []any:
			out := make([]string, 0, len(v))
			for _, item := range v {
				if s := String(Object{"v": item}, "v"); s != "" {
					out = append(out, s)
				}
			}
			return out
		case string:
			var decoded []string
			if json.Unmarshal([]byte(v), &decoded) == nil {
				return decoded
			}
			if s := strings.TrimSpace(v); s != "" {
				return []string{s}
			}
		}
	}
	return nil
}

// Clone is a shallow copy; never nil.
func Clone(raw Object) Object {
	out := make(Object, len(raw))
	for k, v := range raw {
		out[k] = v
	}
	return out
}

// SetDefault sets key to the first non-blank value when key has no string yet.
func SetDefault(raw Object, key string, values ...string) {
	if raw == nil || String(raw, key) != "" {
		return
	}
	if v := FirstNonEmpty(values...); v != "" {
		raw[key] = v
	}
}
