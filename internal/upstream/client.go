// Package upstream 封装对下游 Python 领域内容服务（skin_processor、skin_diary、
// skin_vault、deep_research、skin_photo_processor）的统一 HTTP 代理客户端。
//
// 在整体三端架构（微信小程序 <-> mojing-backend <-> mojing_agent / Python 领域服务）中，
// 本包承担「防腐层 + 熔断保护 + 协议兼容」职责：
//  1. 响应校验与错误收敛：将下游 HTTP 状态码、传输异常、非法 JSON 统一映射为兼容
//     原 HotGo 网关的 httpx.Error 业务错误码，确保小程序端看到一致的错误提示，且在
//     网络不可达时绝不向外泄漏内网服务地址（IP/端口/域名）。
//  2. 熔断与可观测性：基于 sony/gobreaker 实现按服务维度的熔断器（仅针对网络不可达
//     与 5xx 基础设施故障计数，避免 4xx 业务错误误触发熔断），并暴露 Prometheus 指标。
//  3. 历史数据结构兼容：下游服务历经多轮迭代，字段命名（snake_case/camelCase）与
//     结构形态存在差异（如 JSON 列有时以转义字符串返回），因此统一返回 gjson.Result
//     供上层领域模块按多路径候选策略灵活读取。
package upstream

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/sony/gobreaker/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

var (
	// requests 统计下游内容服务调用总量。
	// 标签 service 为服务标识（如 skin_processor），outcome 取值为：
	// ok（成功）、not_found（404）、bad_status（非2xx且非404）、
	// bad_json（响应体非合法JSON对象）、unreachable（网络/超时传输失败）、circuit_open（熔断拒绝）。
	requests = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_upstream_requests_total",
		Help: "Calls to external content services. outcome: ok, not_found, bad_status, bad_json, unreachable, circuit_open.",
	}, []string{"service", "outcome"})

	// latency 记录下游服务每次调用的耗时分布（单位：秒），包含正常返回与熔断快速失败。
	latency = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_upstream_request_duration_seconds",
		Help:    "Latency of calls to external content services.",
		Buckets: []float64{.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 20},
	}, []string{"service"})

	// circuitState 记录各下游服务当前熔断器状态（0=closed 闭合, 1=half_open 半开, 2=open 断开）。
	circuitState = promauto.NewGaugeVec(prometheus.GaugeOpts{
		Name: "mojing_upstream_circuit_state",
		Help: "Circuit breaker state for external upstreams (0=closed, 1=half_open, 2=open).",
	}, []string{"service"})

	// circuitTrips 累计下游服务熔断器触发跳闸（进入 Open 状态）的次数，用于告警。
	circuitTrips = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_upstream_circuit_trips_total",
		Help: "Number of times an external upstream circuit breaker tripped open.",
	}, []string{"service"})
)

// maxBody 限制单个下游 HTTP 响应体最大为 8 MiB（8 << 20 字节），
// 防止下游异常返回超大响应体导致网关进程内存暴涨（OOM）。
const maxBody = 8 << 20

// infraFailure 是用于标记“基础设施级故障”（网络不可达或 HTTP 5xx）的内部包装错误。
// 熔断器的 IsSuccessful 回调据此区分“基础设施故障”与“404/4xx 等业务错误”：
// 只有 infraFailure 会被记为熔断失败计数，业务参数错误不会把整个上游服务熔断。
type infraFailure struct {
	err error
}

// Error 实现标准 error 接口，透传内部错误描述。
func (e *infraFailure) Error() string { return e.err.Error() }

// Unwrap 支持 errors.Is / errors.As 解包底层业务错误。
func (e *infraFailure) Unwrap() error { return e.err }

// Client 表示面向单个下游内容服务的 HTTP 代理客户端。
// code 用于拼接标准化业务错误码前缀，例如 code="SKIN_PROCESSOR" 时，
// 非 2xx 响应会生成 "SKIN_PROCESSOR_BAD_STATUS: status xxx"。
type Client struct {
	service    string                                  // 服务名称（用于日志和 Prometheus service 标签）
	code       string                                  // 错误码前缀（全大写下划线，如 SKIN_VAULT）
	configured bool                                    // 是否已配置有效 BaseURL（未配置时拒绝发起真实调用）
	rest       *resty.Client                           // 底层 resty HTTP 客户端（含 BaseURL、超时与响应体大小上限）
	breaker    *gobreaker.CircuitBreaker[gjson.Result] // 针对基础设施故障的泛型熔断器
	logger     *slog.Logger                            // 结构化日志记录器，可为 nil
}

// New 创建一个下游服务代理客户端并初始化其专属熔断器与 Prometheus 指标。
//
// 参数说明：
//   - service: 服务名标识（如 "skin_processor"、"skin_diary"），用作指标标签与熔断器名称。
//   - code: 错误码前缀（如 "SKIN_PROCESSOR"），用于构造未配置/熔断/状态码错误码。
//   - baseURL: 下游服务基础地址；若为空字符串，Configured() 将返回 false。
//   - timeout: 单次上游调用超时时间；若 <= 0，在请求阶段默认兜底为 10 秒。
//   - logger: 结构化日志句柄（允许为 nil，内部会做空指针保护）。
func New(service, code, baseURL string, timeout time.Duration, logger *slog.Logger) *Client {
	// 初始化该服务在 Prometheus 中的熔断状态指标为 0（Closed）。
	circuitState.WithLabelValues(service).Set(0)
	cb := gobreaker.NewCircuitBreaker[gjson.Result](gobreaker.Settings{
		Name:        service,
		MaxRequests: 2,                // HalfOpen 状态下允许放行 2 个探测请求，均成功则恢复闭合
		Interval:    60 * time.Second, // Closed 状态下每 60 秒清零一次统计计数周期
		Timeout:     30 * time.Second, // Open 状态持续 30 秒后自动转入 HalfOpen 尝试恢复
		ReadyToTrip: func(counts gobreaker.Counts) bool {
			// 连续发生 5 次基础设施失败即触发熔断跳闸。
			return counts.ConsecutiveFailures >= 5
		},
		IsSuccessful: func(err error) bool {
			// 仅当错误为 *infraFailure（不可达或 5xx）时才视为熔断器口径的“失败”；
			// 404/400/409 等业务错误返回 true（不计入熔断失败）。
			var infra *infraFailure
			return !errors.As(err, &infra)
		},
		OnStateChange: func(name string, from, to gobreaker.State) {
			// 状态机切换时同步更新 Prometheus 指标，并在跳闸为 Open 时记录告警日志。
			switch to {
			case gobreaker.StateClosed:
				circuitState.WithLabelValues(name).Set(0)
			case gobreaker.StateHalfOpen:
				circuitState.WithLabelValues(name).Set(1)
			case gobreaker.StateOpen:
				circuitState.WithLabelValues(name).Set(2)
				circuitTrips.WithLabelValues(name).Inc()
				if logger != nil {
					logger.Warn("upstream circuit breaker opened", "service", name, "from", from.String())
				}
			}
		},
	})
	return &Client{
		service:    service,
		code:       code,
		configured: baseURL != "",
		rest: resty.New().
			SetBaseURL(baseURL).
			SetTimeout(timeout).
			SetHeader("Accept", "application/json").
			SetResponseBodyLimit(maxBody),
		breaker: cb,
		logger:  logger,
	}
}

// Configured 判断当前上游客户端是否已配置 BaseURL。
// 兼顾接收者为 nil 的防御性检查，未配置时业务 Handler 应直接返回 NotConfigured()。
func (c *Client) Configured() bool { return c != nil && c.configured }

// NotConfigured 返回服务未配置基地址时的标准业务错误（如 SKIN_PROCESSOR_BASE_URL_REQUIRED）。
func (c *Client) NotConfigured() error { return httpx.Business(c.code + "_BASE_URL_REQUIRED") }

// Request 描述一次下游 HTTP 调用参数。
//   - Path: 请求路径，支持 resty 的 `{name}` 占位符，由 PathParams 自动填充并做 URL 转义。
//   - PathParams: 路径占位符键值映射。
//   - Query: URL 查询参数。
//   - Body: POST/PATCH 等方法的请求体对象（resty 自动进行 JSON 序列化）。
//   - NotFound: 当下游返回 HTTP 404 时透出给前端的业务错误码/提示文案。
//   - MapError: 可选的错误重映射钩子，在非 404 的错误或传输失败时优先执行（例如将
//     deep_research 的 503 映射为中文“维护中”提示）；返回 nil 则回退默认错误码。
type Request struct {
	Path       string
	PathParams map[string]string
	Query      url.Values
	Body       any
	NotFound   string
	MapError   func(status int, body []byte, transport error) error
}

// Get 发起 HTTP GET 请求并返回解析后的 gjson.Result 对象。
func (c *Client) Get(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodGet, req)
}

// Post 发起带 JSON 请求体的 HTTP POST 请求（如批量查询、标记已读、创建/确认资源）。
func (c *Client) Post(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodPost, req)
}

// Patch 发起带 JSON 请求体的 HTTP PATCH 请求（局部字段更新）。
func (c *Client) Patch(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodPatch, req)
}

// Delete 发起 HTTP DELETE 请求。
func (c *Client) Delete(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodDelete, req)
}

// do 是所有 HTTP 方法的统一执行内核，负责：
//  1. 使用 context.WithoutCancel 隔离下游客户端（如微信小程序约 8s）的提前取消，
//     并叠加当前 upstream Client 自身的超时阈值，防止上游返回 200 后响应体在读取中途被截断导致 BAD_JSON。
//  2. 通过 gobreaker 熔断器包裹真实 HTTP 往返。
//  3. 统一上报请求次数与耗时 Prometheus 指标，并剥离内部 infraFailure 包装。
func (c *Client) do(ctx context.Context, method string, req Request) (gjson.Result, error) {
	// 小程序等前端通常在 8 秒左右主动断连取消请求；这里剥离父 ctx 的 cancel 信号，
	// 让下游读取沿用本客户端自身的超时时间，避免 200 响应体被中途截断进而误报 BAD_JSON。
	timeout := c.rest.GetClient().Timeout
	if timeout <= 0 {
		timeout = 10 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), timeout)
	defer cancel()

	start := time.Now()
	doc, err := c.breaker.Execute(func() (gjson.Result, error) {
		// 构造单次 resty 请求并注入上下文、路径参数与查询串。
		r := c.rest.R().
			SetContext(ctx).
			SetPathParams(req.PathParams).
			SetQueryParamsFromValues(req.Query)
		if req.Body != nil {
			r.SetBody(req.Body)
		}
		var (
			resp *resty.Response
			rErr error
		)
		// 按 HTTP 方法分发执行请求。
		switch method {
		case http.MethodPost:
			resp, rErr = r.Post(req.Path)
		case http.MethodPatch:
			resp, rErr = r.Patch(req.Path)
		case http.MethodDelete:
			resp, rErr = r.Delete(req.Path)
		default:
			resp, rErr = r.Get(req.Path)
		}
		// 解析响应状态与 JSON 对象，并获得 outcome 统计维度。
		resDoc, outcome, outErr := c.read(ctx, req, resp, rErr)
		requests.WithLabelValues(c.service, outcome).Inc()
		// 仅当传输不可达或下游返回 5xx 时，才包装为 infraFailure 触发熔断计数。
		if outErr != nil && (outcome == "unreachable" || (resp != nil && resp.StatusCode() >= http.StatusInternalServerError)) {
			return gjson.Result{}, &infraFailure{err: outErr}
		}
		return resDoc, outErr
	})
	// 若熔断器处于 Open 状态或 HalfOpen 并发配额已满，直接快速失败并返回 <CODE>_CIRCUIT_OPEN。
	if errors.Is(err, gobreaker.ErrOpenState) || errors.Is(err, gobreaker.ErrTooManyRequests) {
		requests.WithLabelValues(c.service, "circuit_open").Inc()
		latency.WithLabelValues(c.service).Observe(time.Since(start).Seconds())
		return gjson.Result{}, httpx.Business(c.code + "_CIRCUIT_OPEN")
	}
	// 还原被 infraFailure 包装的原始错误（可能是 MapError 映射后的业务错误或默认错误），不泄漏内部类型。
	var infra *infraFailure
	if errors.As(err, &infra) {
		err = infra.err
	}
	latency.WithLabelValues(c.service).Observe(time.Since(start).Seconds())
	return doc, err
}

// GetFirst 按顺序依次尝试 paths 中的多个 GET 路径：只要当前路径返回 404（IsNotFound），
// 就继续回退请求下一个路径；一旦命中成功或遇到非 404 错误（如 500/熔断/超时）立即停止并返回。
// 用于平滑兼容下游服务接口迁移期（例如新路径 /render-views 与旧路径 /service-contents 并存）。
func (c *Client) GetFirst(ctx context.Context, paths []string, req Request) (gjson.Result, error) {
	var (
		doc gjson.Result
		err error
	)
	for _, path := range paths {
		req.Path = path
		if doc, err = c.Get(ctx, req); !IsNotFound(err) {
			break
		}
	}
	return doc, err
}

// IsNotFound 判断错误是否为 upstream 产出的 httpx.NotFound 领域错误（Kind == "Not Found"）。
func IsNotFound(err error) bool {
	var e *httpx.Error
	return errors.As(err, &e) && e.Kind == httpx.NotFound("").Kind
}

// read 负责校验单次 resty 响应，返回：(解析后的 JSON 对象, Prometheus outcome 标签, 标准化错误)。
func (c *Client) read(ctx context.Context, req Request, resp *resty.Response, err error) (gjson.Result, string, error) {
	// 1. 传输层错误（连接拒绝、DNS 失败、读写超时等）：记录 Warn 日志但不将底层内网地址透传给前端。
	if err != nil {
		if c.logger != nil {
			c.logger.WarnContext(ctx, "upstream unreachable", "service", c.service, "path", req.Path, "err", err)
		}
		if req.MapError != nil {
			if mapped := req.MapError(0, nil, err); mapped != nil {
				return gjson.Result{}, "unreachable", mapped
			}
		}
		return gjson.Result{}, "unreachable", httpx.Business(c.code + "_REQUEST_FAILED")
	}
	body := resp.Body()
	status := resp.StatusCode()
	// 2. HTTP 状态码分流：404 转 NotFound，其余非 2xx 优先走 MapError，否则统一归为 <CODE>_BAD_STATUS。
	switch {
	case status == http.StatusNotFound:
		return gjson.Result{}, "not_found", httpx.NotFound(req.NotFound)
	case resp.IsError() || status < 200 || status >= 300:
		if req.MapError != nil {
			if mapped := req.MapError(status, body, nil); mapped != nil {
				return gjson.Result{}, "bad_status", mapped
			}
		}
		return gjson.Result{}, "bad_status", httpx.Business(fmt.Sprintf("%s_BAD_STATUS: status %d", c.code, status))
	}
	// 3. 响应体校验：必须为合法 JSON 且根节点是 JSON Object（拒绝数组、裸字符串或损坏 JSON）。
	doc := gjson.ParseBytes(body)
	if !gjson.ValidBytes(body) || !doc.IsObject() {
		return gjson.Result{}, "bad_json", httpx.Business(c.code + "_BAD_JSON")
	}
	return doc, "ok", nil
}
