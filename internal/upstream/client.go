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

// Request is one GET. Path may hold {name} placeholders filled, escaped, from
// PathParams. A 404 answers NotFound(NotFound).
type Request struct {
	Path       string
	PathParams map[string]string
	Query      url.Values
	NotFound   string
}

func (c *Client) Get(ctx context.Context, req Request) (gjson.Result, error) {
	start := time.Now()
	resp, err := c.rest.R().
		SetContext(ctx).
		SetPathParams(req.PathParams).
		SetQueryParamsFromValues(req.Query).
		Get(req.Path)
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
		return gjson.Result{}, "unreachable", httpx.Business(c.code + "_REQUEST_FAILED")
	}
	switch status := resp.StatusCode(); {
	case status == http.StatusNotFound:
		return gjson.Result{}, "not_found", httpx.NotFound(req.NotFound)
	case resp.IsError() || status < 200 || status >= 300:
		return gjson.Result{}, "bad_status", httpx.Business(fmt.Sprintf("%s_BAD_STATUS: status %d", c.code, status))
	}
	body := resp.Body()
	doc := gjson.ParseBytes(body)
	if !gjson.ValidBytes(body) || !doc.IsObject() {
		return gjson.Result{}, "bad_json", httpx.Business(c.code + "_BAD_JSON")
	}
	return doc, "ok", nil
}
