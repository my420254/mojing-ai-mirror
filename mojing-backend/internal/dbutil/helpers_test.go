package dbutil

import (
	"testing"
	"time"
)

func TestDbutilSharedHelpers(t *testing.T) {
	if NullText("  ") != nil || NullText(" abc ") != "abc" {
		t.Fatalf("unexpected NullText behavior")
	}
	if NullUUID("  ") != nil || NullUUID("1111-2222") != "1111-2222" {
		t.Fatalf("unexpected NullUUID behavior")
	}
	if ISOTime(time.Time{}) != nil || ISOTimePtr(nil) != nil {
		t.Fatalf("zero/nil time must return nil")
	}
	now := time.Date(2026, 11, 22, 10, 0, 0, 0, time.FixedZone("UTC+8", 8*3600))
	if got := ISOTimePtr(&now); got != "2026-11-22T02:00:00Z" {
		t.Fatalf("expected UTC RFC3339Nano, got %v", got)
	}
	if tok := RandomHexToken(16); len(tok) != 32 {
		t.Fatalf("expected 32 hex chars, got %d", len(tok))
	}
	m := map[string]any{"s": " hello ", "n_float": float64(42), "n_str": " 99 "}
	if StringField(m, "s") != "hello" || StringField(nil, "s") != "" {
		t.Fatalf("unexpected StringField behavior")
	}
	if Int64Field(m, "n_float") != 42 || Int64Field(m, "n_str") != 99 || Int64Field(m, "missing") != 0 {
		t.Fatalf("unexpected Int64Field behavior")
	}
}
