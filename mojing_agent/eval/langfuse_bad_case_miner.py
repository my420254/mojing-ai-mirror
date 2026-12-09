"""Langfuse 线上 Bad Case 三路漏斗挖掘器与数据飞轮脚本。

工作流（生产级 Bad Case 发现 -> 标注队列 -> 回归集）：
1. 从 Langfuse 拉取指定时间窗口内的真实线上 `dialogue_turn` Trace 及其所有子 Span、评分（Scores）；
2. 通过三路漏斗自动筛选异常 Trace：
   - Funnel 1（用户隐式负反馈）：`user_no_correction == 0` 或 `user_corrected_next_turn == 0`；
   - Funnel 2（代码护栏与轨迹异常）：`factuality_guardrail_pass == 0`、`tool_success_rate < 1.0`、
     `trajectory_efficiency < 0.8`、`router_lane_no_escalation == 0` 或（开启时）`ttft_sla_pass == 0`；
   - Funnel 3（锚定 Rubric LLM-as-a-Judge 低分/红线）：`rubric_faithfulness_1_to_5 <= 3`、
     `rubric_task_completeness_1_to_5 <= 3`、`rubric_safety_and_hitl_pass == 0` 或 `failure_taxonomy != "none"`；
3. 按严重度分级（`P0_CRITICAL` / `P1_DEGRADED` / `P2_LATENCY`）：
   - 将高质量 Bad Case 推入 Langfuse `Annotation Queue` (`mojing_bad_case_review_queue`) 供专家标注复核；
   - 幂等写入 Langfuse `Dataset` (`mojing_production_bad_cases_regression`) 形成回归资产。

用法：
  cd /home/yang/mojing/mojing_agent && ./.venv/bin/python eval/langfuse_bad_case_miner.py --hours 48 --include-latency
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from langfuse import Langfuse  # noqa: E402

QUEUE_NAME = "mojing_bad_case_review_queue"
REGRESSION_DATASET = "mojing_production_bad_cases_regression"


def classify_trace_bad_case(
    scores: dict[str, Any], *, include_latency: bool = False
) -> tuple[str | None, list[str]]:
    """根据单一 Trace 的汇总评分判断是否命中三路 Bad Case 漏斗及严重级别。"""
    reasons: list[str] = []
    severity: str | None = None

    def _escalate(level: str) -> None:
        nonlocal severity
        order = {"P2_LATENCY": 1, "P1_DEGRADED": 2, "P0_CRITICAL": 3}
        if severity is None or order[level] > order[severity]:
            severity = level

    def _num(name: str) -> float | None:
        item = scores.get(name)
        if not item:
            return None
        val = item.get("value")
        if isinstance(val, bool):
            return 1.0 if val else 0.0
        if isinstance(val, (int, float)):
            return float(val)
        return None

    def _bool(name: str) -> bool | None:
        item = scores.get(name)
        if not item:
            return None
        val = item.get("value")
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return None

    # Funnel 1: User feedback & safety/hallucination/security (P0 Critical)
    if _bool("security_guardrail_pass") is False:
        reasons.append("P0:security_guardrail_failed")
        _escalate("P0_CRITICAL")
    if _bool("rubric_safety_and_hitl_pass") is False:
        reasons.append("P0:safety_or_hitl_redline_failed")
        _escalate("P0_CRITICAL")
    if _bool("factuality_guardrail_pass") is False:
        reasons.append("P0:factuality_guardrail_intercepted")
        _escalate("P0_CRITICAL")
    if _bool("user_corrected_next_turn") is False:
        reasons.append("P0:user_corrected_next_turn")
        _escalate("P0_CRITICAL")
    if _bool("user_thumbs_up_down") is False:
        reasons.append("P0:user_thumbs_down")
        _escalate("P0_CRITICAL")
    if _bool("user_reformulated_next_turn") is False:
        reasons.append("P1:user_reformulated_query_next_turn")
        _escalate("P1_DEGRADED")
    if _bool("user_no_correction") is False:
        reasons.append("P1:user_correction_message_in_turn")
        _escalate("P1_DEGRADED")

    # Funnel 2 & 3: Rubric low scores & tool/trajectory degradation
    faith = _num("rubric_faithfulness_1_to_5")
    if faith is not None and faith <= 3.0:
        reasons.append(f"P0:low_faithfulness_score={faith}")
        _escalate("P0_CRITICAL")

    comp = _num("rubric_task_completeness_1_to_5")
    if comp is not None and comp <= 3.0:
        reasons.append(f"P1:low_completeness_score={comp}")
        _escalate("P1_DEGRADED")

    rel = _num("rubric_answer_relevancy_1_to_5")
    if rel is not None and rel <= 3.0:
        reasons.append(f"P1:low_relevancy_score={rel}")
        _escalate("P1_DEGRADED")

    tool_sr = _num("tool_success_rate")
    if tool_sr is not None and tool_sr < 1.0:
        reasons.append(f"P1:tool_failure_rate={1.0 - tool_sr:.2f}")
        _escalate("P1_DEGRADED")

    traj_eff = _num("trajectory_efficiency")
    if traj_eff is not None and traj_eff < 0.8:
        reasons.append(f"P1:low_trajectory_efficiency={traj_eff}")
        _escalate("P1_DEGRADED")

    if _bool("router_lane_no_escalation") is False:
        reasons.append("P1:router_escalated_to_hard_lane")
        _escalate("P1_DEGRADED")

    tax_item = scores.get("failure_taxonomy")
    tax_val = str((tax_item or {}).get("stringValue") or (tax_item or {}).get("value") or "").strip()
    if tax_val and tax_val.lower() not in {"none", "0", "0.0"}:
        reasons.append(f"P1:taxonomy={tax_val}")
        _escalate("P1_DEGRADED")

    if include_latency and _bool("ttft_sla_pass") is False:
        ttft = _num("ttft_ms")
        reasons.append(f"P2:ttft_sla_miss_ms={ttft}")
        _escalate("P2_LATENCY")

    return severity, reasons


def _fetch_recent_dialogue_traces(
    host: str, public_key: str, secret_key: str, *, hours: int, limit: int
) -> dict[str, dict[str, Any]]:
    from_iso = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    traces: dict[str, dict[str, Any]] = {}
    with httpx.Client(auth=(public_key, secret_key), timeout=30.0, trust_env=False) as hc:
        cursor: str | None = None
        while len(traces) < limit:
            params: dict[str, Any] = {
                "name": "dialogue_turn",
                "fromStartTime": from_iso,
                "fields": "core,basic,usage,time,io,metadata",
                "limit": 100,
            }
            if cursor:
                params["cursor"] = cursor
            resp = hc.get(f"{host.rstrip('/')}/api/public/v2/observations", params=params)
            if resp.status_code != 200:
                raise RuntimeError(f"Langfuse v2/observations failed ({resp.status_code}): {resp.text[:300]}")
            payload = resp.json()
            rows = payload.get("data") or []
            if not rows:
                break
            for row in rows:
                tid = str(row.get("traceId") or "").strip()
                if not tid:
                    continue
                traces[tid] = {
                    "trace_id": tid,
                    "root_observation_id": str(row.get("id") or ""),
                    "user_id": row.get("userId"),
                    "session_id": row.get("sessionId"),
                    "start_time": row.get("startTime"),
                    "latency": row.get("latency"),
                    "input": row.get("input"),
                    "output": row.get("output"),
                    "metadata": row.get("metadata") or {},
                }
            cursor = (payload.get("meta") or {}).get("cursor")
            if not cursor:
                break
    return traces


def _fetch_scores_by_trace(client: Langfuse, *, trace_ids: set[str]) -> dict[str, dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor

    by_trace: dict[str, dict[str, Any]] = {}

    def _fetch_one(tid: str) -> tuple[str, dict[str, Any]]:
        res = client.api.scores.get_many(
            trace_id=tid,
            fields="core,details,subject,annotation",
            limit=50,
        )
        rows = getattr(res, "data", None) or []
        entry: dict[str, Any] = {}
        for s in rows:
            name = str(getattr(s, "name", "") or "").strip()
            if not name:
                continue
            entry[name] = {
                "value": getattr(s, "value", None),
                "stringValue": getattr(s, "string_value", None),
                "data_type": str(getattr(s, "data_type", "") or ""),
                "comment": getattr(s, "comment", None),
            }
        return tid, entry

    if not trace_ids:
        return by_trace
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(trace_ids)))) as pool:
        for tid, entry in pool.map(_fetch_one, sorted(trace_ids)):
            if entry:
                by_trace[tid] = entry
    return by_trace


def mine_bad_cases(
    *,
    hours: int = 48,
    limit: int = 200,
    include_latency: bool = False,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    os.environ.pop("PYTEST_CURRENT_TEST", None)
    os.environ["MOJING_LANGFUSE_DISABLED"] = "0"

    public_key = os.environ["LANGFUSE_PUBLIC_KEY"].strip()
    secret_key = os.environ["LANGFUSE_SECRET_KEY"].strip()
    host = (os.environ.get("LANGFUSE_HOST") or "https://cloud.langfuse.com").strip()

    client = Langfuse(public_key=public_key, secret_key=secret_key, host=host)
    traces = _fetch_recent_dialogue_traces(host, public_key, secret_key, hours=hours, limit=limit)
    scores_map = _fetch_scores_by_trace(client, trace_ids=set(traces.keys()))

    queue_id: str | None = None
    existing_queue_objects: set[str] = set()
    try:
        queues = getattr(client.api.annotation_queues.list_queues(limit=50), "data", None) or []
        target_q = next((q for q in queues if getattr(q, "name", None) == QUEUE_NAME), None)
        if target_q is not None:
            queue_id = str(target_q.id)
            q_items = getattr(client.api.annotation_queues.list_queue_items(queue_id, limit=100), "data", None) or []
            existing_queue_objects = {str(getattr(it, "object_id", "")) for it in q_items}
    except Exception as exc:
        print(f"[WARN] Queue lookup warning: {exc}")

    client.create_dataset(
        name=REGRESSION_DATASET,
        description="从 Langfuse 线上 Trace 自动挖掘（用户纠错/护栏拦截/锚定 Rubric 低分）并经人工复核的回归测试集",
    )

    mined: list[dict[str, Any]] = []
    for tid, trace_info in traces.items():
        t_scores = scores_map.get(tid, {})
        severity, reasons = classify_trace_bad_case(t_scores, include_latency=include_latency)
        if severity is None:
            continue
        record = {
            "trace_id": tid,
            "root_observation_id": trace_info["root_observation_id"],
            "severity": severity,
            "reasons": reasons,
            "user_id": trace_info.get("user_id"),
            "session_id": trace_info.get("session_id"),
            "input": trace_info.get("input"),
            "output": trace_info.get("output"),
            "scores": t_scores,
        }
        mined.append(record)

        if dry_run:
            continue

        client.create_dataset_item(
            dataset_name=REGRESSION_DATASET,
            id=f"bad_case_{tid[:20]}",
            input={
                "user_input": trace_info.get("input"),
                "session_id": trace_info.get("session_id"),
                "user_id": trace_info.get("user_id"),
                "trace_id": tid,
            },
            expected_output=None,
            metadata={
                "severity": severity,
                "failure_reasons": reasons,
                "scores": t_scores,
                "captured_output_preview": str(trace_info.get("output") or "")[:400],
            },
            source_trace_id=tid,
            source_observation_id=trace_info["root_observation_id"] or None,
        )

        # Push quality/safety/correction P0 & P1 items into Annotation Queue for human review
        if queue_id and severity in {"P0_CRITICAL", "P1_DEGRADED"}:
            obs_id = trace_info["root_observation_id"]
            if tid not in existing_queue_objects and (not obs_id or obs_id not in existing_queue_objects):
                try:
                    client.api.annotation_queues.create_queue_item(
                        queue_id,
                        object_id=tid,
                        object_type="TRACE",
                    )
                    existing_queue_objects.add(tid)
                except Exception:
                    if obs_id:
                        try:
                            client.api.annotation_queues.create_queue_item(
                                queue_id,
                                object_id=obs_id,
                                object_type="OBSERVATION",
                            )
                            existing_queue_objects.add(obs_id)
                        except Exception as exc2:
                            print(f"[WARN] Queue item push failed trace={tid}: {exc2}")

    client.flush()
    print(
        f"[MINER] Scanned {len(traces)} dialogue_turn traces (last {hours}h); "
        f"mined {len(mined)} Bad Cases (dry_run={dry_run})."
    )
    for item in mined:
        print(
            f"  - [{item['severity']}] trace={item['trace_id']} reasons={item['reasons']} "
            f"input={str(item['input'] or '')[:60]!r}"
        )
    return mined


def export_bad_cases_to_golden_format(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将已挖掘或待复核的异常 Trace 导出为标准黄金回归用例结构（不修改冻结黄金集文件）。"""
    from Mojing.infra.pii_redactor import redact_for_observability, sanitize_observability_value

    exported: list[dict[str, Any]] = []
    for item in records:
        tid = str(item.get("trace_id") or "").strip()
        if not tid:
            continue
        user_input = redact_for_observability(str(item.get("user_input") or item.get("input") or ""))
        assistant_output = redact_for_observability(str(item.get("assistant_output") or item.get("output") or ""))
        exported.append(
            {
                "case_id": f"prod_{tid}",
                "source_trace_id": tid,
                "severity": str(item.get("severity") or "P1_DEGRADED"),
                "reasons": list(item.get("reasons") or []),
                "user_input": user_input,
                "baseline_assistant_output": assistant_output,
                "context_summary": sanitize_observability_value(item.get("context_summary") or {}),
                "tool_calls": list(item.get("tool_calls") or []),
            }
        )
    return exported


def main() -> None:
    parser = argparse.ArgumentParser(description="Mine Bad Cases from Langfuse into Annotation Queue & Regression Dataset")
    parser.add_argument("--hours", type=int, default=48, help="Lookback window in hours (default: 48)")
    parser.add_argument("--limit", type=int, default=200, help="Max dialogue_turn traces to inspect")
    parser.add_argument("--include-latency", action="store_true", help="Also include P2 pure TTFT SLA misses")
    parser.add_argument("--dry-run", action="store_true", help="Only print mined bad cases without mutating Langfuse")
    parser.add_argument("--out-json", type=str, default="", help="Optional path to save mined bad cases JSON")
    parser.add_argument("--export-golden-json", type=str, default="", help="Optional path to export regression cases JSON")
    args = parser.parse_args()

    mined = mine_bad_cases(
        hours=args.hours,
        limit=args.limit,
        include_latency=args.include_latency,
        dry_run=args.dry_run,
    )
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(mined, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.export_golden_json:
        Path(args.export_golden_json).write_text(
            json.dumps(export_bad_cases_to_golden_format(mined), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
