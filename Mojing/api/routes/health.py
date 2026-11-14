"""Health check and Prometheus telemetry exporter (`Mojing.api.routes.health`).

Provides standard Kubernetes readiness/liveness probes and Prometheus OpenMetrics exposition:
- `/health`: Liveness probe for orchestration and load balancer checks.
- `/health/metrics` & `/metrics`: Prometheus scrape endpoint (text/plain) or JSON format.
"""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

router = APIRouter()


@router.get("/admin")
async def admin_redirect():
    return RedirectResponse(url="/admin/editor")


@router.get("/health")
async def health(request: Request):
    c = getattr(request.app.state, "container", None)
    return {
        "ok": True,
        "active_sessions": c.sessions.active_sessions if c and c.sessions else [],
    }


def _render_prometheus_metrics(
    active_sessions_count: int,
    limiter_stats: dict[str, Any],
    breaker_stats: dict[str, Any],
) -> str:
    """Format operational metrics into standard Prometheus OpenMetrics text format."""
    lines: list[str] = [
        "# HELP mojing_sessions_active Currently active sessions in memory",
        "# TYPE mojing_sessions_active gauge",
        f"mojing_sessions_active {active_sessions_count}",
    ]

    if limiter_stats:
        inflight = limiter_stats.get("current_inflight", 0)
        max_inflight = limiter_stats.get("max_global_inflight", 30)
        shed_threshold = limiter_stats.get("shed_threshold", 24)
        admitted = limiter_stats.get("total_admitted", 0)
        rejected = limiter_stats.get("total_rejected", 0)
        shedded = limiter_stats.get("total_shedded", 0)
        redis_conn = 1 if limiter_stats.get("redis_connected") else 0
        fallback_cnt = limiter_stats.get("redis_fallback_count", 0)

        lines.extend([
            "",
            "# HELP mojing_ratelimit_concurrent_inflight Currently in-flight agent invocations",
            "# TYPE mojing_ratelimit_concurrent_inflight gauge",
            f"mojing_ratelimit_concurrent_inflight {inflight}",
            "# HELP mojing_ratelimit_max_global_inflight Maximum allowed global concurrency",
            "# TYPE mojing_ratelimit_max_global_inflight gauge",
            f"mojing_ratelimit_max_global_inflight {max_inflight}",
            "# HELP mojing_ratelimit_shed_threshold Inflight threshold triggering low-priority shedding",
            "# TYPE mojing_ratelimit_shed_threshold gauge",
            f"mojing_ratelimit_shed_threshold {shed_threshold}",
            "# HELP mojing_ratelimit_admitted_total Total requests admitted by rate limiter",
            "# TYPE mojing_ratelimit_admitted_total counter",
            f"mojing_ratelimit_admitted_total {admitted}",
            "# HELP mojing_ratelimit_rejected_total Total requests rejected by rate limiter",
            "# TYPE mojing_ratelimit_rejected_total counter",
            f"mojing_ratelimit_rejected_total {rejected}",
            "# HELP mojing_ratelimit_shedded_total Total requests load-shedded due to high concurrency",
            "# TYPE mojing_ratelimit_shedded_total counter",
            f"mojing_ratelimit_shedded_total {shedded}",
            "# HELP mojing_ratelimit_redis_connected Status of Redis connection (1 = connected, 0 = fallback)",
            "# TYPE mojing_ratelimit_redis_connected gauge",
            f"mojing_ratelimit_redis_connected {redis_conn}",
            "# HELP mojing_ratelimit_redis_fallback_total Total times rate limiter fell back to in-memory",
            "# TYPE mojing_ratelimit_redis_fallback_total counter",
            f"mojing_ratelimit_redis_fallback_total {fallback_cnt}",
        ])

        rejection_reasons = limiter_stats.get("rejection_reasons", {})
        if rejection_reasons:
            lines.extend([
                "# HELP mojing_ratelimit_rejections_by_reason_total Rejections partitioned by reason",
                "# TYPE mojing_ratelimit_rejections_by_reason_total counter",
            ])
            for reason, count in rejection_reasons.items():
                lines.append(f'mojing_ratelimit_rejections_by_reason_total{{reason="{reason}"}} {count}')

    if breaker_stats:
        b_name = breaker_stats.get("name", "device_command")
        b_state = breaker_stats.get("state", "closed")
        b_calls = breaker_stats.get("total_calls", 0)
        b_trips = breaker_stats.get("total_trips", 0)
        b_fast_fails = breaker_stats.get("total_fast_fails", 0)
        b_fail_rate = breaker_stats.get("window_failure_rate", 0.0)
        b_win_calls = breaker_stats.get("window_calls", 0)
        b_win_fails = breaker_stats.get("window_failures", 0)

        lines.extend([
            "",
            "# HELP mojing_circuit_breaker_calls_total Cumulative calls through circuit breaker",
            "# TYPE mojing_circuit_breaker_calls_total counter",
            f'mojing_circuit_breaker_calls_total{{name="{b_name}"}} {b_calls}',
            "# HELP mojing_circuit_breaker_trips_total Cumulative trips to OPEN state",
            "# TYPE mojing_circuit_breaker_trips_total counter",
            f'mojing_circuit_breaker_trips_total{{name="{b_name}"}} {b_trips}',
            "# HELP mojing_circuit_breaker_fast_fails_total Requests rejected immediately in OPEN state",
            "# TYPE mojing_circuit_breaker_fast_fails_total counter",
            f'mojing_circuit_breaker_fast_fails_total{{name="{b_name}"}} {b_fast_fails}',
            "# HELP mojing_circuit_breaker_failure_rate Current failure rate in sliding window",
            "# TYPE mojing_circuit_breaker_failure_rate gauge",
            f'mojing_circuit_breaker_failure_rate{{name="{b_name}"}} {b_fail_rate:.4f}',
            "# HELP mojing_circuit_breaker_window_calls Calls currently in sliding window",
            "# TYPE mojing_circuit_breaker_window_calls gauge",
            f'mojing_circuit_breaker_window_calls{{name="{b_name}"}} {b_win_calls}',
            "# HELP mojing_circuit_breaker_window_failures Failures currently in sliding window",
            "# TYPE mojing_circuit_breaker_window_failures gauge",
            f'mojing_circuit_breaker_window_failures{{name="{b_name}"}} {b_win_fails}',
            "# HELP mojing_circuit_breaker_state Current state (1 = active state, 0 = inactive)",
            "# TYPE mojing_circuit_breaker_state gauge",
            f'mojing_circuit_breaker_state{{name="{b_name}",state="closed"}} {1 if b_state == "closed" else 0}',
            f'mojing_circuit_breaker_state{{name="{b_name}",state="open"}} {1 if b_state == "open" else 0}',
            f'mojing_circuit_breaker_state{{name="{b_name}",state="half_open"}} {1 if b_state == "half_open" else 0}',
        ])

    lines.append("")
    return "\n".join(lines)


@router.get("/health/metrics")
@router.get("/metrics")
async def health_metrics(request: Request):
    """Expose live telemetry snapshot of rate limiting, circuit breaker, and concurrency.

    Default response is standard Prometheus text format (`text/plain; version=0.0.4; charset=utf-8`).
    JSON format is returned if requested via `?format=json` or `Accept: application/json`.
    """
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    limiter_stats = rate_limiter.get_metrics() if rate_limiter else {}

    try:
        from Mojing.tools.device_command import get_device_circuit_breaker
        breaker_stats = get_device_circuit_breaker().get_metrics()
    except Exception:
        breaker_stats = {}

    c = getattr(request.app.state, "container", None)
    active_sessions_count = len(c.sessions.active_sessions) if c and c.sessions else 0

    format_param = request.query_params.get("format", "").lower()
    accept_header = request.headers.get("accept", "").lower()

    if format_param == "json" or "application/json" in accept_header:
        return JSONResponse({
            "ok": True,
            "service": "mojing_agent",
            "active_sessions_count": active_sessions_count,
            "rate_limiter": limiter_stats,
            "circuit_breaker": breaker_stats,
        })

    # Return standard Prometheus OpenMetrics text format
    prom_text = _render_prometheus_metrics(active_sessions_count, limiter_stats, breaker_stats)
    try:
        from Mojing.infra.llm_obs import render_prometheus
        prom_text = prom_text + render_prometheus()
    except Exception:
        pass
    return Response(
        content=prom_text,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
