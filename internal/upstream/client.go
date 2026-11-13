// Package upstream calls the external content services (skin processor, skin
// diary, deep research, skin vault) that the app API reads through. Errors
// carry HotGo's codes, so the mini program sees the same messages, except
// that a transport failure never exposes the service address.
//
// Answers are returned as gjson documents: the services' records come in
// several historical shapes (fields renamed between versions, JSON columns
// sometimes sent as strings), and callers read them with gjson paths.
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
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

var (
	requests = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_upstream_requests_total",
		Help: "Calls to external content services. outcome: ok, not_found, bad_status, bad_json, unreachable.",
	}, []string{"service", "outcome"})
	latency = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_upstream_request_duration_seconds",
		Help:    "Latency of calls to external content services.",
		Buckets: []float64{.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 20},
	}, []string{"service"})
)

const maxBody = 8 << 20

// Client is one service. Code prefixes its error codes, e.g. SKIN_PROCESSOR
// gives SKIN_PROCESSOR_BAD_STATUS.
type Client struct {
	service, code string
	configured    bool
	rest          *resty.Client
	logger        *slog.Logger
}

func New(service, code, baseURL string, timeout time.Duration, logger *slog.Logger) *Client {
	return &Client{
		service:    service,
		code:       code,
		configured: baseURL != "",
		rest: resty.New().
			SetBaseURL(baseURL).
			SetTimeout(timeout).
			SetHeader("Accept", "application/json").
			SetResponseBodyLimit(maxBody),
		logger: logger,
	}
}

// Configured is false without a base URL; callers answer NotConfigured.
func (c *Client) Configured() bool { return c != nil && c.configured }

func (c *Client) NotConfigured() error { return httpx.Business(c.code + "_BASE_URL_REQUIRED") }

// Request is one call. Path may hold {name} placeholders filled, escaped, from
// PathParams. A 404 answers NotFound(NotFound). Body is JSON-encoded for
// POST/PATCH. MapError, when set, remaps non-404 failures (e.g. deep research
// maintenance) before the default <CODE>_BAD_STATUS / _REQUEST_FAILED.
type Request struct {
	Path       string
	PathParams map[string]string
	Query      url.Values
	Body       any
	NotFound   string
	MapError   func(status int, body []byte, transport error) error
}

func (c *Client) Get(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodGet, req)
}

// Post is Get with a JSON body (mark-read, mutations).
func (c *Client) Post(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodPost, req)
}

func (c *Client) Patch(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodPatch, req)
}

func (c *Client) Delete(ctx context.Context, req Request) (gjson.Result, error) {
	return c.do(ctx, http.MethodDelete, req)
}

func (c *Client) do(ctx context.Context, method string, req Request) (gjson.Result, error) {
	// Callers (mini program) often cancel around 8s; keep the upstream read on
	// the client's own timeout so a cancelled parent does not turn a 200 into
	// BAD_JSON from a truncated body.
	timeout := c.rest.GetClient().Timeout
	if timeout <= 0 {
		timeout = 10 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), timeout)
	defer cancel()

	start := time.Now()
	r := c.rest.R().
		SetContext(ctx).
		SetPathParams(req.PathParams).
		SetQueryParamsFromValues(req.Query)
	if req.Body != nil {
		r.SetBody(req.Body)
	}
	var (
		resp *resty.Response
		err  error
	)
	switch method {
	case http.MethodPost:
		resp, err = r.Post(req.Path)
	case http.MethodPatch:
		resp, err = r.Patch(req.Path)
	case http.MethodDelete:
		resp, err = r.Delete(req.Path)
	default:
		resp, err = r.Get(req.Path)
	}
	doc, outcome, err := c.read(ctx, req, resp, err)
	requests.WithLabelValues(c.service, outcome).Inc()
	latency.WithLabelValues(c.service).Observe(time.Since(start).Seconds())
	return doc, err
}

// GetFirst tries each path in turn while the service answers 404, for
// services that moved an endpoint and still serve the old one.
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

func IsNotFound(err error) bool {
	var e *httpx.Error
	return errors.As(err, &e) && e.Kind == httpx.NotFound("").Kind
}

func (c *Client) read(ctx context.Context, req Request, resp *resty.Response, err error) (gjson.Result, string, error) {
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
	doc := gjson.ParseBytes(body)
	if !gjson.ValidBytes(body) || !doc.IsObject() {
		return gjson.Result{}, "bad_json", httpx.Business(c.code + "_BAD_JSON")
	}
	return doc, "ok", nil
}
