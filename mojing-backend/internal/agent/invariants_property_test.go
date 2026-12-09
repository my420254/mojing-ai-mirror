package agent

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"testing/quick"
	"time"
	"unicode/utf8"
)

// TestDrainUTF8ChunkProperty 固化不变量 I4：
// 任意合法 UTF-8 字符串（含中文、Emoji、多字节字符）按任意字节切分喂入 drainUTF8Chunk，
// 拼接结果必须与原字符串逐字节相等，零 U+FFFD 截断损坏。
func TestDrainUTF8ChunkProperty(t *testing.T) {
	prop := func(raw string, step uint8) bool {
		if !utf8.ValidString(raw) {
			return true
		}
		chunkSize := int(step%7) + 1
		data := []byte(raw)
		var pending []byte
		var out strings.Builder
		for i := 0; i < len(data); i += chunkSize {
			end := min(i+chunkSize, len(data))
			out.WriteString(drainUTF8Chunk(&pending, data[i:end]))
		}
		if len(pending) != 0 {
			return false
		}
		return out.String() == raw
	}
	if err := quick.Check(prop, &quick.Config{MaxCount: 300}); err != nil {
		t.Fatalf("drainUTF8Chunk UTF-8 boundary property failed: %v", err)
	}
}

// TestStreamPropagatesTenantAndTraceHeaders 固化不变量 I5：
// IngressClient.Stream 必须向 mojing_agent 透传 X-Tenant-Key、X-Trace-Id 与 W3C traceparent。
func TestStreamPropagatesTenantAndTraceHeaders(t *testing.T) {
	var gotTenant, gotTrace, gotTraceparent string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotTenant = r.Header.Get("X-Tenant-Key")
		gotTrace = r.Header.Get("X-Trace-Id")
		gotTraceparent = r.Header.Get("traceparent")
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = w.Write([]byte("data: {\"type\":\"token\",\"content\":\"hi\"}\n\n"))
	}))
	defer srv.Close()

	client := NewIngressClient(srv.URL, 3*time.Second)
	traceID := "01a25ad8-cc3a-78fd-b0fe-967eea0d1234"
	_, err := client.Stream(context.Background(), IngressRequest{
		TenantKey: "user-tenant-42",
		SessionID: "sess-1",
		Message:   "hello",
		TraceID:   traceID,
	}, func([]byte) error { return nil })
	if err != nil {
		t.Fatalf("Stream failed: %v", err)
	}
	if gotTenant != "user-tenant-42" {
		t.Fatalf("expected X-Tenant-Key=user-tenant-42, got %q", gotTenant)
	}
	if gotTrace != traceID {
		t.Fatalf("expected X-Trace-Id=%q, got %q", traceID, gotTrace)
	}
	if !strings.HasPrefix(gotTraceparent, "00-") {
		t.Fatalf("expected valid W3C traceparent, got %q", gotTraceparent)
	}
}
