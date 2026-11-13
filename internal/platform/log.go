package platform

import (
	"context"
	"io"
	"log/slog"

	slogctx "github.com/veqryn/slog-context"
)

type traceKey struct{}

// WithTraceID puts the trace id on ctx, for TraceID and as a trace_id
// attribute on every log line written with ctx.
func WithTraceID(ctx context.Context, traceID string) context.Context {
	return slogctx.Prepend(context.WithValue(ctx, traceKey{}, traceID), "trace_id", traceID)
}

func TraceID(ctx context.Context) string {
	id, _ := ctx.Value(traceKey{}).(string)
	return id
}

// NewLogger returns a JSON logger that adds the attributes stored on the
// context (trace_id).
func NewLogger(w io.Writer) *slog.Logger {
	return slog.New(slogctx.NewHandler(slog.NewJSONHandler(w, nil), nil))
}
