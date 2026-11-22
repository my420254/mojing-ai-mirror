// Package agent 负责 mojing-backend 与 mojing_agent 之间的内部 HTTP / SSE 通信桥接。
// 本文件（metrics.go）集中定义并上报调用 mojing_agent 内部 API 的 Prometheus 监控指标。
package agent

import (
	"errors"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
)

var (
	// calls 统计调用 mojing_agent 内部接口的总次数（Counter 计数器）。
	// 维度标签（labels）：
	//   - action: 动作类型（如 "retry"、"cancel"、"journey_event"）。
	//   - outcome: 结果分类，取值为 ok / rejected / unreachable / invalid_response / not_configured / invalid_request。
	//   - status: 当 outcome 为 rejected 时记录 HTTP 状态码字符串，其余情况为空字符串 ""（控制基数，避免标签爆炸）。
	calls = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_agent_calls_total",
		Help: "Calls to mojing_agent's internal API. outcome: ok, rejected, unreachable, invalid_response, not_configured, invalid_request; status is the HTTP status of a rejection, else empty.",
	}, []string{"action", "outcome", "status"})

	// callDuration 统计调用 mojing_agent 的耗时分布（Histogram 直方图，单位：秒）。
	// 桶边界从 10ms 到 30s，覆盖本地快速响应及长耗时失败场景，用于计算 P50/P95/P99 延迟。
	callDuration = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_agent_call_duration_seconds",
		Help:    "Latency of calls to mojing_agent, failures included.",
		Buckets: []float64{.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30},
	}, []string{"action"})
)

// observe 在每次调用 mojing_agent 内部任务/旅程接口结束后记录指标。
// 参数：
//   - action: 操作名称（retry / cancel / journey_event）。
//   - err: 调用返回的错误（nil 表示成功）。
//   - took: 本次调用耗时。
//
// 关键设计：使用 errors.As / errors.Is 解包哨兵错误与结构化错误，
// 且将本地参数校验失败（invalid_request）与未配置（not_configured）排除出耗时直方图，
// 防止 0ms 的本地短路请求拉低真实网络调用的 P95/P99 延迟分位数。
func observe(action string, err error, took time.Duration) {
	// 默认视为成功且无拒绝状态码。
	outcome, status := "ok", ""
	var rejected *RejectedError
	switch {
	case err == nil:
		// 调用成功，保留默认值 outcome="ok", status=""。
	case errors.As(err, &rejected):
		// 对端返回非 2xx HTTP 状态码（如 409 冲突、500 内部错误），记录具体状态码便于告警分流。
		outcome, status = "rejected", strconv.Itoa(rejected.Status)
	case errors.Is(err, ErrUnreachable):
		// 传输层失败（超时、连接拒绝、EOF 等），对端状态不确定。
		outcome = "unreachable"
	case errors.Is(err, ErrInvalidResponse):
		// 对端返回 200 但响应 JSON 缺少关键字段（如 task_id 或 stage_after）。
		outcome = "invalid_response"
	case errors.Is(err, ErrNotConfigured):
		// 服务未配置 baseURL 或鉴权 token，属于本地降级/未启用分支。
		outcome = "not_configured"
	default:
		// 兜底归类为本地参数校验失败（如空 userID、超长 idempotencyKey）。
		outcome = "invalid_request"
	}
	// 上报调用次数计数器（所有分支均计数，便于观测参数异常或未配置比例）。
	calls.WithLabelValues(action, outcome, status).Inc()
	// 仅当请求真实尝试跨网通信（或至少通过了本地校验和配置检查）时才计入耗时直方图。
	if outcome != "not_configured" && outcome != "invalid_request" {
		callDuration.WithLabelValues(action).Observe(took.Seconds())
	}
}
