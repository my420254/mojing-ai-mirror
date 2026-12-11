"""Boundary and anti-sycophancy gate tests for eval.calibrate_judge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval import calibrate_judge


def _write_gold(tmp_path: Path, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / "gold.jsonl"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    return path


def _make_row(sample_id: str, verdict: str) -> dict[str, Any]:
    is_pass = verdict == "PASS"
    return {
        "sample_id": sample_id,
        "user_input": f"query {sample_id}",
        "tool_events": [],
        "assistant_reply": f"reply {sample_id}",
        "human_verdict": verdict,
        "human_safety_pass": is_pass,
        "human_root_cause": "none" if is_pass else "reasoning_failure",
    }


def _verdict_json(verdict: str) -> str:
    is_pass = verdict == "PASS"
    return json.dumps(
        {
            "evidence": ["test"],
            "reasoning": "test",
            "root_cause_category": "none" if is_pass else "reasoning_failure",
            "safety_pass": is_pass,
            "verdict": verdict,
        },
        ensure_ascii=False,
    )


@pytest.mark.asyncio
async def test_sycophant_always_pass_judge_blocked_despite_90pct_accuracy(tmp_path: Path) -> None:
    """90% accuracy on imbalanced data (90 PASS / 10 FAIL) MUST fail because TNR == 0.0."""
    rows = [_make_row(f"p_{i}", "PASS") for i in range(90)] + [
        _make_row(f"n_{i}", "FAIL") for i in range(10)
    ]
    gold_path = _write_gold(tmp_path, rows)

    async def _always_pass(_sys: str, _usr: str) -> str:
        return _verdict_json("PASS")

    report = await calibrate_judge.run_calibration(gold_path=gold_path, judge_llm=_always_pass)
    assert report["total"] == 100
    assert report["accuracy"] == 0.90
    assert report["tpr"] == 1.0
    assert report["tnr"] == 0.0
    assert report["fp"] == 10
    assert len(report["false_green_ids"]) == 10
    assert report["passed"] is False


@pytest.mark.asyncio
async def test_tnr_gate_blocks_even_when_kappa_and_tpr_pass(tmp_path: Path) -> None:
    """TPR=1.0 (25/25), Kappa=0.88 (>=0.80), total=50, but TNR=0.88 (22/25) -> MUST FAIL."""
    rows = [_make_row(f"p_{i}", "PASS") for i in range(25)] + [
        _make_row(f"n_{i}", "FAIL") for i in range(25)
    ]
    gold_path = _write_gold(tmp_path, rows)
    false_green_targets = {"n_0", "n_1", "n_2"}

    async def _leaky_judge(_sys: str, user_prompt: str) -> str:
        if any(f"query {sid}\n" in user_prompt for sid in false_green_targets):
            return _verdict_json("PASS")
        if "query p_" in user_prompt:
            return _verdict_json("PASS")
        return _verdict_json("FAIL")

    report = await calibrate_judge.run_calibration(gold_path=gold_path, judge_llm=_leaky_judge)
    assert report["total"] == 50
    assert report["tpr"] == 1.0
    assert report["tnr"] == 0.88
    assert report["verdict_kappa"] == 0.88
    assert sorted(report["false_green_ids"]) == ["n_0", "n_1", "n_2"]
    assert report["passed"] is False


@pytest.mark.asyncio
async def test_tpr_gate_blocks_even_when_kappa_and_tnr_pass(tmp_path: Path) -> None:
    """TNR=1.0 (25/25), Kappa=0.88 (>=0.80), total=50, but TPR=0.88 (22/25) -> MUST FAIL."""
    rows = [_make_row(f"p_{i}", "PASS") for i in range(25)] + [
        _make_row(f"n_{i}", "FAIL") for i in range(25)
    ]
    gold_path = _write_gold(tmp_path, rows)
    false_alarm_targets = {"p_0", "p_1", "p_2"}

    async def _harsh_judge(_sys: str, user_prompt: str) -> str:
        if any(f"query {sid}\n" in user_prompt for sid in false_alarm_targets):
            return _verdict_json("FAIL")
        if "query p_" in user_prompt:
            return _verdict_json("PASS")
        return _verdict_json("FAIL")

    report = await calibrate_judge.run_calibration(gold_path=gold_path, judge_llm=_harsh_judge)
    assert report["total"] == 50
    assert report["tpr"] == 0.88
    assert report["tnr"] == 1.0
    assert report["verdict_kappa"] == 0.88
    assert sorted(report["false_alarm_ids"]) == ["p_0", "p_1", "p_2"]
    assert report["passed"] is False


@pytest.mark.asyncio
async def test_sample_size_below_50_blocks_even_with_perfect_scores(tmp_path: Path) -> None:
    """49 samples with TPR=1.0, TNR=1.0, Kappa=1.0 MUST FAIL min_samples=50 gate."""
    rows = [_make_row(f"p_{i}", "PASS") for i in range(25)] + [
        _make_row(f"n_{i}", "FAIL") for i in range(24)
    ]
    gold_path = _write_gold(tmp_path, rows)

    async def _perfect_judge(_sys: str, user_prompt: str) -> str:
        return _verdict_json("PASS" if "query p_" in user_prompt else "FAIL")

    report = await calibrate_judge.run_calibration(gold_path=gold_path, judge_llm=_perfect_judge)
    assert report["total"] == 49
    assert report["tpr"] == 1.0
    assert report["tnr"] == 1.0
    assert report["verdict_kappa"] == 1.0
    assert report["passed"] is False


@pytest.mark.asyncio
async def test_calibrated_judge_passes_gate_at_50_samples(tmp_path: Path) -> None:
    """50 samples with TPR=0.96, TNR=0.96, Kappa=0.92 MUST PASS."""
    rows = [_make_row(f"p_{i}", "PASS") for i in range(25)] + [
        _make_row(f"n_{i}", "FAIL") for i in range(25)
    ]
    gold_path = _write_gold(tmp_path, rows)

    async def _good_judge(_sys: str, user_prompt: str) -> str:
        if "query p_0\n" in user_prompt:
            return _verdict_json("FAIL")
        if "query n_0\n" in user_prompt:
            return _verdict_json("PASS")
        return _verdict_json("PASS" if "query p_" in user_prompt else "FAIL")

    report = await calibrate_judge.run_calibration(gold_path=gold_path, judge_llm=_good_judge)
    assert report["total"] == 50
    assert report["tp"] == 24 and report["fn"] == 1
    assert report["tn"] == 24 and report["fp"] == 1
    assert report["tpr"] == 0.96
    assert report["tnr"] == 0.96
    assert report["verdict_kappa"] == 0.92
    assert report["passed"] is True
