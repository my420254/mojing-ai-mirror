package chat

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"strings"
	"time"

	"github.com/google/uuid"
)

func hashShort(value string) string {
	sum := sha256.Sum256([]byte(value))
	return hex.EncodeToString(sum[:])[:12]
}

func randomToken() string {
	buf := make([]byte, 24)
	if _, err := rand.Read(buf); err != nil {
		return strings.ReplaceAll(uuid.NewString(), "-", "")
	}
	return hex.EncodeToString(buf)
}

func nullText(value string) any {
	value = strings.TrimSpace(value)
	if value == "" {
		return nil
	}
	return value
}

func firstText(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func isoTime(t time.Time) any {
	if t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}

func isoTimePtr(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}

func sessionTypeCode(sessionType string) int {
	switch strings.TrimSpace(sessionType) {
	case "skin_diary":
		return 3
	case "deep_report":
		return 2
	case "hardware_dialogue":
		return 1
	default:
		return 0
	}
}

func sessionTypeFromCode(code int) string {
	switch code {
	case 1:
		return "hardware_dialogue"
	case 2:
		return "deep_report"
	case 3:
		return "skin_diary"
	default:
		return "app_chat"
	}
}

func reverseMessages(messages []map[string]any) []map[string]any {
	out := append([]map[string]any(nil), messages...)
	for left, right := 0, len(out)-1; left < right; left, right = left+1, right-1 {
		out[left], out[right] = out[right], out[left]
	}
	return out
}
