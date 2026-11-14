"""Run three prompt versions on the frozen trajectory set, then memory for v0 and v2.

Does not write the frozen standard report. Each run goes to eval/reports/ab/.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "bin" / "python"
RUNNER = ROOT / "eval" / "run_interview_benchmark.py"
COMPARE = ROOT / "eval" / "run_ab_compare.py"


def run(module: str, prompt: str) -> int:
    cmd = [
        str(PY),
        str(RUNNER),
        "--module",
        module,
        "--prompt-file",
        str(ROOT / "eval" / "prompts" / prompt),
        "--concurrency",
        "4",
    ]
    print(f"===== START {module} {prompt} =====", flush=True)
    completed = subprocess.run(cmd, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    print(f"===== END {module} {prompt} exit {completed.returncode} =====", flush=True)
    return completed.returncode


def compare(baseline: str, candidate: str) -> int:
    cmd = [str(PY), str(COMPARE), "--baseline", str(ROOT / baseline), "--candidate", str(ROOT / candidate)]
    print(f"===== COMPARE {candidate} =====", flush=True)
    completed = subprocess.run(cmd, cwd=ROOT)
    print(f"===== COMPARE exit {completed.returncode} =====", flush=True)
    return completed.returncode


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if not os.getenv("VOLCENGINE_MAIN_API_KEY"):
        print("VOLCENGINE_MAIN_API_KEY missing", flush=True)
        return 1
    print("model", os.getenv("VOLCENGINE_MODEL") or "doubao-seed-2-0-pro-260215", flush=True)
    jobs = [
        ("trajectory", "v0_baseline.txt"),
        ("trajectory", "v1_tool_first.txt"),
        ("trajectory", "v2_tool_and_memory.txt"),
        ("memory", "v0_baseline.txt"),
        ("memory", "v2_tool_and_memory.txt"),
    ]
    failed = 0
    for module, prompt in jobs:
        if run(module, prompt) != 0:
            failed += 1
    pairs = [
        ("eval/reports/ab/v0_baseline_trajectory.json", "eval/reports/ab/v1_tool_first_trajectory.json"),
        ("eval/reports/ab/v0_baseline_trajectory.json", "eval/reports/ab/v2_tool_and_memory_trajectory.json"),
        ("eval/reports/ab/v0_baseline_memory.json", "eval/reports/ab/v2_tool_and_memory_memory.json"),
    ]
    for baseline, candidate in pairs:
        if not (ROOT / candidate).exists() or not (ROOT / baseline).exists():
            print(f"skip compare, missing {baseline} or {candidate}", flush=True)
            failed += 1
            continue
        if compare(baseline, candidate) != 0:
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
