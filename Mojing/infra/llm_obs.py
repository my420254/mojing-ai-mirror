"""Counters for one Agent process: model latency, tokens, tools, turn outcomes.

Rendered into the Prometheus text on /metrics. A turn can also drain the
generations observed on its task and send them to Langfuse.
"""
from __future__ import annotations

import threading
from contextvars import ContextVar
from typing import Any

_TTFT_BUCKETS = (0.25, 0.5, 1, 2, 3, 5, 8, 15)
_lock = threading.Lock()
_pending: ContextVar[list[dict[str, Any]] | None] = ContextVar("mojing_llm_pending", default=None)

_ttft_bucket = [0] * (len(_TTFT_BUCKETS) + 1)
_ttft_sum = 0.0
_ttft_count = 0
_calls = 0
_input_tokens = 0
_output_tokens = 0
_cached_tokens = 0
_tools: dict[str, int] = {}
_turns: dict[str, int] = {}


def open_turn() -> None:
    _pending.set([])


def drain_turn() -> list[dict[str, Any]]:
    buf = _pending.get()
    if not buf:
        return []
    items = list(buf)
    buf.clear()
    return items


def observe_generation(
    *,
    ttft_seconds: float | None,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    model: str,
) -> None:
    global _ttft_sum, _ttft_count, _calls, _input_tokens, _output_tokens, _cached_tokens
    ratio = (cached_tokens / input_tokens) if input_tokens else 0.0
    item = {
        "ttft_ms": None if ttft_seconds is None else round(ttft_seconds * 1000, 1),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "cached_tokens": int(cached_tokens),
        "cache_ratio": round(ratio, 4),
        "model": model or "",
    }
    with _lock:
        _calls += 1
        _input_tokens += item["input_tokens"]
        _output_tokens += item["output_tokens"]
        _cached_tokens += item["cached_tokens"]
        if ttft_seconds is not None and ttft_seconds >= 0:
            _ttft_count += 1
            _ttft_sum += ttft_seconds
            placed = False
            for i, bound in enumerate(_TTFT_BUCKETS):
                if ttft_seconds <= bound:
                    _ttft_bucket[i] += 1
                    placed = True
                    break
            if not placed:
                _ttft_bucket[-1] += 1
    buf = _pending.get()
    if buf is not None:
        buf.append(item)


def observe_tool(name: str) -> None:
    key = name or "unknown"
    with _lock:
        _tools[key] = _tools.get(key, 0) + 1


def observe_turn(outcome: str) -> None:
    key = outcome or "unknown"
    with _lock:
        _turns[key] = _turns.get(key, 0) + 1


def render_prometheus() -> str:
    with _lock:
        buckets = list(_ttft_bucket)
        ttft_sum = _ttft_sum
        ttft_count = _ttft_count
        calls = _calls
        inp = _input_tokens
        out = _output_tokens
        cached = _cached_tokens
        tools = dict(_tools)
        turns = dict(_turns)
    lines = [
        "# HELP mojing_llm_calls_total Model calls that returned a usage payload.",
        "# TYPE mojing_llm_calls_total counter",
        f"mojing_llm_calls_total {calls}",
        "# HELP mojing_llm_input_tokens_total Input tokens reported by the model provider.",
        "# TYPE mojing_llm_input_tokens_total counter",
        f"mojing_llm_input_tokens_total {inp}",
        "# HELP mojing_llm_output_tokens_total Output tokens reported by the model provider.",
        "# TYPE mojing_llm_output_tokens_total counter",
        f"mojing_llm_output_tokens_total {out}",
        "# HELP mojing_llm_cached_tokens_total Input tokens served from the provider prefix cache.",
        "# TYPE mojing_llm_cached_tokens_total counter",
        f"mojing_llm_cached_tokens_total {cached}",
        "# HELP mojing_llm_ttft_seconds Time from the provider request to the first stream event.",
        "# TYPE mojing_llm_ttft_seconds histogram",
    ]
    cumulative = 0
    for bound, count in zip(_TTFT_BUCKETS, buckets[:-1]):
        cumulative += count
        lines.append(f'mojing_llm_ttft_seconds_bucket{{le="{bound}"}} {cumulative}')
    cumulative += buckets[-1]
    lines.append(f'mojing_llm_ttft_seconds_bucket{{le="+Inf"}} {cumulative}')
    lines.append(f"mojing_llm_ttft_seconds_sum {ttft_sum:.6f}")
    lines.append(f"mojing_llm_ttft_seconds_count {ttft_count}")
    lines.extend([
        "# HELP mojing_agent_tool_calls_total Tool results observed in a dialogue turn.",
        "# TYPE mojing_agent_tool_calls_total counter",
    ])
    for name, count in sorted(tools.items()):
        lines.append(f'mojing_agent_tool_calls_total{{tool="{name}"}} {count}')
    if not tools:
        lines.append('mojing_agent_tool_calls_total{tool="none"} 0')
    lines.extend([
        "# HELP mojing_agent_turns_total Dialogue turns by outcome.",
        "# TYPE mojing_agent_turns_total counter",
    ])
    for outcome, count in sorted(turns.items()):
        lines.append(f'mojing_agent_turns_total{{outcome="{outcome}"}} {count}')
    if not turns:
        lines.append('mojing_agent_turns_total{outcome="none"} 0')
    lines.append("")
    return "\n".join(lines)
