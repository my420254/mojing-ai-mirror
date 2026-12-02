package dbutil

import (
	"crypto/rand"
	"encoding/hex"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
)

// NullUUID converts blank UUID text to nil so PostgreSQL receives SQL NULL.
func NullUUID(value string) any {
	trimmed := strings.TrimSpace(value)
	if trimmed == "" {
		return nil
	}
	return trimmed
}

// ISOTime formats a non-zero time as UTC RFC3339Nano, returning nil for zero values.
func ISOTime(t time.Time) any {
	if t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}

// ISOTimePtr formats an optional *time.Time pointer as UTC RFC3339Nano, returning nil when nil or zero.
func ISOTimePtr(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}

// RandomHexToken returns 2*byteLen lowercase hex characters from crypto/rand, falling back to UUIDv4 on entropy errors.
func RandomHexToken(byteLen int) string {
	if byteLen <= 0 {
		byteLen = 16
	}
	buf := make([]byte, byteLen)
	if _, err := rand.Read(buf); err != nil {
		slog.Warn("dbutil crypto/rand.Read failed, falling back to UUIDv4", "err", err)
		return strings.ReplaceAll(uuid.Must(uuid.NewV7()).String(), "-", "")
	}
	return hex.EncodeToString(buf)
}

// StringField safely extracts and trims a string value from a dynamic map.
func StringField(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	s, _ := m[key].(string)
	return strings.TrimSpace(s)
}

// Int64Field safely coerces numeric/string map fields into int64, returning 0 on missing or invalid entries.
func Int64Field(m map[string]any, key string) int64 {
	if m == nil {
		return 0
	}
	switch v := m[key].(type) {
	case float64:
		return int64(v)
	case int:
		return int64(v)
	case int64:
		return v
	case string:
		n, err := strconv.ParseInt(strings.TrimSpace(v), 10, 64)
		if err != nil {
			return 0
		}
		return n
	default:
		return 0
	}
}
