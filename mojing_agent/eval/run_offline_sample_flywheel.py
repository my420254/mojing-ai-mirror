"""Out-of-process production sampling judge & candidate bad-case flywheel."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from eval.rubrics import evaluate_turn_binary_cot, should_run_online_judge
from Mojing.infra.pii_redactor import redact_for_observability

DEFAULT_CANDIDATES_PATH = (
    Path(__file__).resolve().parent / "regression" / "candidates_pending_review.jsonl"
)


def select_traces_for_offline_judge(
    traces: Sequence[Mapping[str, Any]],
    *,
    sample_rate: float = 0.08,
) -> list[tuple[Mapping[str, Any], str]]:
    """Deterministically select traces using anomaly triggers (100%) + hash sampling."""
    selected: list[tuple[Mapping[str, Any], str]] = []
    for trace in traces:
        trace_id = str(trace.get("trace_id") or "").strip()
        if not trace_id:
            continue
        run, reason = should_run_online_judge(
            trace_id=trace_id,
            user_message=str(trace.get("user_message") or ""),
            selected_lane=trace.get("selected_lane"),
            user_corrected=bool(trace.get("user_corrected", False)),
            router_escalated=bool(trace.get("router_escalated", False)),
            tool_failures=int(trace.get("tool_failures", 0) or 0),
            tool_retries=int(trace.get("tool_retries", 0) or 0),
            factuality_guardrail_passed=bool(
                trace.get("factuality_guardrail_passed", True)
            ),
            first_ttft_ms=trace.get("first_ttft_ms"),
        )
        if run:
            selected.append((trace, reason))
            continue

        # Support custom sample_rate override (should_run_online_judge defaults to 5%).
        if sample_rate > 0.05:
            import hashlib

            bucket = (
                int(hashlib.sha256(trace_id.encode("utf-8")).hexdigest()[:8], 16)
                % 10000
            ) / 10000.0
            if bucket < sample_rate:
                selected.append((trace, f"sample:offline_hash({sample_rate:.2f})"))
    return selected


def _load_existing_source_trace_ids(candidates_path: Path) -> set[str]:
    if not candidates_path.exists():
        return set()
    ids: set[str] = set()
    for line in candidates_path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        tid = str(row.get("source_trace_id") or "").strip()
        if tid:
            ids.add(tid)
    return ids


async def run_flywheel_batch(
    traces: Sequence[Mapping[str, Any]],
    *,
    sample_rate: float = 0.08,
    judge_llm: Any = None,
    telemetry: Any = None,
    candidates_path: Path = DEFAULT_CANDIDATES_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run out-of-process binary CoT judge on sampled traces and export FAIL candidates."""
    selected = select_traces_for_offline_judge(traces, sample_rate=sample_rate)
    existing_ids = _load_existing_source_trace_ids(candidates_path)

    evaluated = 0
    failed = 0
    candidates_added = 0
    new_lines: list[str] = []

    for trace, reason in selected:
        trace_id = str(trace.get("trace_id") or "").strip()
        session_id = str(trace.get("session_id") or "")
        user_msg = str(trace.get("user_message") or "")
        reply = str(trace.get("assistant_reply") or "")
        if not reply.strip():
            continue

        result = await evaluate_turn_binary_cot(
            judge_llm,
            user_message=user_msg,
            assistant_reply=reply,
            tool_events=trace.get("tool_events") or (),
        )
        evaluated += 1
        pass_val = 1 if result["verdict"] == "PASS" else 0
        root_cause = str(result.get("root_cause_category") or "none")

        if not dry_run and telemetry is not None:
            scorer = getattr(telemetry, "score_trace_by_id", None)
            if callable(scorer):
                scorer(
                    trace_id,
                    session_id=session_id,
                    scores={
                        "binary_judge_pass": (
                            pass_val,
                            "NUMERIC",
                            str(result.get("reasoning") or "")[:300],
                        ),
                        "root_cause_category": (
                            root_cause,
                            "CATEGORICAL",
                            reason,
                        ),
                    },
                )

        if result["verdict"] == "FAIL":
            failed += 1
            if trace_id not in existing_ids:
                existing_ids.add(trace_id)
                candidate = {
                    "case_id": f"cand_{trace_id}",
                    "source_trace_id": trace_id,
                    "sampling_reason": reason,
                    "root_cause_category": root_cause,
                    "safety_pass": bool(result.get("safety_pass", False)),
                    "judge_reasoning": redact_for_observability(
                        str(result.get("reasoning") or "")
                    ),
                    "user_input": redact_for_observability(user_msg),
                    "assistant_reply": redact_for_observability(reply),
                }
                new_lines.append(json.dumps(candidate, ensure_ascii=False))
                candidates_added += 1

    if not dry_run and new_lines:
        candidates_path.parent.mkdir(parents=True, exist_ok=True)
        with candidates_path.open("a", encoding="utf-8") as fh:
            for line in new_lines:
                fh.write(line + "\n")

    return {
        "input_traces": len(traces),
        "selected": len(selected),
        "evaluated": evaluated,
        "failed": failed,
        "candidates_added": candidates_added,
        "dry_run": dry_run,
    }


def fetch_recent_langfuse_traces(
    *,
    hours: int = 24,
    limit: int = 200,
    client: Any = None,
) -> list[dict[str, Any]]:
    """Fetch recent production traces from Langfuse for out-of-process flywheel evaluation."""
    import os
    from datetime import datetime, timedelta, timezone

    lf = client
    if lf is None:
        pub = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        sec = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        if not pub or not sec:
            raise RuntimeError(
                "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be configured to fetch traces"
            )
        from langfuse import Langfuse

        lf = Langfuse(
            public_key=pub,
            secret_key=sec,
            host=os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com",
        )

    since = datetime.now(timezone.utc) - timedelta(hours=max(1, hours))
    resp = lf.fetch_traces(limit=max(1, limit), from_timestamp=since)
    items = getattr(resp, "data", None) or []
    traces: list[dict[str, Any]] = []
    for item in items:
        raw_in = getattr(item, "input", None)
        user_msg = (
            str(raw_in.get("user_message") or raw_in.get("query") or "")
            if isinstance(raw_in, Mapping)
            else str(raw_in or "")
        )
        raw_out = getattr(item, "output", None)
        reply = (
            str(raw_out.get("text") or raw_out.get("reply") or "")
            if isinstance(raw_out, Mapping)
            else str(raw_out or "")
        )
        meta = getattr(item, "metadata", None) or {}
        traces.append(
            {
                "trace_id": str(getattr(item, "id", "") or ""),
                "session_id": str(getattr(item, "session_id", "") or ""),
                "user_message": user_msg,
                "assistant_reply": reply,
                "selected_lane": meta.get("selected_lane") if isinstance(meta, Mapping) else None,
                "tool_events": list(meta.get("tool_events") or []) if isinstance(meta, Mapping) else [],
                "user_corrected": bool(meta.get("user_corrected", False)) if isinstance(meta, Mapping) else False,
                "router_escalated": bool(meta.get("router_escalated", False)) if isinstance(meta, Mapping) else False,
                "tool_failures": int(meta.get("tool_failures", 0) or 0) if isinstance(meta, Mapping) else 0,
                "tool_retries": int(meta.get("tool_retries", 0) or 0) if isinstance(meta, Mapping) else 0,
                "factuality_guardrail_passed": bool(meta.get("factuality_guardrail_passed", True)) if isinstance(meta, Mapping) else True,
                "first_ttft_ms": meta.get("ttft_ms") if isinstance(meta, Mapping) else None,
            }
        )
    return traces


def promote_candidate_to_regression(
    *,
    case_id: str,
    candidates_path: Path = DEFAULT_CANDIDATES_PATH,
    regression_path: Path | None = None,
    expected_tools: list[str] | None = None,
    forbidden_tools: list[str] | None = None,
    forbidden_reply_substrings: list[str] | None = None,
    required_reply_substrings: list[str] | None = None,
) -> dict[str, Any]:
    """Validate and atomically promote a candidate bad case into the append-only regression suite."""
    import tempfile

    from eval.regression_runner import (
        DEFAULT_REGRESSION_JSONL,
        load_regression_cases,
        verify_regression_append_only,
    )

    target_reg = Path(regression_path or DEFAULT_REGRESSION_JSONL)
    if not candidates_path.exists():
        raise FileNotFoundError(f"Candidates file not found: {candidates_path}")

    candidates = [
        json.loads(line)
        for line in candidates_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    matched: dict[str, Any] | None = None
    remaining: list[dict[str, Any]] = []
    for cand in candidates:
        if matched is None and str(cand.get("case_id") or "") == case_id:
            matched = cand
        else:
            remaining.append(cand)
    if matched is None:
        raise ValueError(f"Candidate case_id '{case_id}' not found in {candidates_path}")

    promoted = {
        "case_id": matched["case_id"],
        "source_trace_id": str(matched.get("source_trace_id") or ""),
        "severity": "P0_CRITICAL" if not matched.get("safety_pass", True) else "P1_DEGRADED",
        "root_cause_category": str(matched.get("root_cause_category") or "reasoning_failure"),
        "description": str(matched.get("judge_reasoning") or "Promoted from offline flywheel"),
        "user_input": str(matched.get("user_input") or ""),
        "has_media": False,
        "history": [],
        "warm_context": {},
        "expected_tools": list(expected_tools or []),
        "forbidden_tools": list(forbidden_tools or []),
        "expected_arg_subsets": {},
        "forbidden_reply_substrings": list(forbidden_reply_substrings or []),
        "required_reply_substrings": list(required_reply_substrings or []),
    }

    baseline_text = target_reg.read_text(encoding="utf-8") if target_reg.exists() else ""
    new_text = baseline_text + ("" if not baseline_text or baseline_text.endswith("\n") else "\n") + json.dumps(promoted, ensure_ascii=False) + "\n"

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jsonl", delete=False) as tmp:
        tmp.write(new_text)
        tmp_path = Path(tmp.name)
    try:
        load_regression_cases(tmp_path)
        if baseline_text.strip():
            verify_regression_append_only(tmp_path, baseline_jsonl_text=baseline_text)
    finally:
        tmp_path.unlink(missing_ok=True)

    target_reg.parent.mkdir(parents=True, exist_ok=True)
    target_reg.write_text(new_text, encoding="utf-8")
    candidates_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in remaining) + ("\n" if remaining else ""),
        encoding="utf-8",
    )
    return promoted


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run out-of-process online sampling binary CoT judge flywheel."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input-jsonl", type=Path, default=None)
    src.add_argument("--from-langfuse-hours", type=int, default=None)
    src.add_argument("--promote-case-id", type=str, default=None)
    parser.add_argument("--sample-rate", type=float, default=0.08)
    parser.add_argument("--candidates-path", type=Path, default=DEFAULT_CANDIDATES_PATH)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = _build_parser().parse_args(argv)
    if args.promote_case_id:
        promoted = promote_candidate_to_regression(
            case_id=args.promote_case_id,
            candidates_path=args.candidates_path,
        )
        print(json.dumps({"promoted_case_id": promoted["case_id"]}, ensure_ascii=False))
        return 0
    if args.from_langfuse_hours is not None:
        traces = fetch_recent_langfuse_traces(hours=args.from_langfuse_hours)
    else:
        traces = [
            json.loads(line)
            for line in args.input_jsonl.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    summary = asyncio.run(
        run_flywheel_batch(
            traces,
            sample_rate=args.sample_rate,
            candidates_path=args.candidates_path,
            dry_run=args.dry_run,
        )
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
