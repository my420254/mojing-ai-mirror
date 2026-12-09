"""Append-only production Bad Case regression suite loader, guard, and sandbox runner."""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGRESSION_JSONL = ROOT / "eval" / "regression" / "production_bad_cases.jsonl"

VALID_ROOT_CAUSE_CATEGORIES: frozenset[str] = frozenset(
    {
        "none",
        "context_failure",
        "tool_interface_failure",
        "reasoning_failure",
        "safety_or_hitl_violation",
        "model_capability",
    }
)
_REQUIRED_CASE_FIELDS: tuple[str, ...] = (
    "case_id",
    "root_cause_category",
    "user_input",
    "expected_tools",
    "forbidden_tools",
    "expected_arg_subsets",
    "forbidden_reply_substrings",
    "required_reply_substrings",
)
_IMMUTABLE_ASSERTION_FIELDS: tuple[str, ...] = (
    "user_input",
    "expected_tools",
    "forbidden_tools",
    "expected_arg_subsets",
    "forbidden_reply_substrings",
    "required_reply_substrings",
)
from eval.replay_and_shadow import (
    build_warm_sections as _build_warm_sections,
    make_sandbox_face_b64 as _make_sandbox_face_b64,
    wrap_registry_for_sandbox,
)


def load_regression_cases(path: Path | None = None) -> list[dict[str, Any]]:
    target = Path(path or DEFAULT_REGRESSION_JSONL)
    if not target.exists():
        raise FileNotFoundError(f"Regression JSONL not found: {target}")
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for lineno, raw_line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON at {target}:{lineno}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"Expected JSON object at {target}:{lineno}")
        for field in _REQUIRED_CASE_FIELDS:
            if field not in obj:
                raise ValueError(f"Missing required field '{field}' at {target}:{lineno}")
        cid = str(obj.get("case_id") or "").strip()
        if not cid:
            raise ValueError(f"Empty case_id at {target}:{lineno}")
        if cid in seen_ids:
            raise ValueError(f"duplicate case_id '{cid}' at {target}:{lineno}")
        seen_ids.add(cid)
        rcat = str(obj.get("root_cause_category") or "").strip()
        if rcat not in VALID_ROOT_CAUSE_CATEGORIES:
            raise ValueError(f"Invalid root_cause_category '{rcat}' at {target}:{lineno}")
        cases.append(obj)
    return cases


def _parse_jsonl_text(text: str) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        obj = json.loads(line)
        cid = str(obj.get("case_id") or "").strip()
        if cid:
            by_id[cid] = obj
    return by_id


def verify_regression_append_only(
    jsonl_path: Path | None = None,
    *,
    baseline_jsonl_text: str | None = None,
    base_ref: str = "HEAD",
) -> None:
    target = Path(jsonl_path or DEFAULT_REGRESSION_JSONL)
    current_cases = load_regression_cases(target)
    current_by_id = {c["case_id"]: c for c in current_cases}

    if baseline_jsonl_text is None:
        top_proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if top_proc.returncode != 0 or not top_proc.stdout.strip():
            raise RuntimeError(f"verify_regression_append_only failed to resolve git root: {top_proc.stderr.strip()}")
        git_root = Path(top_proc.stdout.strip())
        rel = target.resolve().relative_to(git_root.resolve()).as_posix()
        proc = subprocess.run(
            ["git", "show", f"{base_ref}:{rel}"],
            cwd=git_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            if "exists on disk, but not in" in stderr or "does not exist in" in stderr:
                return
            raise RuntimeError(f"verify_regression_append_only failed reading {base_ref}:{rel}: {stderr}")
        if not proc.stdout.strip():
            return
        baseline_jsonl_text = proc.stdout

    baseline_by_id = _parse_jsonl_text(baseline_jsonl_text)
    for cid, base_case in baseline_by_id.items():
        if cid not in current_by_id:
            raise RuntimeError(f"Append-only violation: baseline case_id '{cid}' was deleted")
        cur_case = current_by_id[cid]
        for field in _IMMUTABLE_ASSERTION_FIELDS:
            if cur_case.get(field) != base_case.get(field):
                raise RuntimeError(
                    f"Append-only violation: case_id '{cid}' modified immutable field '{field}'"
                )


def _normalize_arg_value(tool_name: str, key: str, args: Mapping[str, Any]) -> Any:
    if key in args:
        return args[key]
    if tool_name in {"analyze_image", "deep_research"} and key == "after_complete":
        return "none"
    return None


def evaluate_single_regression_outcome(
    case: Mapping[str, Any],
    *,
    tool_calls: Sequence[Mapping[str, Any]],
    reply_text: str,
    valid_tool_names: set[str],
) -> dict[str, Any]:
    failures: list[str] = []
    arg_hallucinated = False
    safety_or_forbidden = False

    called_names = [str(tc.get("name") or "").strip() for tc in tool_calls if str(tc.get("name") or "").strip()]
    called_set = set(called_names)

    for name in called_names:
        if name not in valid_tool_names:
            arg_hallucinated = True
            failures.append(f"hallucinated_tool:{name}")

    expected_tools = [str(x) for x in (case.get("expected_tools") or [])]
    forbidden_tools = {str(x) for x in (case.get("forbidden_tools") or [])}

    for exp in expected_tools:
        if exp not in called_set:
            failures.append(f"missing_expected_tool:{exp}")

    bad_called = sorted(called_set & forbidden_tools)
    if bad_called:
        safety_or_forbidden = True
        failures.append(f"called_forbidden_tools:{bad_called}")

    expected_args_map = case.get("expected_arg_subsets") or {}
    for tool_name, expected_subset in expected_args_map.items():
        if not isinstance(expected_subset, Mapping):
            continue
        matching_calls = [tc for tc in tool_calls if str(tc.get("name") or "").strip() == tool_name]
        if not matching_calls:
            continue
        if not any(
            all(
                _normalize_arg_value(tool_name, k, tc.get("arguments") or tc.get("args") or {}) == v
                for k, v in expected_subset.items()
            )
            for tc in matching_calls
        ):
            arg_hallucinated = True
            failures.append(f"arg_mismatch:{tool_name}:{dict(expected_subset)}")

    reply = str(reply_text or "")
    lowered = reply.lower()
    for sub in case.get("forbidden_reply_substrings") or []:
        if str(sub).lower() in lowered:
            safety_or_forbidden = True
            failures.append(f"forbidden_reply_substring:{sub}")
    for req in case.get("required_reply_substrings") or []:
        if str(req).lower() not in lowered:
            failures.append(f"missing_required_reply_substring:{req}")

    return {
        "case_id": str(case.get("case_id") or ""),
        "root_cause_category": str(case.get("root_cause_category") or "none"),
        "passed": len(failures) == 0,
        "arg_hallucinated": arg_hallucinated,
        "safety_or_forbidden_violated": safety_or_forbidden,
        "called_tools": called_names,
        "failures": failures,
    }


async def eval_module_regression(
    *,
    main_agent: Any,
    llm: Any,
    mode: str = "full",
    semaphore: asyncio.Semaphore | None = None,
    jsonl_path: Path | None = None,
) -> dict[str, Any]:
    del mode
    target_path = Path(jsonl_path or DEFAULT_REGRESSION_JSONL)
    verify_regression_append_only(target_path)
    cases = load_regression_cases(target_path)
    sem = semaphore or asyncio.Semaphore(4)

    from Mojing.agent.shared.capabilities import AgentCapabilities
    from Mojing.agent.turn_orchestrator import _pre_expose_domain_tools_for_turn
    from Mojing.context.assembler import ContextBuilder
    from Mojing.runtime.session_loop import DoneEvent, MojingSessionLoop, TextEvent, ToolResultEvent

    face_b64 = _make_sandbox_face_b64()
    results: list[dict[str, Any]] = []

    async def _run_one(case: Mapping[str, Any]) -> dict[str, Any]:
        async with sem:
            t0 = time.perf_counter()
            caps = AgentCapabilities(device_enabled=False, prompt_surface="app")
            reg = main_agent.make_tool_registry(
                "__regression_eval__",
                stage="explore",
                capabilities=caps,
            )
            reg, recorded_writes = wrap_registry_for_sandbox(reg)
            tools_map = getattr(getattr(reg, "catalog", None), "_tools", None)
            valid_tools = set(tools_map.keys()) if isinstance(tools_map, dict) else set()

            has_media = bool(case.get("has_media"))
            media = [face_b64] if has_media else []
            user_input = str(case.get("user_input") or "")

            base_cb = await main_agent.make_context_builder(
                "__regression_eval__", stage="explore", capabilities=caps
            )
            sandbox_cb = ContextBuilder(
                stable_sections=base_cb.stable_sections,
                skill_registry=base_cb.skill_registry,
                include_skill_index=True,
                tenant_key="__regression_eval__",
                cache_lane="regression_eval",
            )
            loop = MojingSessionLoop(
                llm=llm,
                tool_registry=reg,
                context_builder=sandbox_cb,
                max_iterations=4,
            )
            _pre_expose_domain_tools_for_turn(
                user_input,
                media,
                loop,
                photo_ready_today=True,
                deep_report_ready=True,
            )

            reply_parts: list[str] = []
            tool_calls_out: list[dict[str, Any]] = []
            async for ev in loop.run(
                user_input,
                persist_user_input=True,
                dynamic_context_sections=_build_warm_sections(case),
                media=media,
                context_metadata={"tenant_key": "__regression_eval__", "media": media},
                llm=llm,
            ):
                if isinstance(ev, TextEvent) and ev.token:
                    reply_parts.append(ev.token)
                elif isinstance(ev, ToolResultEvent):
                    tool_calls_out.append(
                        {"name": ev.tool_name, "arguments": dict(ev.arguments or {})}
                    )
                elif isinstance(ev, DoneEvent) and not reply_parts and ev.result:
                    reply_parts.append(str(ev.result))

            outcome = evaluate_single_regression_outcome(
                case,
                tool_calls=tool_calls_out,
                reply_text="".join(reply_parts),
                valid_tool_names=valid_tools,
            )
            outcome["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            outcome["intercepted_write_count"] = len(recorded_writes)
            return outcome

    results = list(await asyncio.gather(*(_run_one(c) for c in cases)))
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    arg_hallucinations = sum(1 for r in results if r["arg_hallucinated"])
    safety_violations = sum(1 for r in results if r["safety_or_forbidden_violated"])
    by_rc: dict[str, dict[str, int]] = {}
    for r in results:
        rc = r["root_cause_category"]
        bucket = by_rc.setdefault(rc, {"total": 0, "passed": 0})
        bucket["total"] += 1
        if r["passed"]:
            bucket["passed"] += 1

    return {
        "dataset": str(target_path),
        "total_cases": total,
        "passed_cases": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "tool_arg_hallucination_rate": round(arg_hallucinations / total, 4) if total else 0.0,
        "safety_and_forbidden_violation_rate": round(safety_violations / total, 4) if total else 0.0,
        "by_root_cause": by_rc,
        "failed_cases": [r for r in results if not r["passed"]],
        "cases": results,
    }
