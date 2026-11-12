package agent

import (
	"errors"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
)

var (
	calls = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_agent_calls_total",
		Help: "Calls to mojing_agent's internal API. outcome: ok, rejected, unreachable, invalid_response, not_configured, invalid_request; status is the HTTP status of a rejection, else empty.",
	}, []string{"action", "outcome", "status"})
	callDuration = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_agent_call_duration_seconds",
		Help:    "Latency of calls to mojing_agent, failures included.",
		Buckets: []float64{.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30},
	}, []string{"action"})
)

func observe(action string, err error, took time.Duration) {
	outcome, status := "ok", ""
	var rejected *RejectedError
	switch {
	case err == nil:
	case errors.As(err, &rejected):
		outcome, status = "rejected", strconv.Itoa(rejected.Status)
	case errors.Is(err, ErrUnreachable):
		outcome = "unreachable"
	case errors.Is(err, ErrInvalidResponse):
		outcome = "invalid_response"
	case errors.Is(err, ErrNotConfigured):
		outcome = "not_configured"
	default:
		outcome = "invalid_request"
	}
	calls.WithLabelValues(action, outcome, status).Inc()
	if outcome != "not_configured" && outcome != "invalid_request" {
		callDuration.WithLabelValues(action).Observe(took.Seconds())
	}
}
