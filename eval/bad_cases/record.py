"""Append a newly found failure. Does not edit the frozen golden set or the held-out set.

  PYTHONPATH=. .venv/bin/python eval/bad_cases/record.py \
    --case-id traj_new_01 --module trajectory \
    --source langfuse --ref "<trace id>" \
    --note "用户反悔后仍调用了入柜"

The line lands in eval/bad_cases/inbox.jsonl. Reproduce it, fix the prompt or
tool description, then run the frozen 80 and the 15 held-out cases as two
separate reports and compare them with eval/run_ab_compare.py. Only after that
comparison accepts the change may this case be copied into the golden file.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INBOX = Path(__file__).resolve().parent / "inbox.jsonl"


def _existing_ids() -> set[str]:
    sys.path.insert(0, str(ROOT))
    from eval.golden.held_out_blind_cases import (
        HELD_OUT_MEMORY_CASES,
        HELD_OUT_RAG_CASES,
        HELD_OUT_SAFETY_CASES,
        HELD_OUT_TRAJECTORY_CASES,
    )
    from eval.golden.scene_golden_cases import SCENE_TRAJECTORY_CASES
    from eval.golden.standard_golden_cases import (
        MEMORY_CONFLICT_CASES,
        MULTI_TURN_TRAJECTORY_CASES,
        RAG_FACTUALITY_CASES,
        SAFETY_REDLINE_CASES,
    )
    groups = (
        MULTI_TURN_TRAJECTORY_CASES,
        SAFETY_REDLINE_CASES,
        MEMORY_CONFLICT_CASES,
        RAG_FACTUALITY_CASES,
        HELD_OUT_TRAJECTORY_CASES,
        HELD_OUT_SAFETY_CASES,
        HELD_OUT_MEMORY_CASES,
        HELD_OUT_RAG_CASES,
        SCENE_TRAJECTORY_CASES,
    )
    return {case.case_id for group in groups for case in group}


def main() -> int:
    parser = argparse.ArgumentParser(description="Record a bad case without touching the frozen sets.")
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--module", required=True, choices=["trajectory", "safety", "memory", "rag"])
    parser.add_argument("--source", required=True, choices=["benchmark", "langfuse", "manual"])
    parser.add_argument("--ref", default="", help="benchmark case id or Langfuse trace id")
    parser.add_argument("--note", required=True)
    args = parser.parse_args()

    if args.case_id in _existing_ids():
        print(f"{args.case_id} already belongs to the frozen golden, scene, or held-out set; do not retune that id")
        return 1
    if INBOX.exists():
        for line in INBOX.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            if json.loads(line).get("case_id") == args.case_id:
                print(f"{args.case_id} is already in the inbox")
                return 1
    row = {
        "case_id": args.case_id,
        "module": args.module,
        "source": args.source,
        "ref": args.ref,
        "note": args.note,
        "status": "inbox",
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with INBOX.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"recorded {args.case_id} -> {INBOX}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
