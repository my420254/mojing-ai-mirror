package platform

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

func TestLoggerAddsTraceIDFromContext(t *testing.T) {
	var buf bytes.Buffer
	logger := NewLogger(&buf)
	logger.InfoContext(WithTraceID(context.Background(), "trace-123"), "hello")
	if !strings.Contains(buf.String(), `"trace_id":"trace-123"`) {
		t.Fatalf("log = %s", buf.String())
	}
}
