from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

_TTFT_BUCKETS = (0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 15.0)
_REGISTRY = CollectorRegistry(auto_describe=True)
_pending: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "mojing_llm_pending", default=None
)
_turn_tool_stats: ContextVar[dict[str, int] | None] = ContextVar(
    "mojing_turn_tool_stats", default=None
)
_turn_spans: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "mojing_turn_spans", default=None
)

_LLM_CALLS = Counter(
    "mojing_llm_calls",
    "Model calls that returned a usage payload.",
    registry=_REGISTRY,
)
_INPUT_TOKENS = Counter(
    "mojing_llm_input_tokens",
    "Input tokens reported by the model provider.",
    registry=_REGISTRY,
)
_OUTPUT_TOKENS = Counter(
    "mojing_llm_output_tokens",
    "Output tokens reported by the model provider.",
    registry=_REGISTRY,
)
_CACHED_TOKENS = Counter(
    "mojing_llm_cached_tokens",
    "Input tokens served from the provider prefix cache.",
    registry=_REGISTRY,
)
_TTFT_SECONDS = Histogram(
    "mojing_llm_ttft_seconds",
    "Time from the provider request to the first stream event.",
    buckets=_TTFT_BUCKETS,
    registry=_REGISTRY,
)
_TOOL_CALLS = Counter(
    "mojing_agent_tool_calls",
    "Tool results observed in a dialogue turn.",
    labelnames=("tool",),
    registry=_REGISTRY,
)
_TURNS = Counter(
    "mojing_agent_turns",
    "Dialogue turns by outcome.",
    labelnames=("outcome",),
    registry=_REGISTRY,
)
_AB_EXPOSURES = Counter(
    "mojing_ab_exposures_total",
    "A/B experiment variant exposures.",
    labelnames=("experiment", "variant"),
    registry=_REGISTRY,
)
_AB_OUTCOMES = Counter(
    "mojing_ab_outcomes_total",
    "A/B experiment turn outcomes by variant.",
    labelnames=("experiment", "variant", "outcome"),
    registry=_REGISTRY,
)
_PREFIX_CACHE_REQUESTS = Counter(
    "mojing_prefix_cache_requests_total",
    "Request-level prefix cache lookups by lane and result (hit_l1, hit_l2, miss).",
    labelnames=("lane", "result"),
    registry=_REGISTRY,
)
_RAG_QUERIES = Counter(
    "mojing_rag_queries_total",
    "SkinVault RAG pre-retrieval queries by outcome (hit, empty, error).",
    labelnames=("result",),
    registry=_REGISTRY,
)
_RAG_LATENCY = Histogram(
    "mojing_rag_latency_seconds",
    "SkinVault RAG retrieval latency in seconds.",
    buckets=(0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5),
    registry=_REGISTRY,
)
_RAG_RERANK = Counter(
    "mojing_rag_rerank_total",
    "RAG Cross-Encoder rerank decisions (executed, skipped_high_confidence, skipped_small_pool, error).",
    labelnames=("outcome",),
    registry=_REGISTRY,
)
_EMBED_FALLBACKS = Counter(
    "mojing_embed_fallbacks_total",
    "Async local/remote semantic embedding fallbacks to lexical+Ebbinghaus (queue_timeout, exec_timeout, http_error, error).",
    labelnames=("reason",),
    registry=_REGISTRY,
)
_TOOL_RETRIES = Counter(
    "mojing_tool_retries_total",
    "Tool transient retries attempted by execution runtime.",
    labelnames=("tool", "reason"),
    registry=_REGISTRY,
)
_TOOL_FAILURES = Counter(
    "mojing_tool_failures_total",
    "Tool invocation failures recorded by execution runtime.",
    labelnames=("tool", "error_code"),
    registry=_REGISTRY,
)
_TOOL_UNCERTAIN_WRITES = Counter(
    "mojing_tool_uncertain_writes_total",
    "Write tool invocations locked in uncertain_after_timeout state.",
    labelnames=("tool",),
    registry=_REGISTRY,
)
_TOOL_IDEMPOTENT_REPLAYS = Counter(
    "mojing_tool_idempotent_replays_total",
    "Write tool calls served via succeeded idempotency replay without re-executing.",
    labelnames=("tool",),
    registry=_REGISTRY,
)
_OUTBOX_DLQ = Counter(
    "mojing_outbox_dlq_total",
    "Transactional outbox tasks routed to dead-letter topics.",
    labelnames=("task_type", "topic"),
    registry=_REGISTRY,
)
_KAFKA_DLQ_MESSAGES = Counter(
    "mojing_kafka_dlq_messages_total",
    "Kafka consumer messages diverted to dead-letter topics.",
    labelnames=("topic", "source"),
    registry=_REGISTRY,
)
_KAFKA_CONSUME_RETRIES = Counter(
    "mojing_kafka_consume_retries_total",
    "Transient retries inside Kafka status consumer before failing or DLQ routing.",
    labelnames=("topic",),
    registry=_REGISTRY,
)
_AB_TTFT = Histogram(
    "mojing_ab_ttft_seconds",
    "A/B experiment TTFT distribution by variant.",
    labelnames=("experiment", "variant"),
    buckets=_TTFT_BUCKETS,
    registry=_REGISTRY,
)
_AB_TOOL_EVENTS = Counter(
    "mojing_ab_tool_events_total",
    "A/B experiment guardrail tool and user-correction events.",
    labelnames=("experiment", "variant", "event"),
    registry=_REGISTRY,
)
_AB_PROXY_EVENTS = Counter(
    "mojing_ab_proxy_events_total",
    "A/B experiment business proxy events (user_correction, query_reformulation, turn_abandoned, thumbs_down, thumbs_up).",
    labelnames=("experiment", "variant", "event"),
    registry=_REGISTRY,
)


def open_turn() -> tuple[Token, Token, Token]:
    return (
        _pending.set([]),
        _turn_tool_stats.set({"calls": 0, "retries": 0, "failures": 0}),
        _turn_spans.set([]),
    )


def close_turn(tokens: tuple[Token, Token, Token] | None) -> None:
    if tokens is None:
        return
    t_pending, t_stats, t_spans = tokens
    _pending.reset(t_pending)
    _turn_tool_stats.reset(t_stats)
    _turn_spans.reset(t_spans)


def drain_turn() -> list[dict[str, Any]]:
    buf = _pending.get()
    if not buf:
        return []
    items = list(buf)
    buf.clear()
    return items


def drain_turn_spans() -> list[dict[str, Any]]:
    buf = _turn_spans.get()
    if not buf:
        return []
    items = list(buf)
    buf.clear()
    return items


def record_turn_span(
    *,
    name: str,
    as_type: str = "span",
    start_time_ns: int | None = None,
    end_time_ns: int | None = None,
    duration_ms: float | None = None,
    input_data: Any = None,
    output_data: Any = None,
    metadata: dict[str, Any] | None = None,
    level: str | None = None,
    status_message: str | None = None,
) -> None:
    buf = _turn_spans.get()
    if buf is None:
        return
    eff_duration = duration_ms
    if eff_duration is None and start_time_ns is not None and end_time_ns is not None:
        eff_duration = round(max(0.0, (end_time_ns - start_time_ns) / 1_000_000.0), 2)
    meta = dict(metadata or {})
    if eff_duration is not None and "duration_ms" not in meta:
        meta["duration_ms"] = eff_duration
    buf.append(
        {
            "name": name or "span",
            "as_type": as_type or "span",
            "start_time_ns": start_time_ns,
            "end_time_ns": end_time_ns,
            "duration_ms": eff_duration,
            "input_data": input_data,
            "output_data": output_data,
            "metadata": meta,
            "level": level,
            "status_message": status_message,
        }
    )


def drain_turn_tool_stats() -> dict[str, int]:
    stats = _turn_tool_stats.get()
    if not stats:
        return {"calls": 0, "retries": 0, "failures": 0}
    snapshot = dict(stats)
    stats.update({"calls": 0, "retries": 0, "failures": 0})
    return snapshot


def observe_generation(
    *,
    ttft_seconds: float | None,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    model: str,
    start_time_ns: int | None = None,
    end_time_ns: int | None = None,
    completion_start_time: Any = None,
    duration_ms: float | None = None,
    prompt_summary: Any = None,
    completion_summary: Any = None,
) -> None:
    inp = max(0, int(input_tokens))
    out = max(0, int(output_tokens))
    cached = max(0, int(cached_tokens))
    ratio = (cached / inp) if inp else 0.0
    eff_duration = duration_ms
    if eff_duration is None and start_time_ns is not None and end_time_ns is not None:
        eff_duration = round(max(0.0, (end_time_ns - start_time_ns) / 1_000_000.0), 2)
    item = {
        "ttft_ms": None if ttft_seconds is None else round(ttft_seconds * 1000, 1),
        "input_tokens": inp,
        "output_tokens": out,
        "cached_tokens": cached,
        "cache_ratio": round(ratio, 4),
        "model": model or "",
        "start_time_ns": start_time_ns,
        "end_time_ns": end_time_ns,
        "completion_start_time": completion_start_time,
        "duration_ms": eff_duration,
        "prompt_summary": prompt_summary,
        "completion_summary": completion_summary,
    }
    _LLM_CALLS.inc()
    if inp:
        _INPUT_TOKENS.inc(inp)
    if out:
        _OUTPUT_TOKENS.inc(out)
    if cached:
        _CACHED_TOKENS.inc(cached)
    if ttft_seconds is not None and ttft_seconds >= 0:
        _TTFT_SECONDS.observe(ttft_seconds)
    buf = _pending.get()
    if buf is not None:
        buf.append(item)


def observe_tool(
    name: str,
    *,
    start_time_ns: int | None = None,
    end_time_ns: int | None = None,
    duration_ms: float | None = None,
    input_data: Any = None,
    output_data: Any = None,
    metadata: dict[str, Any] | None = None,
    failure: bool = False,
) -> None:
    _TOOL_CALLS.labels(tool=name or "unknown").inc()
    stats = _turn_tool_stats.get()
    if stats is not None:
        stats["calls"] = stats.get("calls", 0) + 1
    if (
        start_time_ns is not None
        or end_time_ns is not None
        or duration_ms is not None
        or input_data is not None
        or output_data is not None
    ):
        record_turn_span(
            name=f"tool:{name or 'unknown'}",
            as_type="tool",
            start_time_ns=start_time_ns,
            end_time_ns=end_time_ns,
            duration_ms=duration_ms,
            input_data=input_data,
            output_data=output_data,
            metadata=metadata,
            level="ERROR" if failure else None,
        )


def observe_tool_retry(tool: str, reason: str = "transient") -> None:
    _TOOL_RETRIES.labels(tool=tool or "unknown", reason=reason or "transient").inc()
    stats = _turn_tool_stats.get()
    if stats is not None:
        stats["retries"] = stats.get("retries", 0) + 1


def observe_tool_failure(tool: str, error_code: str = "error") -> None:
    _TOOL_FAILURES.labels(
        tool=tool or "unknown", error_code=error_code or "error"
    ).inc()
    stats = _turn_tool_stats.get()
    if stats is not None:
        stats["failures"] = stats.get("failures", 0) + 1


def observe_tool_uncertain_write(tool: str) -> None:
    _TOOL_UNCERTAIN_WRITES.labels(tool=tool or "unknown").inc()


def observe_tool_idempotent_replay(tool: str) -> None:
    _TOOL_IDEMPOTENT_REPLAYS.labels(tool=tool or "unknown").inc()


def observe_outbox_dlq(task_type: str, topic: str) -> None:
    _OUTBOX_DLQ.labels(
        task_type=task_type or "unknown", topic=topic or "unknown.dlq"
    ).inc()


def observe_kafka_dlq(topic: str, source: str = "status_consumer") -> None:
    _KAFKA_DLQ_MESSAGES.labels(
        topic=topic or "unknown", source=source or "status_consumer"
    ).inc()


def observe_kafka_consume_retry(topic: str) -> None:
    _KAFKA_CONSUME_RETRIES.labels(topic=topic or "unknown").inc()


def observe_rag_rerank(outcome: str) -> None:
    _RAG_RERANK.labels(outcome=outcome or "executed").inc()


def observe_embed_fallback(reason: str) -> None:
    _EMBED_FALLBACKS.labels(reason=reason or "error").inc()


def observe_turn(outcome: str) -> None:
    _TURNS.labels(outcome=outcome or "unknown").inc()


from threading import Lock

_AB_PROXY_LOCK = Lock()
_AB_PROXY_COUNTS: dict[tuple[str, str], dict[str, int]] = {}


def _inc_ab_proxy(experiment: str, variant: str, field: str, amount: int = 1) -> None:
    if amount <= 0:
        return
    exp_k = experiment or "unknown"
    var_k = variant or "control"
    key = (exp_k, var_k)
    with _AB_PROXY_LOCK:
        bucket = _AB_PROXY_COUNTS.setdefault(key, {})
        bucket[field] = bucket.get(field, 0) + amount
    if field != "exposure":
        _AB_PROXY_EVENTS.labels(
            experiment=exp_k, variant=var_k, event=field or "unknown"
        ).inc(amount)


def snapshot_ab_proxy_metrics() -> dict[tuple[str, str], dict[str, int]]:
    with _AB_PROXY_LOCK:
        return {k: dict(v) for k, v in _AB_PROXY_COUNTS.items()}


def reset_ab_proxy_metrics_for_tests() -> None:
    with _AB_PROXY_LOCK:
        _AB_PROXY_COUNTS.clear()


def observe_ab_exposure(experiment: str, variant: str) -> None:
    _inc_ab_proxy(experiment, variant, "exposure", 1)
    _AB_EXPOSURES.labels(
        experiment=experiment or "unknown", variant=variant or "control"
    ).inc()


def observe_ab_outcome(experiment: str, variant: str, outcome: str) -> None:
    if outcome == "cancelled":
        _inc_ab_proxy(experiment, variant, "turn_abandoned", 1)
    _AB_OUTCOMES.labels(
        experiment=experiment or "unknown",
        variant=variant or "control",
        outcome=outcome or "ok",
    ).inc()


def observe_ab_ttft(experiment: str, variant: str, ttft_seconds: float | None) -> None:
    if ttft_seconds is not None and ttft_seconds >= 0:
        _AB_TTFT.labels(
            experiment=experiment or "unknown",
            variant=variant or "control",
        ).observe(ttft_seconds)


def observe_ab_tool_event(
    experiment: str, variant: str, event: str, amount: int = 1
) -> None:
    if amount > 0:
        _inc_ab_proxy(experiment, variant, event or "unknown", amount)
        _AB_TOOL_EVENTS.labels(
            experiment=experiment or "unknown",
            variant=variant or "control",
            event=event or "unknown",
        ).inc(amount)


def record_user_feedback(
    telemetry: Any,
    *,
    trace_id: str,
    session_id: str = "",
    rating: str,
    comment: str = "",
    ab_variants: Mapping[str, str] | None = None,
) -> bool:
    tid = str(trace_id or "").strip()
    if not tid:
        return False
    norm = str(rating or "").strip().lower()
    is_down = norm in {"down", "thumbs_down", "0", "dislike", "false"}
    is_up = norm in {"up", "thumbs_up", "1", "like", "true"}
    if not (is_down or is_up):
        return False
    for exp_name, var_name in (ab_variants or {}).items():
        observe_ab_tool_event(exp_name, var_name, "thumbs_down" if is_down else "thumbs_up")
    scorer = getattr(telemetry, "score_trace_by_id", None)
    if callable(scorer):
        scores: dict[str, Any] = {
            "user_thumbs_up_down": (
                0 if is_down else 1,
                "BOOLEAN",
                comment or ("user thumbs down" if is_down else "user thumbs up"),
            )
        }
        if is_down:
            scores["failure_taxonomy"] = (
                "incomplete_or_evasive",
                "CATEGORICAL",
                comment or "user thumbs down",
            )
        scorer(tid, session_id=session_id, scores=scores)
    return True


def observe_prefix_cache(lane: str, result: str) -> None:
    _PREFIX_CACHE_REQUESTS.labels(lane=lane or "default", result=result or "miss").inc()


def observe_rag(hit_count: int, elapsed_seconds: float, *, error: bool = False) -> None:
    result = "error" if error else ("hit" if hit_count > 0 else "empty")
    _RAG_QUERIES.labels(result=result).inc()
    if elapsed_seconds >= 0:
        _RAG_LATENCY.observe(elapsed_seconds)


def render_prometheus() -> str:
    return generate_latest(_REGISTRY).decode("utf-8")
