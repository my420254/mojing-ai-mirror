"""健康检查与 Prometheus 运行时指标暴露模块(''Mojing.api.routes.health'')。

提供标准的 Kubernetes 存活/就绪探针及多格式指标导出接口：
- ''/health''：供容器编排与负载均衡使用的服务存活探针
- ''/health/metrics'' 与 ''/metrics''：Prometheus 抓取端点(支持标准 text/plain 或 JSON 格式)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

router = APIRouter()


@router.get("/health")
async def health(request: Request):
    c = getattr(request.app.state, "container", None)
    return {
        "ok": True,
        "active_sessions": c.sessions.active_sessions if c and c.sessions else [],
    }


class _RuntimeSnapshotCollector:
    """Prometheus 自定义采集器(Collector)，按抓取请求实时采集限流、熔断与并发快照。"""

    def __init__(
        self,
        active_sessions_count: int,
        limiter_stats: dict[str, Any],
        breaker_stats: dict[str, Any],
    ) -> None:
        self._active_sessions = active_sessions_count
        self._limiter = limiter_stats
        self._breaker = breaker_stats

    def collect(self):
        sessions_g = GaugeMetricFamily(
            "mojing_sessions_active",
            "Currently active sessions in memory",
        )
        sessions_g.add_metric([], self._active_sessions)
        yield sessions_g

        if self._limiter:
            for metric_name, key, help_text, is_counter in (
                (
                    "mojing_ratelimit_concurrent_inflight",
                    "current_inflight",
                    "Currently in-flight agent invocations",
                    False,
                ),
                (
                    "mojing_ratelimit_max_global_inflight",
                    "max_global_inflight",
                    "Maximum allowed global concurrency",
                    False,
                ),
                (
                    "mojing_ratelimit_shed_threshold",
                    "shed_threshold",
                    "Inflight threshold triggering low-priority shedding",
                    False,
                ),
                (
                    "mojing_ratelimit_admitted",
                    "total_admitted",
                    "Total requests admitted by rate limiter",
                    True,
                ),
                (
                    "mojing_ratelimit_rejected",
                    "total_rejected",
                    "Total requests rejected by rate limiter",
                    True,
                ),
                (
                    "mojing_ratelimit_shedded",
                    "total_shedded",
                    "Total requests load-shedded due to high concurrency",
                    True,
                ),
                (
                    "mojing_ratelimit_redis_fallback",
                    "redis_fallback_count",
                    "Total times rate limiter fell back to in-memory",
                    True,
                ),
            ):
                val = self._limiter.get(key, 0)
                family = (
                    CounterMetricFamily(metric_name, help_text)
                    if is_counter
                    else GaugeMetricFamily(metric_name, help_text)
                )
                family.add_metric([], val)
                yield family

            redis_g = GaugeMetricFamily(
                "mojing_ratelimit_redis_connected",
                "Status of Redis connection (1 = connected, 0 = fallback)",
            )
            redis_g.add_metric([], 1 if self._limiter.get("redis_connected") else 0)
            yield redis_g

            reasons = self._limiter.get("rejection_reasons") or {}
            if reasons:
                reason_c = CounterMetricFamily(
                    "mojing_ratelimit_rejections_by_reason",
                    "Rejections partitioned by reason",
                    labels=["reason"],
                )
                for reason, count in reasons.items():
                    reason_c.add_metric([str(reason)], count)
                yield reason_c

        if self._breaker:
            b_name = str(self._breaker.get("name", "device_command"))
            b_state = str(self._breaker.get("state", "closed"))
            for metric_name, key, help_text, is_counter in (
                (
                    "mojing_circuit_breaker_calls",
                    "total_calls",
                    "Cumulative calls through circuit breaker",
                    True,
                ),
                (
                    "mojing_circuit_breaker_trips",
                    "total_trips",
                    "Cumulative trips to OPEN state",
                    True,
                ),
                (
                    "mojing_circuit_breaker_fast_fails",
                    "total_fast_fails",
                    "Requests rejected immediately in OPEN state",
                    True,
                ),
                (
                    "mojing_circuit_breaker_failure_rate",
                    "window_failure_rate",
                    "Current failure rate in sliding window",
                    False,
                ),
                (
                    "mojing_circuit_breaker_window_calls",
                    "window_calls",
                    "Calls currently in sliding window",
                    False,
                ),
                (
                    "mojing_circuit_breaker_window_failures",
                    "window_failures",
                    "Failures currently in sliding window",
                    False,
                ),
            ):
                val = self._breaker.get(key, 0)
                family = (
                    CounterMetricFamily(metric_name, help_text, labels=["name"])
                    if is_counter
                    else GaugeMetricFamily(metric_name, help_text, labels=["name"])
                )
                family.add_metric([b_name], val)
                yield family

            state_g = GaugeMetricFamily(
                "mojing_circuit_breaker_state",
                "Current state (1 = active state, 0 = inactive)",
                labels=["name", "state"],
            )
            for st in ("closed", "open", "half_open"):
                state_g.add_metric([b_name, st], 1 if b_state == st else 0)
            yield state_g


def _render_prometheus_metrics(
    active_sessions_count: int,
    limiter_stats: dict[str, Any],
    breaker_stats: dict[str, Any],
) -> str:
    """使用官方 ''prometheus_client'' 序列化运行时监控指标文本。"""
    registry = CollectorRegistry()
    registry.register(
        _RuntimeSnapshotCollector(active_sessions_count, limiter_stats, breaker_stats)
    )
    return generate_latest(registry).decode("utf-8")


@router.get("/health/metrics")
@router.get("/metrics")
async def health_metrics(request: Request):
    """暴露限流桶、熔断器状态与会话并发数的实时遥测快照。

    默认返回标准 Prometheus Exposition 文本格式；当传入 ''?format=json'' 或
    请求头 ''Accept: application/json'' 时返回结构化 JSON 格式以便调试排障。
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
        return JSONResponse(
            {
                "ok": True,
                "service": "mojing_agent",
                "active_sessions_count": active_sessions_count,
                "rate_limiter": limiter_stats,
                "circuit_breaker": breaker_stats,
            }
        )

    prom_text = _render_prometheus_metrics(
        active_sessions_count, limiter_stats, breaker_stats
    )
    try:
        from Mojing.infra.llm_obs import render_prometheus

        prom_text = prom_text + render_prometheus()
    except Exception as exc:
        logger.warning("health metrics render_prometheus failed: {}", exc)
    return Response(content=prom_text, media_type=CONTENT_TYPE_LATEST)
