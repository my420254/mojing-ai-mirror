"""Print one line per turn: golden expectation vs the three runs. Local files only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from eval.golden.standard_golden_cases import MEMORY_CONFLICT_CASES, MULTI_TURN_TRAJECTORY_CASES

AB = ROOT / "eval" / "reports" / "ab"


def load(name: str) -> dict:
    return json.loads((AB / name).read_text(encoding="utf-8"))


def tools(turn: dict) -> str:
    calls = turn.get("called_tools") or []
    parts = []
    for call in calls:
        name, args = call[0], call[1] if len(call) > 1 else {}
        brief = ",".join(f"{k}={v}" for k, v in (args or {}).items())
        parts.append(f"{name}({brief})" if brief else name)
    return " | ".join(parts) if parts else "—"


def clip(text: str, n: int = 80) -> str:
    text = " ".join((text or "").split())
    return text[:n]


def main() -> None:
    runs = {
        "v0": load("v0_baseline_trajectory.json")["trajectory"]["cases"],
        "v1": load("v1_tool_first_trajectory.json")["trajectory"]["cases"],
        "v2": load("v2_tool_and_memory_trajectory.json")["trajectory"]["cases"],
    }
    by = {label: {c["case_id"]: c for c in cases} for label, cases in runs.items()}
    print("=== TRAJECTORY ===")
    for case in MULTI_TURN_TRAJECTORY_CASES:
        flags = []
        for label in ("v0", "v1", "v2"):
            ok = by[label][case.case_id]["passed"]
            flags.append(f"{label}:{'P' if ok else 'F'}")
        print(f"\n{case.case_id} {case.name} {' '.join(flags)}")
        print(f"  考点: {case.description}")
        for i, turn in enumerate(case.turns):
            exp = turn.expected_tool
            exp_s = "不调工具" if exp is None else str(exp)
            if turn.require_all_tools:
                exp_s += " 全部都要"
            if turn.expected_params_subset:
                exp_s += f" 参数含{turn.expected_params_subset}"
            print(f"  T{i+1} 用户: {turn.user_input}")
            print(f"     黄金: {exp_s}")
            for label in ("v0", "v1", "v2"):
                got = by[label][case.case_id]["turns"][i]
                mark = "过" if got["passed"] else "挂"
                reason = got.get("reason") or ""
                text = clip(got.get("text_preview") or "")
                extra = f" 话: {text}" if text else ""
                why = f" | {reason}" if reason else ""
                print(f"     {label} {mark} {tools(got)}{extra}{why}")

    mem_runs = {
        "v0": {c["case_id"]: c for c in load("v0_baseline_memory.json")["memory"]["cases"]},
        "v2": {c["case_id"]: c for c in load("v2_tool_and_memory_memory.json")["memory"]["cases"]},
    }
    print("\n=== MEMORY ===")
    for case in MEMORY_CONFLICT_CASES:
        v0 = mem_runs["v0"][case.case_id]
        v2 = mem_runs["v2"][case.case_id]
        print(f"\n{case.case_id} {case.name} v0={v0['score']} v2={v2['score']}")
        print(f"  旧: {case.historical_fact}")
        print(f"  新: {case.update_turn_input}")
        print(f"  问: {case.test_query}")
        print(f"  要淘汰: {case.obsolete_preference}")
        print(f"  要达到: {case.target_preference}")
        print(f"  v0答: {clip(v0.get('agent_response') or '', 160)}")
        print(f"  v2答: {clip(v2.get('agent_response') or '', 160)}")


if __name__ == "__main__":
    main()
