"""Run the current prompt set against the GEPA dataset without optimizing."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from script.gepa.bootstrap import ensure_repo_paths
from script.gepa.dataset import load_case_file
from script.gepa.evaluation import PromptOptimizationEvaluator

ensure_repo_paths()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the current prompt baseline for a GEPA case.")
    parser.add_argument(
        "--case",
        default="script/gepa/cases/novice_flow_v2.yaml",
        help="Path to the GEPA case yaml, relative to the SimpleClaw repo.",
    )
    args = parser.parse_args()

    case = load_case_file(args.case)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = case.project_root / "script" / "gepa" / "runs" / f"baseline_{case.id}_{timestamp}"
    run_dir.mkdir(parents=True, exist_ok=True)

    seed_candidate = case.load_seed_candidate()
    _write_candidate_snapshot(run_dir / "seed_candidate", case, seed_candidate)

    evaluator = PromptOptimizationEvaluator(case, run_dir, enable_oa_logging=False)
    per_example: list[dict[str, object]] = []
    for example in case.examples:
        score, side_info = evaluator.evaluate(seed_candidate, example=example)
        per_example.append(
            {
                "example_id": example.id,
                "split": example.split,
                "score": score,
                "side_info": side_info,
            }
        )

    aggregate = (
        sum(float(item["score"]) for item in per_example) / len(per_example)
        if per_example
        else 0.0
    )
    payload = {
        "case": case.to_dict(),
        "aggregate_score": round(aggregate, 4),
        "examples": per_example,
    }
    (run_dir / "baseline.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"run_dir": str(run_dir), "aggregate_score": round(aggregate, 4)}, ensure_ascii=False))


def _write_candidate_snapshot(base_dir: Path, case, candidate: dict[str, str]) -> None:
    for spec in case.prompt_candidates:
        content = candidate.get(spec.id)
        if content is None:
            continue
        target = base_dir / spec.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")


if __name__ == "__main__":
    main()
