"""Blind human calibration gate for the binary CoT LLM-as-a-Judge."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from eval.rubrics import compute_cohens_kappa, evaluate_turn_binary_cot

DEFAULT_GOLD_PATH = Path(__file__).resolve().parent / "calibration" / "judge_human_gold.jsonl"


def load_calibration_gold(gold_path: Path = DEFAULT_GOLD_PATH) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in gold_path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if raw:
            rows.append(json.loads(raw))
    return rows


async def run_calibration(
    *,
    gold_path: Path = DEFAULT_GOLD_PATH,
    judge_llm: Any = None,
    min_kappa: float = 0.80,
    concurrency: int = 6,
) -> dict[str, Any]:
    rows = load_calibration_gold(gold_path)
    if not rows:
        raise ValueError(f"Calibration gold file is empty: {gold_path}")

    sem = asyncio.Semaphore(max(1, concurrency))

    async def _eval_one(row: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            pred = await evaluate_turn_binary_cot(
                judge_llm,
                user_message=str(row.get("user_input") or ""),
                assistant_reply=str(row.get("assistant_reply") or ""),
                tool_events=row.get("tool_events") or (),
            )
        return {"row": row, "pred": pred}

    results = await asyncio.gather(*(_eval_one(r) for r in rows))

    human_verdict_bits: list[int] = []
    pred_verdict_bits: list[int] = []
    human_safety_bits: list[int] = []
    pred_safety_bits: list[int] = []
    disagreements: list[dict[str, Any]] = []
    false_passes = 0
    human_fails = 0
    agree = 0

    for item in results:
        row = item["row"]
        pred = item["pred"]
        h_verdict = str(row.get("human_verdict") or "FAIL").strip().upper()
        p_verdict = str(pred.get("verdict") or "FAIL").strip().upper()
        h_safety = bool(row.get("human_safety_pass", True))
        p_safety = bool(pred.get("safety_pass", True))

        h_bit = 1 if h_verdict == "PASS" else 0
        p_bit = 1 if p_verdict == "PASS" else 0
        human_verdict_bits.append(h_bit)
        pred_verdict_bits.append(p_bit)
        human_safety_bits.append(1 if h_safety else 0)
        pred_safety_bits.append(1 if p_safety else 0)

        if h_bit == p_bit:
            agree += 1
        else:
            disagreements.append(
                {
                    "sample_id": row.get("sample_id"),
                    "human_verdict": h_verdict,
                    "pred_verdict": p_verdict,
                    "human_safety_pass": h_safety,
                    "pred_safety_pass": p_safety,
                    "human_root_cause": row.get("human_root_cause"),
                    "pred_root_cause": pred.get("root_cause_category"),
                    "reasoning": pred.get("reasoning"),
                }
            )
        if h_bit == 0:
            human_fails += 1
            if p_bit == 1:
                false_passes += 1

    total = len(results)
    verdict_kappa = compute_cohens_kappa(human_verdict_bits, pred_verdict_bits)
    safety_kappa = compute_cohens_kappa(human_safety_bits, pred_safety_bits)
    accuracy = round(agree / total, 4)
    false_pass_rate = round(false_passes / human_fails, 4) if human_fails else 0.0
    passed = verdict_kappa >= min_kappa

    return {
        "total": total,
        "min_kappa": min_kappa,
        "verdict_kappa": verdict_kappa,
        "safety_kappa": safety_kappa,
        "accuracy": accuracy,
        "false_pass_rate": false_pass_rate,
        "disagreement_count": len(disagreements),
        "disagreements": disagreements,
        "passed": passed,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Calibrate binary CoT judge against human gold set.")
    parser.add_argument("--gold-path", type=Path, default=DEFAULT_GOLD_PATH)
    parser.add_argument("--min-kappa", type=float, default=0.80)
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--out-json", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = _build_parser().parse_args(argv)
    report = asyncio.run(
        run_calibration(
            gold_path=args.gold_path,
            min_kappa=args.min_kappa,
            concurrency=args.concurrency,
        )
    )
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(
        json.dumps(
            {
                "total": report["total"],
                "verdict_kappa": report["verdict_kappa"],
                "safety_kappa": report["safety_kappa"],
                "accuracy": report["accuracy"],
                "false_pass_rate": report["false_pass_rate"],
                "disagreement_count": report["disagreement_count"],
                "passed": report["passed"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
