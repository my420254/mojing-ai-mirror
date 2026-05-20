"""Baseline scenario evaluation entrypoint for prompt experiments."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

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
from script.runner.runner import run_scenario  # noqa: E402


DEFAULT_SET = ROOT / "script" / "gepa" / "scenario_sets" / "tool_smoke.txt"


async def main() -> None:
    args = _parse_args()
    scenarios = _resolve_scenarios(args)
    if args.dry_run:
        print(json.dumps([str(path) for path in scenarios], ensure_ascii=False, indent=2))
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
    total = len(scenarios) * args.repeat
    cursor = 0

    for scenario in scenarios:
        for repeat in range(1, args.repeat + 1):
            cursor += 1
            label = f"{scenario.stem}__r{repeat}" if args.repeat > 1 else scenario.stem
            print(f"[{cursor}/{total}] {scenario} repeat={repeat}")
            try:
                output = await run_scenario(scenario, run_dir=runner_dir)
                _write_json(traces_dir / f"{label}.json", output)
                evaluation = evaluate_runner_output(
                    scenario_path=str(scenario),
                    runner_output=output,
                    repeat=repeat,
                    config=config,
                )
            except Exception as exc:
                evaluation = evaluate_crash(
                    scenario_path=str(scenario),
                    repeat=repeat,
                    error=str(exc),
                )
            evaluations.append(evaluation)
            if args.fail_fast and evaluation.get("failed_turns"):
                break
        if args.fail_fast and evaluations and evaluations[-1].get("failed_turns"):
            break

    failures = failed_cases(evaluations)
    summary = summarize_run(evaluations)
    _write_json(run_dir / "summary.json", summary)
    _write_json(run_dir / "scenario_scores.json", evaluations)
    _write_json(run_dir / "failed_cases.json", failures)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"wrote: {run_dir}")
    if failures and args.fail_exit:
        raise SystemExit(1)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run baseline prompt evaluation scenarios")
    parser.add_argument("scenarios", nargs="*", help="Scenario YAML files or directories.")
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        dest="sets",
        help="Text file containing scenario paths, one per line.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="Output directory. Defaults to script/gepa/runs/<timestamp>.",
    )
    parser.add_argument("--repeat", type=int, default=1, help="Run every scenario N times.")
    parser.add_argument("--limit", type=int, default=0, help="Run at most N resolved scenarios.")
    parser.add_argument("--all-turns", action="store_true", help="Score all turns, not just measured turns.")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved scenarios without running them.")
    parser.add_argument(
        "--include-soft-checks",
        action="store_true",
        help="Include soft checks in the score with a small weight.",
    )
    parser.add_argument("--fail-fast", action="store_true", help="Stop on the first failed run.")
    parser.add_argument("--fail-exit", action="store_true", help="Exit 1 when failures are found.")
    args = parser.parse_args()
    if args.repeat < 1:
        raise SystemExit("--repeat must be >= 1")
    return args


def _resolve_scenarios(args: argparse.Namespace) -> list[Path]:
    raw_paths: list[str] = []
    set_files = args.sets or ([] if args.scenarios else [str(DEFAULT_SET)])
    for set_file in set_files:
        raw_paths.extend(_read_set_file(_abs_path(set_file)))
    raw_paths.extend(args.scenarios)

    paths: list[Path] = []
    for raw in raw_paths:
        path = _abs_path(raw)
        if path.is_dir():
            paths.extend(sorted(path.glob("*.yaml")))
        else:
            paths.append(path)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)

    if args.limit > 0:
        unique = unique[: args.limit]
    if not unique:
        raise SystemExit("no scenarios selected")
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise SystemExit("missing scenario files:\n" + "\n".join(missing))
    return unique


def _read_set_file(path: Path) -> list[str]:
    if not path.exists():
        raise SystemExit(f"missing scenario set: {path}")
    lines: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        lines.append(text)
    return lines


def _abs_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def _run_dir(raw: str) -> Path:
    if raw:
        path = Path(raw)
        return path if path.is_absolute() else ROOT / path
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return ROOT / "script" / "gepa" / "runs" / stamp


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    asyncio.run(main())
