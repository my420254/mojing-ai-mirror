// Package platform 封装进程级共享基础设施客户端与可观测性原语：
// 1. 结构化 JSON 日志器及基于 context 的 trace_id 自动注入（log.go）；
// 2. 全局唯一的 PostgreSQL pgxpool 连接池与事务辅助器（postgres.go）；
// 3. 全局唯一的 go-redis 客户端连接池（redis.go）。
package platform

import (
	"context"
	"io"
	"log/slog"

	slogctx "github.com/veqryn/slog-context"
)

// traceKey 是用于在 context.Context 中安全存取 trace_id 的非导出空结构体键，避免与第三方包 key 冲突。
type traceKey struct{}

// WithTraceID puts the trace id on ctx, for TraceID and as a trace_id
// attribute on every log line written with ctx.
// WithTraceID 将全链路追踪 ID 同时写入：
// 1. context.WithValue（供业务代码通过 TraceID(ctx) 读取并回填到响应信封的 trace_id / traceID 字段）；
// 2. slogctx.Prepend（供 slog-context 包装的 JSON 日志器在调用 InfoContext/WarnContext/ErrorContext 时自动附带 "trace_id" 字段）。
func WithTraceID(ctx context.Context, traceID string) context.Context {
	return slogctx.Prepend(context.WithValue(ctx, traceKey{}, traceID), "trace_id", traceID)
}

// TraceID 从 ctx 中提取当前请求/任务的追踪 ID；未注入时返回空字符串。
func TraceID(ctx context.Context) string {
	id, _ := ctx.Value(traceKey{}).(string)
	return id
}

// NewLogger returns a JSON logger that adds the attributes stored on the
// context (trace_id).
// NewLogger 构建输出 JSON 格式到指定 io.Writer（通常为 os.Stdout）的 slog.Logger，
// 并使用 slogctx.NewHandler 包装以自动提取 context 中的日志上下文属性。
func NewLogger(w io.Writer) *slog.Logger {
	return slog.New(slogctx.NewHandler(slog.NewJSONHandler(w, nil), nil))
}
