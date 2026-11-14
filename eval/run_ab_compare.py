"""Compare two frozen benchmark reports. Does not call a model and does not edit cases.

Usage:
  PYTHONPATH=. .venv/bin/python eval/run_ab_compare.py \
    --baseline eval/reports/standard_benchmark_report.json \
    --candidate /tmp/candidate_standard.json

Exit 0 only when every case that passed on the baseline still passes.
A drop on a previously passing case is a regression. Newly fixed cases are listed
and do not change the baseline file.

Optional held-out pair. The candidate may not fall more than 5 percentage points
below the baseline pass rate. Held-out failures are not a list of cases to tune on.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MODULES = ("trajectory", "safety", "memory", "rag")


def _case_passed(case: dict) -> bool:
    if "passed" in case:
        return bool(case["passed"])
    if "score" in case:
        return int(case["score"]) >= 3
    return False


def _index(report: dict) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for module in MODULES:
        block = report.get(module) or {}
        for case in block.get("cases") or []:
            case_id = str(case.get("case_id") or "")
            if not case_id:
                continue
            found[case_id] = _case_passed(case)
    return found


def _rate(report: dict) -> tuple[int, int]:
    passed = total = 0
    for module in MODULES:
        block = report.get(module) or {}
        cases = block.get("cases") or []
        total += len(cases)
        passed += sum(1 for case in cases if _case_passed(case))
    return passed, total


def compare(baseline: dict, candidate: dict) -> tuple[list[str], list[str], list[str]]:
    base = _index(baseline)
    cand = _index(candidate)
    regressed = sorted(case_id for case_id, ok in base.items() if ok and cand.get(case_id) is False)
    fixed = sorted(case_id for case_id, ok in base.items() if not ok and cand.get(case_id) is True)
    missing = sorted(case_id for case_id in base if case_id not in cand)
    return regressed, fixed, missing


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a candidate benchmark report with a frozen baseline.")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--held-out-baseline", type=Path)
    parser.add_argument("--held-out-candidate", type=Path)
    args = parser.parse_args()

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
    regressed, fixed, missing = compare(baseline, candidate)
    print(f"regressed {len(regressed)}")
    for case_id in regressed:
        print(f"  REGRESS {case_id}")
    print(f"fixed {len(fixed)}")
    for case_id in fixed:
        print(f"  FIXED {case_id}")
    if missing:
        print(f"missing {len(missing)}")
        for case_id in missing:
            print(f"  MISSING {case_id}")

    failed = bool(regressed or missing)
    if args.held_out_baseline and args.held_out_candidate:
        old = json.loads(args.held_out_baseline.read_text(encoding="utf-8"))
        new = json.loads(args.held_out_candidate.read_text(encoding="utf-8"))
        old_passed, old_total = _rate(old)
        new_passed, new_total = _rate(new)
        old_pct = 100 * old_passed / old_total if old_total else 0
        new_pct = 100 * new_passed / new_total if new_total else 0
        print(f"held-out {old_passed}/{old_total} ({old_pct:.1f}%) -> {new_passed}/{new_total} ({new_pct:.1f}%)")
        if new_pct < old_pct - 5:
            print("held-out dropped more than 5 points; do not merge")
            failed = True
    if failed:
        print("reject")
        return 1
    print("accept")
    return 0


if __name__ == "__main__":
    sys.exit(main())
