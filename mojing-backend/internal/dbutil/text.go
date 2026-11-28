// Package dbutil provides shared SQL/text helper functions across backend modules.
package dbutil

import "strings"

// NullText trims value and returns nil when empty so PostgreSQL writes SQL NULL.
func NullText(value string) any {
	value = strings.TrimSpace(value)
	if value == "" {
		return nil
	}
	return value
}

// FirstText returns the first non-blank trimmed string from values, or "".
func FirstText(values ...string) string {
	for _, v := range values {
		if trimmed := strings.TrimSpace(v); trimmed != "" {
			return trimmed
		}
	}
	return ""
}
