"""Evaluate the Novice Day 1 prompt flow from GEPA case files.

The case file is the source of truth for prompt optimization:
- `user_query` says exactly what the user says.
- `success` says exactly what must happen.
- `prompt_candidates` says which prompt surfaces are allowed to change later.

This script only compiles that readable case into the existing runner format,
executes it, and writes artifacts for prompt review / future GEPA reflection.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from script.gepa.evaluation import (  # noqa: E402
    ScoreConfig,
    evaluate_crash,
    evaluate_runner_output,
    failed_cases,
    summarize_run,
)
from script.runner.runner import run_scenario_dict  # noqa: E402


DEFAULT_CASE = ROOT / "script" / "gepa" / "cases" / "novice_day1_mock.yaml"


async def main() -> None:
    args = _parse_args()
    case_paths = _resolve_case_paths(args)

    if args.print_cases:
        print(json.dumps([str(path) for path in case_paths], ensure_ascii=False, indent=2))
        return

    compiled_cases = [_load_and_compile_case(path) for path in case_paths]

    if args.print_plan:
        print(json.dumps([item["case"] for item in compiled_cases], ensure_ascii=False, indent=2))
        return

    if args.dry_run:
        print(json.dumps([item["scenario"] for item in compiled_cases], ensure_ascii=False, indent=2))
        return

    run_dir = _run_dir(args.output_dir)
    traces_dir = run_dir / "traces"
    runner_dir = run_dir / "runner"
    traces_dir.mkdir(parents=True, exist_ok=True)
    runner_dir.mkdir(parents=True, exist_ok=True)

    config = ScoreConfig(
        measured_only=not args.all_turns,
        include_soft_checks=args.include_soft_checks,
    )
    evaluations: list[dict[str, Any]] = []
    total = len(compiled_cases) * args.repeat
    cursor = 0

    _write_json(run_dir / "cases.json", [item["case"] for item in compiled_cases])
    _write_json(run_dir / "compiled_scenarios.json", [item["scenario"] for item in compiled_cases])

    for item in compiled_cases:
        case = item["case"]
        scenario = item["scenario"]
        case_path = item["case_path"]
        for repeat in range(1, args.repeat + 1):
            cursor += 1
            label = f"{scenario['id']}__r{repeat}" if args.repeat > 1 else str(scenario["id"])
            print(f"[{cursor}/{total}] case={case['id']} repeat={repeat}")
            try:
                output = await run_scenario_dict(
                    scenario,
                    run_dir=runner_dir,
                    source=str(case_path),
                )
                _write_json(traces_dir / f"{label}.json", output)
                evaluation = evaluate_runner_output(
                    scenario_path=str(case_path),
                    runner_output=output,
                    repeat=repeat,
                    config=config,
                )
                evaluation["case_id"] = case.get("id")
                evaluation["prompt_candidates"] = case.get("prompt_candidates") or []
            except Exception as exc:
                evaluation = evaluate_crash(
                    scenario_path=str(case_path),
                    repeat=repeat,
                    error=str(exc),
                )
                evaluation["case_id"] = case.get("id")
                evaluation["prompt_candidates"] = case.get("prompt_candidates") or []

            evaluations.append(evaluation)
            if args.fail_fast and evaluation.get("failed_turns"):
                break
        if args.fail_fast and evaluations and evaluations[-1].get("failed_turns"):
            break

    failures = failed_cases(evaluations)
    summary = summarize_run(evaluations)
    _write_json(run_dir / "summary.json", summary)
    _write_json(run_dir / "case_scores.json", evaluations)
    _write_json(run_dir / "failed_cases.json", failures)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"wrote: {run_dir}")
    if failures and args.fail_exit:
        raise SystemExit(1)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run GEPA Novice Day 1 cases")
    parser.add_argument("cases", nargs="*", help="GEPA case YAML files. Defaults to novice_day1_mock.yaml.")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--all-turns", action="store_true", help="Score all turns, not just measured turns.")
    parser.add_argument("--include-soft-checks", action="store_true", help="Include soft checks in score.")
    parser.add_argument("--dry-run", action="store_true", help="Print compiled runner scenarios without running.")
    parser.add_argument("--print-cases", action="store_true", help="Print resolved case files.")
    parser.add_argument("--print-plan", action="store_true", help="Print raw case definitions.")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--fail-exit", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1:
        raise SystemExit("--repeat must be >= 1")
    return args


def _resolve_case_paths(args: argparse.Namespace) -> list[Path]:
    raw_paths = args.cases or [str(DEFAULT_CASE)]
    paths: list[Path] = []
    for raw in raw_paths:
        path = _abs_path(raw)
        if path.is_dir():
            paths.extend(sorted(path.glob("*.yaml")))
        else:
            paths.append(path)
    paths = _unique_paths(paths)
    if args.limit > 0:
        paths = paths[: args.limit]
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise SystemExit("missing case files:\n" + "\n".join(missing))
    return paths


def _load_and_compile_case(path: Path) -> dict[str, Any]:
    case = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(case, dict):
        raise SystemExit(f"case must be a YAML mapping: {path}")
    _validate_case(case, path)
    return {
        "case_path": path,
        "case": case,
        "scenario": _compile_case_to_scenario(case),
    }


def _validate_case(case: dict[str, Any], path: Path) -> None:
    if not str(case.get("id") or "").strip():
        raise SystemExit(f"case missing id: {path}")
    turns = case.get("turns")
    if not isinstance(turns, list) or not turns:
        raise SystemExit(f"case must contain non-empty turns: {path}")
    for index, turn in enumerate(turns, start=1):
        if not isinstance(turn, dict):
            raise SystemExit(f"turn {index} must be a mapping: {path}")
        has_user = "user_query" in turn
        has_action = "action" in turn or "scenario_action" in turn
        if has_user == has_action:
            raise SystemExit(f"turn {index} must contain exactly one of user_query/action: {path}")
        success = turn.get("success") or {}
        if success and not isinstance(success, dict):
            raise SystemExit(f"turn {index} success must be a mapping: {path}")


def _compile_case_to_scenario(case: dict[str, Any]) -> dict[str, Any]:
    scenario: dict[str, Any] = {
        "id": case["id"],
        "name": case.get("name") or case["id"],
        "description": case.get("goal") or case.get("description") or "",
        "agent": case.get("agent") or "main",
        "initial_stage": case.get("initial_stage") or "novice",
        "turns": [_compile_turn(turn) for turn in case.get("turns") or []],
    }
    for key in (
        "tenant_key",
        "session_key",
        "wait_side_effects_s",
        "seed",
        "session",
        "session_event_listeners",
    ):
        if key in case:
            scenario[key] = case[key]
    return scenario


def _compile_turn(turn: dict[str, Any]) -> dict[str, Any]:
    compiled: dict[str, Any] = {
        "phase": turn.get("phase") or "measured",
        "measure": bool(turn.get("measure", True)),
    }

    if "user_query" in turn:
        compiled["user"] = str(turn.get("user_query") or "")
        if "media" in turn:
            compiled["media"] = turn["media"]
    else:
        compiled["phase"] = turn.get("phase") or "setup"
        compiled["measure"] = bool(turn.get("measure", False))
        compiled["scenario_action"] = turn.get("scenario_action") or turn.get("action")

    for key in (
        "capture_prompt",
        "capture_prompt_chars",
        "wait_side_effects_s",
        "wait_until",
        "wait_until_timeout_s",
        "wait_until_interval_s",
        "tool",
    ):
        if key in turn:
            compiled[key] = turn[key]

    success = turn.get("success") or {}
    if "hard_assertions" in success:
        compiled["hard_assertions"] = success["hard_assertions"]
    if "soft_checks" in success:
        compiled["soft_checks"] = success["soft_checks"]
    if "wait_until" in success:
        compiled["wait_until"] = success["wait_until"]
    if "wait_until_timeout_s" in success:
        compiled["wait_until_timeout_s"] = success["wait_until_timeout_s"]
    if "wait_until_interval_s" in success:
        compiled["wait_until_interval_s"] = success["wait_until_interval_s"]

    return compiled


def _abs_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def _unique_paths(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def _run_dir(raw: str) -> Path:
    if raw:
        path = Path(raw)
        return path if path.is_absolute() else ROOT / path
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return ROOT / "script" / "gepa" / "runs" / f"novice_day1_{stamp}"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    asyncio.run(main())
