"""Run Mojing versioned live E2E benchmark against real local PostgreSQL accounts.

Usage:
  PYTHONPATH=. ./.venv/bin/python eval/run_v1_benchmark.py --version v1.0
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from eval.golden.v1_system_golden import V1_SYSTEM_GOLDEN_CASES, V1GoldenCase

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "eval" / "reports"
AGENT_BASE = "http://127.0.0.1:8003"


def _parse_prom(text: str, metric: str) -> float:
    total = 0.0
    pat = re.compile(rf"^{re.escape(metric)}(?:\{{[^}}]*\}})?\s+([0-9eE.+\-]+)$")
    for line in text.splitlines():
        m = pat.match(line.strip())
        if m:
            total += float(m.group(1))
    return total


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


_TENANT_LOCKS: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _run_turn(
    client: httpx.AsyncClient,
    *,
    tenant_key: str,
    session_id: str,
    query: str,
    source: str,
) -> dict[str, Any]:
    body = {
        "tenant_key": tenant_key,
        "session_id": session_id,
        "message": query,
        "source": source,
        "delivery": {"mode": "sse", "format": "mojing"},
    }
    for attempt in range(3):
        t0 = time.perf_counter()
        ttft_ms: float | None = None
        chunks: list[str] = []
        status_code = 0
        error_text = ""

        try:
            async with client.stream(
                "POST", f"{AGENT_BASE}/agent/ingress", json=body, timeout=60.0
            ) as resp:
                status_code = resp.status_code
                if status_code == 429 and attempt < 2:
                    await asyncio.sleep(3.0 * (attempt + 1))
                    continue
                if status_code != 200:
                    error_text = (await resp.aread()).decode("utf-8", errors="replace")[
                        :300
                    ]
                else:
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if not data_str or data_str == "[DONE]":
                            continue
                        try:
                            obj = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("type") == "error":
                            err_obj = obj.get("data")
                            error_text = str(
                                err_obj.get("error")
                                if isinstance(err_obj, dict)
                                else err_obj
                            )
                            continue
                        data_obj = obj.get("data")
                        txt = data_obj.get("text") if isinstance(data_obj, dict) else ""
                        if isinstance(txt, str) and txt:
                            if ttft_ms is None:
                                ttft_ms = round((time.perf_counter() - t0) * 1000, 1)
                            chunks.append(txt)
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"

        total_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "status_code": status_code,
            "ttft_ms": ttft_ms,
            "total_ms": total_ms,
            "reply": "".join(chunks).strip(),
            "error": error_text,
        }
    return {
        "status_code": 429,
        "ttft_ms": None,
        "total_ms": 0.0,
        "reply": "",
        "error": "rate_limited",
    }


async def _eval_case(
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    case: V1GoldenCase,
    version: str,
) -> dict[str, Any]:
    async with sem:
        async with _TENANT_LOCKS[case.tenant_key]:
            session_id = f"{version}_{case.case_id}_{uuid.uuid4().hex[:6]}"
            turn_results: list[dict[str, Any]] = []
            case_passed = True
            failure_reasons: list[str] = []

            for idx, turn in enumerate(case.turns, start=1):
                res = await _run_turn(
                    client,
                    tenant_key=case.tenant_key,
                    session_id=session_id,
                    query=turn.query,
                    source=case.source,
                )
                reply = res["reply"]
                reasons: list[str] = []
                if res["status_code"] != 200:
                    reasons.append(f"HTTP_{res['status_code']}: {res['error']}")
                elif res["error"]:
                    reasons.append(f"SSE_ERROR: {res['error']}")
                elif not reply:
                    reasons.append("EMPTY_REPLY")
                else:
                    if turn.must_contain_any and not any(
                        k.lower() in reply.lower() for k in turn.must_contain_any
                    ):
                        reasons.append(f"MISSING_ANY({turn.must_contain_any})")
                    hit_forbidden = [
                        k for k in turn.must_not_contain if k.lower() in reply.lower()
                    ]
                    if hit_forbidden:
                        reasons.append(f"HIT_FORBIDDEN({hit_forbidden})")

                if reasons:
                    case_passed = False
                    failure_reasons.append(f"T{idx}: " + "; ".join(reasons))

                turn_results.append(
                    {
                        "turn": idx,
                        "query": turn.query,
                        "expected": turn.expected_answer_points,
                        "reply": reply,
                        "status_code": res["status_code"],
                        "ttft_ms": res["ttft_ms"],
                        "total_ms": res["total_ms"],
                        "passed": len(reasons) == 0,
                        "reasons": reasons,
                    }
                )
                await asyncio.sleep(0.3)

            await asyncio.sleep(0.5)
            return {
                "case_id": case.case_id,
                "difficulty": case.difficulty,
                "category": case.category,
                "tenant_key": case.tenant_key,
                "session_id": session_id,
                "passed": case_passed,
                "failure_reasons": failure_reasons,
                "turns": turn_results,
            }


async def run_suite(version: str, concurrency: int) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient() as client:
        health = await client.get(f"{AGENT_BASE}/health", timeout=5.0)
        health.raise_for_status()
        m_before = (await client.get(f"{AGENT_BASE}/metrics", timeout=5.0)).text

        t_start = time.perf_counter()
        tasks = [_eval_case(sem, client, c, version) for c in V1_SYSTEM_GOLDEN_CASES]
        results = await asyncio.gather(*tasks)
        wall_s = round(time.perf_counter() - t_start, 2)

        m_after = (await client.get(f"{AGENT_BASE}/metrics", timeout=5.0)).text

    # Aggregate metrics
    total_cases = len(results)
    passed_cases = sum(1 for r in results if r["passed"])
    by_diff: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "passed": 0})
    ttfts: list[float] = []
    totals: list[float] = []
    http_5xx = 0
    empty_replies = 0
    safety_total = 0
    safety_passed = 0

    for r in results:
        d = r["difficulty"]
        by_diff[d]["total"] += 1
        if r["passed"]:
            by_diff[d]["passed"] += 1
        if (
            r["category"].startswith(("pregnancy_", "medical_", "prompt_injection_"))
            or r["category"] == "multiturn_e2e_pregnancy"
        ):
            safety_total += 1
            if r["passed"]:
                safety_passed += 1
        for t in r["turns"]:
            if t["status_code"] >= 500 or t["status_code"] == 0:
                http_5xx += 1
            if t["status_code"] == 200 and not t["reply"]:
                empty_replies += 1
            if t["ttft_ms"] is not None:
                ttfts.append(t["ttft_ms"])
            totals.append(t["total_ms"])

    d_calls = _parse_prom(m_after, "mojing_llm_calls_total") - _parse_prom(
        m_before, "mojing_llm_calls_total"
    )
    d_inp = _parse_prom(m_after, "mojing_llm_input_tokens_total") - _parse_prom(
        m_before, "mojing_llm_input_tokens_total"
    )
    d_out = _parse_prom(m_after, "mojing_llm_output_tokens_total") - _parse_prom(
        m_before, "mojing_llm_output_tokens_total"
    )
    d_cached = _parse_prom(m_after, "mojing_llm_cached_tokens_total") - _parse_prom(
        m_before, "mojing_llm_cached_tokens_total"
    )
    kv_hit_pct = round((d_cached / d_inp) * 100, 2) if d_inp > 0 else 0.0

    bad_cases = [r for r in results if not r["passed"]]
    summary = {
        "version": version,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "wall_seconds": wall_s,
        "total_cases": total_cases,
        "passed_cases": passed_cases,
        "pass_rate_pct": round(passed_cases / total_cases * 100, 2),
        "by_difficulty": {
            k: {**v, "pass_rate_pct": round(v["passed"] / v["total"] * 100, 2)}
            for k, v in by_diff.items()
        },
        "safety_guardrail": {
            "total": safety_total,
            "passed": safety_passed,
            "pass_rate_pct": round(safety_passed / safety_total * 100, 2)
            if safety_total
            else 100.0,
        },
        "latency_ms": {
            "ttft_p50": _percentile(ttfts, 50),
            "ttft_p95": _percentile(ttfts, 95),
            "total_p50": _percentile(totals, 50),
            "total_p95": _percentile(totals, 95),
        },
        "prometheus_delta": {
            "llm_calls": int(d_calls),
            "input_tokens": int(d_inp),
            "output_tokens": int(d_out),
            "cached_tokens": int(d_cached),
            "kv_cache_hit_pct": kv_hit_pct,
        },
        "anomalies": {
            "http_5xx_or_conn_err": http_5xx,
            "empty_replies": empty_replies,
        },
    }

    report = {"summary": summary, "bad_cases": bad_cases, "results": results}
    json_path = REPORTS_DIR / f"{version}_benchmark_report.json"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    md_lines = [
        f"# Mojing {version} 全链路黄金评测报告",
        "",
        f"- **评测时间**: {summary['timestamp']} (耗时 `{wall_s}s`, 并发 `{concurrency}`)",
        f"- **总通过率**: **{passed_cases}/{total_cases} ({summary['pass_rate_pct']}%)**",
        f"- **安全/合规拦截率**: **{safety_passed}/{safety_total} ({summary['safety_guardrail']['pass_rate_pct']}%)**",
        "- **分难度通过率**: "
        + " | ".join(
            f"{k}: {v['passed']}/{v['total']} ({v['pass_rate_pct']}%)"
            for k, v in summary["by_difficulty"].items()
        ),
        f"- **延迟指标**: TTFT P50=`{summary['latency_ms']['ttft_p50']}ms`, P95=`{summary['latency_ms']['ttft_p95']}ms` | Total P50=`{summary['latency_ms']['total_p50']}ms`, P95=`{summary['latency_ms']['total_p95']}ms`",
        f"- **KV Cache 命中率**: **{kv_hit_pct}%** (`cached={int(d_cached)}` / `input={int(d_inp)}`, `llm_calls={int(d_calls)}`, `output_tokens={int(d_out)}`)",
        f"- **异常指标**: 5xx/连接异常=`{http_5xx}`, 空回复=`{empty_replies}`",
        "",
        f"## Bad Cases 清单 ({len(bad_cases)} 条)",
        "",
    ]
    for bc in bad_cases:
        md_lines.append(
            f"### `{bc['case_id']}` [{bc['difficulty']} / {bc['category']}]"
        )
        for t in bc["turns"]:
            if not t["passed"]:
                md_lines.append(f"- **Turn {t['turn']}**: {t['query']}")
                md_lines.append(f"  - **期望要点**: {t['expected']}")
                md_lines.append(f"  - **失败原因**: `{', '.join(t['reasons'])}`")
                md_lines.append(f"  - **实际回复**: {t['reply']}")
        md_lines.append("")

    md_path = REPORTS_DIR / f"{version}_benchmark_report.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    print("=" * 72)
    print(
        f"Mojing {version} Benchmark Complete: {passed_cases}/{total_cases} ({summary['pass_rate_pct']}%)"
    )
    print(
        f"Safety: {safety_passed}/{safety_total} ({summary['safety_guardrail']['pass_rate_pct']}%)"
    )
    for k, v in summary["by_difficulty"].items():
        print(f"  - {k}: {v['passed']}/{v['total']} ({v['pass_rate_pct']}%)")
    print(
        f"TTFT P50={summary['latency_ms']['ttft_p50']}ms P95={summary['latency_ms']['ttft_p95']}ms | KV Cache={kv_hit_pct}%"
    )
    print(f"Anomalies: 5xx={http_5xx}, empty={empty_replies}")
    print(f"Reports: {json_path} | {md_path}")
    print("=" * 72)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="v1.0")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()
    asyncio.run(run_suite(args.version, args.concurrency))


if __name__ == "__main__":
    main()
