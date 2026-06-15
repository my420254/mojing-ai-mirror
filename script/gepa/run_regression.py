"""Run a named GEPA regression suite against the current prompt set."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.dataset import CaseSpec, load_case_file
from script.gepa.evaluation import PromptOptimizationEvaluator

ensure_repo_paths()


DEFAULT_REGRESSION_SET = "script/gepa/regression_sets/novice.yaml"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a SimpleClaw GEPA regression suite.")
    parser.add_argument(
        "--set",
        default=DEFAULT_REGRESSION_SET,
        help="Path to regression set yaml, relative to the SimpleClaw repo.",
    )
    parser.add_argument(
        "--suite",
        default="novice_fast_regression",
        help="Suite id inside the regression set yaml.",
    )
    parser.add_argument("--list", action="store_true", help="List suites without running.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and print selected cases without running.")
    args = parser.parse_args()

    set_path = Path(args.set).resolve()
    raw = yaml.safe_load(set_path.read_text(encoding="utf-8")) or {}
    suites = raw.get("suites") or {}
    if not isinstance(suites, dict) or not suites:
        raise SystemExit(f"No suites found in {set_path}")

    if args.list:
        print(json.dumps(_suite_listing(raw), ensure_ascii=False, indent=2))
        return

    suite = suites.get(args.suite)
    if not isinstance(suite, dict):
        raise SystemExit(f"Unknown suite '{args.suite}'. Available: {', '.join(sorted(suites))}")

    case_paths = [str(item) for item in (suite.get("cases") or [])]
    if not case_paths:
        raise SystemExit(f"Suite '{args.suite}' has no cases.")

    min_score = float(suite.get("min_score", 0.0))
    require_hard_score = suite.get("require_hard_score")
    required_hard = None if require_hard_score is None else float(require_hard_score)

    if args.dry_run:
        cases = [load_case_file(path) for path in case_paths]
        payload = {
            "set": raw.get("id") or set_path.stem,
            "suite": args.suite,
            "min_score": min_score,
            "require_hard_score": required_hard,
            "cases": [
                {
                    "id": case.id,
                    "path": str(case.case_path),
                    "examples": [example.id for example in case.examples],
                    "target_score": case.target_score,
                }
                for case in cases
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    first_case = load_case_file(case_paths[0])
    run_dir = (
        first_case.project_root
        / "script"
        / "gepa"
        / "runs"
        / f"regression_{args.suite}_{timestamp}"
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    results = [
        _run_case(path, run_dir=run_dir)
        for path in case_paths
    ]
    aggregate = sum(item["aggregate_score"] for item in results) / len(results)
    passed = all(
        item["aggregate_score"] >= min_score
        and (required_hard is None or item["min_hard_score"] >= required_hard)
        for item in results
    )
    payload = {
        "set": raw.get("id") or set_path.stem,
        "suite": args.suite,
        "description": suite.get("description") or "",
        "run_dir": str(run_dir),
        "min_score": min_score,
        "require_hard_score": required_hard,
        "aggregate_score": round(aggregate, 4),
        "passed": passed,
        "cases": results,
    }
    (run_dir / "regression.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(payload, ensure_ascii=False))


def _run_case(path: str, *, run_dir: Path) -> dict[str, Any]:
    case = load_case_file(path)
    case_dir = run_dir / case.id
    case_dir.mkdir(parents=True, exist_ok=True)

    seed_candidate = case.load_seed_candidate()
    _write_candidate_snapshot(case_dir / "seed_candidate", case, seed_candidate)

    evaluator = PromptOptimizationEvaluator(case, case_dir, enable_oa_logging=False)
    per_example: list[dict[str, Any]] = []
    for example in case.examples:
        score, side_info = evaluator.evaluate(seed_candidate, example=example)
        scoring = side_info.get("Overall Scoring", {})
        evaluator_result = side_info.get("Evaluator Result", {})
        per_example.append(
            {
                "example_id": example.id,
                "split": example.split,
                "score": score,
                "hard_score": scoring.get("hard_score"),
                "behavior_score": scoring.get("behavior_score"),
                "failed_checks": evaluator_result.get("failed_checks", []),
            }
        )

    aggregate = sum(float(item["score"]) for item in per_example) / len(per_example)
    hard_scores = [
        float(item["hard_score"])
        for item in per_example
        if item.get("hard_score") is not None
    ]
    payload = {
        "case_id": case.id,
        "case_path": str(case.case_path),
        "aggregate_score": round(aggregate, 4),
        "min_hard_score": round(min(hard_scores), 4) if hard_scores else 1.0,
        "examples": per_example,
    }
    (case_dir / "baseline.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload


def _write_candidate_snapshot(base_dir: Path, case: CaseSpec, candidate: dict[str, str]) -> None:
    for spec in case.prompt_candidates:
        content = candidate.get(spec.id)
        if content is None:
            continue
        target = base_dir / spec.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")


def _suite_listing(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "set": raw.get("id") or "",
        "name": raw.get("name") or "",
        "suites": {
            key: {
                "description": value.get("description") or "",
                "min_score": value.get("min_score"),
                "require_hard_score": value.get("require_hard_score"),
                "case_count": len(value.get("cases") or []),
                "cases": value.get("cases") or [],
            }
            for key, value in (raw.get("suites") or {}).items()
        },
    }


if __name__ == "__main__":
    main()
