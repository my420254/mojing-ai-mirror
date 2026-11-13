// Package upstream calls the external content services (skin processor, skin
// diary, deep research, skin vault) that the app API reads through. Errors
// carry HotGo's codes, so the mini program sees the same messages, except
// that a transport failure never exposes the service address.
package upstream

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/jsonx"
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
	Service string
	Code    string
	BaseURL string
	HTTP    *http.Client
	Logger  *slog.Logger
}

func New(service, code, baseURL string, timeout time.Duration, logger *slog.Logger) *Client {
	return &Client{
		Service: service,
		Code:    code,
		BaseURL: strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		HTTP:    &http.Client{Timeout: timeout},
		Logger:  logger,
	}
}

// Configured is false without a base URL; callers answer <CODE>_BASE_URL_REQUIRED.
func (c *Client) Configured() bool { return c != nil && c.BaseURL != "" }

func (c *Client) NotConfigured() error { return httpx.Business(c.Code + "_BASE_URL_REQUIRED") }

// GetJSON GETs path?query and decodes an object with UseNumber. A 404 becomes
// NotFound(notFound).
func (c *Client) GetJSON(ctx context.Context, path string, query url.Values, notFound string) (jsonx.Object, error) {
	endpoint := c.BaseURL + path
	if len(query) > 0 {
		endpoint += "?" + query.Encode()
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	start := time.Now()
	out, outcome, err := c.do(req, notFound)
	requests.WithLabelValues(c.Service, outcome).Inc()
	latency.WithLabelValues(c.Service).Observe(time.Since(start).Seconds())
	return out, err
}

// GetJSONFallback tries each path in turn while the service answers 404, for
// services that moved an endpoint and still serve the old one somewhere.
func (c *Client) GetJSONFallback(ctx context.Context, paths []string, query url.Values, notFound string) (jsonx.Object, error) {
	var (
		raw jsonx.Object
		err error
	)
	for _, path := range paths {
		raw, err = c.GetJSON(ctx, path, query, notFound)
		if !IsNotFound(err) {
			break
		}
	}
	return raw, err
}

func IsNotFound(err error) bool {
	var e *httpx.Error
	return errors.As(err, &e) && e.Kind == httpx.NotFound("").Kind
}

func (c *Client) do(req *http.Request, notFound string) (jsonx.Object, string, error) {
	resp, err := c.HTTP.Do(req)
	if err != nil {
		if c.Logger != nil {
			c.Logger.WarnContext(req.Context(), "upstream unreachable", "service", c.Service, "path", req.URL.Path, "err", err)
		}
		return nil, "unreachable", httpx.Business(c.Code + "_REQUEST_FAILED")
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound {
		return nil, "not_found", httpx.NotFound(notFound)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, "bad_status", httpx.Business(fmt.Sprintf("%s_BAD_STATUS: status %d", c.Code, resp.StatusCode))
	}
	var raw jsonx.Object
	dec := json.NewDecoder(io.LimitReader(resp.Body, maxBody))
	dec.UseNumber()
	if err := dec.Decode(&raw); err != nil {
		return nil, "bad_json", httpx.Business(fmt.Sprintf("%s_BAD_JSON: %v", c.Code, err))
	}
	return raw, "ok", nil
}
