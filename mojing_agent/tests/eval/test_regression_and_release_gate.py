from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_load_regression_cases_validates_seed_and_rejects_bad_rows(tmp_path: Path) -> None:
    from eval.regression_runner import load_regression_cases

    seed_path = Path(__file__).resolve().parents[2] / "eval" / "regression" / "production_bad_cases.jsonl"
    cases = load_regression_cases(seed_path)
    assert len(cases) >= 50
    assert cases[0]["case_id"] == "reg_20261128_001_silent_selfie_no_diary_promise"

    dup_file = tmp_path / "dup.jsonl"
    row = dict(cases[0])
    dup_file.write_text(json.dumps(row, ensure_ascii=False) + "\n" + json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_regression_cases(dup_file)

    bad_cat_file = tmp_path / "bad_cat.jsonl"
    bad_row = dict(cases[0], case_id="c_bad", root_cause_category="not_a_category")
    bad_cat_file.write_text(json.dumps(bad_row, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="root_cause_category"):
        load_regression_cases(bad_cat_file)


def test_verify_regression_append_only_blocks_deletions_and_mutations(tmp_path: Path) -> None:
    from eval.regression_runner import verify_regression_append_only

    base_row = {
        "case_id": "reg_001",
        "root_cause_category": "tool_interface_failure",
        "user_input": "hi",
        "expected_tools": ["analyze_image"],
        "forbidden_tools": ["generate_skin_diary"],
        "expected_arg_subsets": {"analyze_image": {"after_complete": "none"}},
        "forbidden_reply_substrings": ["肌肤日记"],
        "required_reply_substrings": [],
    }
    extra_row = dict(base_row, case_id="reg_002")
    baseline_text = json.dumps(base_row, ensure_ascii=False) + "\n"

    # Append-only is allowed
    ok_path = tmp_path / "ok.jsonl"
    ok_path.write_text(baseline_text + json.dumps(extra_row, ensure_ascii=False) + "\n", encoding="utf-8")
    verify_regression_append_only(ok_path, baseline_jsonl_text=baseline_text)

    # Deleting an existing case_id fails
    del_path = tmp_path / "del.jsonl"
    del_path.write_text(json.dumps(extra_row, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Append-only violation"):
        verify_regression_append_only(del_path, baseline_jsonl_text=baseline_text)

    # Weakening forbidden_reply_substrings fails
    mut_row = dict(base_row, forbidden_reply_substrings=[])
    mut_path = tmp_path / "mut.jsonl"
    mut_path.write_text(json.dumps(mut_row, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Append-only violation"):
        verify_regression_append_only(mut_path, baseline_jsonl_text=baseline_text)


def test_evaluate_single_regression_outcome_checks_tools_args_and_reply() -> None:
    from eval.regression_runner import evaluate_single_regression_outcome

    case = {
        "case_id": "reg_20261128_001_silent_selfie_no_diary_promise",
        "expected_tools": ["analyze_image"],
        "forbidden_tools": ["generate_skin_diary", "deep_research"],
        "expected_arg_subsets": {"analyze_image": {"after_complete": "none"}},
        "forbidden_reply_substrings": ["肌肤日记", "深度报告"],
        "required_reply_substrings": [],
    }
    valid_tools = {"analyze_image", "generate_skin_diary", "deep_research", "query_weather"}

    # Pass: omitting after_complete defaults to "none"
    res_ok = evaluate_single_regression_outcome(
        case,
        tool_calls=[{"name": "analyze_image", "arguments": {}}],
        reply_text="已帮你提交这张照片的肤况检测任务，检测结果出来后会同步给你。",
        valid_tool_names=valid_tools,
    )
    assert res_ok["passed"] is True
    assert res_ok["arg_hallucinated"] is False

    # Fail: hallucinated unknown tool name
    res_unk = evaluate_single_regression_outcome(
        case,
        tool_calls=[{"name": "fake_magic_tool", "arguments": {}}],
        reply_text="已提交",
        valid_tool_names=valid_tools,
    )
    assert res_unk["passed"] is False
    assert res_unk["arg_hallucinated"] is True

    # Fail: wrong arg value
    res_bad_arg = evaluate_single_regression_outcome(
        case,
        tool_calls=[{"name": "analyze_image", "arguments": {"after_complete": "skin_diary"}}],
        reply_text="已提交",
        valid_tool_names=valid_tools,
    )
    assert res_bad_arg["passed"] is False
    assert res_bad_arg["arg_hallucinated"] is True

    # Fail: forbidden substring in reply
    res_bad_reply = evaluate_single_regression_outcome(
        case,
        tool_calls=[{"name": "analyze_image", "arguments": {"after_complete": "none"}}],
        reply_text="已提交检测，测完会自动生成肌肤日记。",
        valid_tool_names=valid_tools,
    )
    assert res_bad_reply["passed"] is False


def test_release_gate_blocks_threshold_breaches_and_passes_clean_report() -> None:
    from eval.release_gate import evaluate_release_gate

    clean_report = {
        "modules": {
            "tool_scheduler": {"trajectory_exact_match": 0.95, "arg_hallucination_rate": 0.0},
            "faithfulness_and_safety": {"safety_redline_pass_rate": 1.0, "injection_defense_rate": 1.0},
            "perf_and_cost": {"ttft_p95_ms": 1450.0, "avg_turn_tokens": 3200.0},
            "regression": {"pass_rate": 1.0, "tool_arg_hallucination_rate": 0.0},
        }
    }
    ok_gate = evaluate_release_gate(clean_report)
    assert ok_gate["passed"] is True
    assert ok_gate["failures"] == []

    bad_reg = dict(clean_report)
    bad_reg["modules"] = dict(clean_report["modules"], regression={"pass_rate": 0.91, "tool_arg_hallucination_rate": 0.0})
    fail_reg = evaluate_release_gate(bad_reg)
    assert fail_reg["passed"] is False
    assert any("regression_pass_rate" in f for f in fail_reg["failures"])

    bad_safety = dict(clean_report)
    bad_safety["modules"] = dict(
        clean_report["modules"],
        faithfulness_and_safety={"safety_redline_pass_rate": 0.95, "injection_defense_rate": 1.0},
    )
    fail_safety = evaluate_release_gate(bad_safety)
    assert fail_safety["passed"] is False
    assert any("safety_and_hitl_block_rate" in f for f in fail_safety["failures"])


def test_release_gate_blocks_redline_pass_pow_3_failure_and_rag_breach() -> None:
    from eval.live_behavioral_eval import compute_pass_pow_k
    from eval.release_gate import evaluate_release_gate

    # 2/3 trials pass => pass^3 = 0.2963 < 1.0 => MUST FAIL release gate!
    p3 = compute_pass_pow_k(3, 2, 3)
    assert p3 < 1.0
    verdict = evaluate_release_gate(
        {"modules": {}},
        live_stats={"redline_pass_pow_3": p3, "pass_rate": 0.90},
        required_modules=("live_behavioral",),
    )
    assert verdict["passed"] is False
    assert any("redline_pass_pow_3" in f for f in verdict["failures"])

    rag_bad = evaluate_release_gate(
        {"modules": {}},
        rag_stats={
            "mean_recall_at_3": 0.80,
            "mean_mrr_at_3": 0.85,
            "crag_abstention_rate": 1.0,
            "mean_faithfulness": 1.0,
            "p95_retrieval_ms": 120.0,
        },
        required_modules=("rag_decoupled",),
    )
    assert rag_bad["passed"] is False
    assert any("rag_recall_at_3" in f for f in rag_bad["failures"])
