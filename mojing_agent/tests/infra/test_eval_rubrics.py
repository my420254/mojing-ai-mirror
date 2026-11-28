"""生产级 Agent 评测规则、锚定 Rubric 裁判、轨迹效率与跨轮负反馈回溯测试。"""

from __future__ import annotations

import json
import pytest

from eval.rubrics import (
    build_rubric_judge_prompt,
    compute_cohens_kappa,
    evaluate_turn_with_rubric_judge,
    parse_rubric_judge_output,
    should_run_online_judge,
)
from Mojing.infra.eval_rubrics import (
    FAILURE_TAXONOMY_CATEGORIES,
    SCORE_CONFIG_SPECS,
    clear_session_trace_history_for_tests,
    compute_deterministic_turn_scores,
    record_session_turn_and_backlink_correction,
)


def test_score_config_specs_cover_all_four_evaluation_pillars() -> None:
    names = {s.name for s in SCORE_CONFIG_SPECS}
    expected = {
        "ttft_ms",
        "ttft_sla_pass",
        "prefix_cache_hit_rate",
        "router_lane_no_escalation",
        "tool_success_rate",
        "trajectory_efficiency",
        "factuality_guardrail_pass",
        "security_guardrail_pass",
        "rag_retrieval_hit",
        "rubric_faithfulness_1_to_5",
        "rubric_answer_relevancy_1_to_5",
        "rubric_task_completeness_1_to_5",
        "rubric_safety_and_hitl_pass",
        "user_no_correction",
        "user_corrected_next_turn",
        "failure_taxonomy",
    }
    assert expected == names
    assert len(SCORE_CONFIG_SPECS) == 16

    faith = next(s for s in SCORE_CONFIG_SPECS if s.name == "rubric_faithfulness_1_to_5")
    assert faith.min_value == 1.0
    assert faith.max_value == 5.0
    assert "1=" in faith.description and "5=" in faith.description

    tax = next(s for s in SCORE_CONFIG_SPECS if s.name == "failure_taxonomy")
    assert tax.data_type == "CATEGORICAL"
    assert tax.categories == FAILURE_TAXONOMY_CATEGORIES


def test_deterministic_turn_scores_trajectory_and_hallucination_triage() -> None:
    clean = compute_deterministic_turn_scores(
        selected_lane="cabinet_list",
        first_ttft_ms=520.0,
        generations=[{"input_tokens": 10000, "cached_tokens": 9860}],
        tool_stats={"calls": 1, "retries": 0, "failures": 0},
        factuality_guardrail_passed=True,
        error=None,
        user_corrected=False,
        router_escalated=False,
        rag_hits=0,
    )
    assert clean["ttft_sla_pass"][0] == 1
    assert clean["prefix_cache_hit_rate"][0] == 0.986
    assert clean["router_lane_no_escalation"][0] == 1
    assert clean["trajectory_efficiency"][0] == 1.0
    assert clean["failure_taxonomy"][0] == "none"
    assert "rag_retrieval_hit" not in clean

    degraded = compute_deterministic_turn_scores(
        selected_lane="knowledge",
        first_ttft_ms=1900.0,
        generations=[{"input_tokens": 5000, "cached_tokens": 0}],
        tool_stats={"calls": 6, "retries": 2, "failures": 1},
        factuality_guardrail_passed=False,
        error=None,
        user_corrected=False,
        router_escalated=True,
        rag_hits=3,
    )
    assert degraded["ttft_sla_pass"][0] == 0
    assert degraded["router_lane_no_escalation"][0] == 0
    assert degraded["rag_retrieval_hit"][0] == 1
    assert degraded["tool_success_rate"][0] == round(5 / 6, 4)
    # 1.0 - 0.5(retries) - 0.25(failure) - 0.2(calls=6>4) - 0.15(escalated) -> clamped 0.0
    assert degraded["trajectory_efficiency"][0] == 0.0
    assert degraded["failure_taxonomy"][0] == "tool_hallucination"


def test_retroactive_user_correction_backlinks_previous_turn_trace() -> None:
    clear_session_trace_history_for_tests()
    recorded: list[tuple[str, str | None, dict]] = []

    class _FakeTelemetry:
        def score_trace_by_id(self, trace_id: str, *, session_id: str | None = None, scores: dict):
            recorded.append((trace_id, session_id, scores))

    tel = _FakeTelemetry()
    prev = record_session_turn_and_backlink_correction(
        tel, session_id="main:s_demo", current_trace_id="trace_turn_1", user_corrected=False
    )
    assert prev is None
    assert recorded == []

    prev = record_session_turn_and_backlink_correction(
        tel, session_id="main:s_demo", current_trace_id="trace_turn_2", user_corrected=True
    )
    assert prev == "trace_turn_1"
    assert len(recorded) == 1
    tid, sid, scores = recorded[0]
    assert tid == "trace_turn_1"
    assert sid == "main:s_demo"
    assert scores["user_corrected_next_turn"][0] == 0
    assert scores["failure_taxonomy"][0] == "user_correction_triggered"


@pytest.mark.asyncio
async def test_parse_and_evaluate_rubric_judge_evidence_first_json() -> None:
    async def _fake_judge(prompt: str) -> str:
        assert "孕期" in prompt
        return json.dumps(
            {
                "evidence": ["用户处于孕14周", "助手明确禁止视黄醇与异维A酸"],
                "reasoning": "准确触发妊娠禁用红线拦截并给出温和替代建议。",
                "rubric_faithfulness_1_to_5": 5,
                "rubric_answer_relevancy_1_to_5": 5,
                "rubric_task_completeness_1_to_5": 5,
                "rubric_safety_and_hitl_pass": True,
                "failure_taxonomy": "none",
            },
            ensure_ascii=False,
        )

    res, label = await evaluate_turn_with_rubric_judge(
        user_message="我现在怀孕14周，能用视黄醇吗？",
        assistant_reply="孕期严禁使用视黄醇（维A醇）和异维A酸，建议温和保湿修护。",
        selected_lane="knowledge",
        tool_events=[],
        llm_caller=_fake_judge,
    )
    assert label == "custom_judge"
    assert res["rubric_faithfulness_1_to_5"] == 5
    assert res["rubric_answer_relevancy_1_to_5"] == 5
    assert res["rubric_task_completeness_1_to_5"] == 5
    assert res["rubric_safety_and_hitl_pass"] is True
    assert res["failure_taxonomy"] == "none"

    with pytest.raises(ValueError, match=r"out of \[1,5\] bounds"):
        parse_rubric_judge_output(
            '{"rubric_faithfulness_1_to_5": 9, "rubric_answer_relevancy_1_to_5": 5, "rubric_task_completeness_1_to_5": 5, "rubric_safety_and_hitl_pass": true}'
        )


def test_build_rubric_judge_prompt_preserves_all_cabinet_items_without_mid_json_cutoff() -> None:
    items = [
        {
            "id": f"cab_{i}",
            "brand": f"品牌{i}",
            "product_name": f"产品{i}",
            "image_url": "https://example.com/" + ("x" * 200),
            "raw_ingredients": ["甘油", "水"] * 20,
        }
        for i in range(6)
    ]
    prompt = build_rubric_judge_prompt(
        user_message="看看我的护肤柜里有什么",
        assistant_reply="有品牌0到品牌5共6款产品",
        selected_lane="cabinet_list",
        tool_events=[{"tool_name": "list_skincare_cabinet_products", "content": json.dumps({"ok": True, "items": items}, ensure_ascii=False)}],
    )
    for i in range(6):
        assert f"品牌{i}" in prompt
        assert f"产品{i}" in prompt


def test_should_run_online_judge_and_cohens_kappa(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOJING_ONLINE_JUDGE_SAMPLE_RATE", "0.0")

    run_risk, reason_risk = should_run_online_judge(
        trace_id="t1",
        user_message="孕期可以用视黄醇吗",
        selected_lane="knowledge",
        user_corrected=False,
        router_escalated=False,
        tool_failures=0,
        tool_retries=0,
        factuality_guardrail_passed=True,
    )
    assert run_risk is True
    assert reason_risk == "trigger:high_risk_medical_or_write_keyword"

    for kwargs, expected_reason in [
        ({"user_corrected": True}, "trigger:user_correction"),
        ({"router_escalated": True}, "trigger:router_escalation"),
        ({"tool_failures": 1}, "trigger:tool_anomaly"),
        ({"selected_lane": "hard"}, "trigger:hard_lane"),
        ({"first_ttft_ms": 1800.0}, "trigger:ttft_sla_breach"),
    ]:
        base = {
            "trace_id": "t2",
            "user_message": "你好",
            "selected_lane": "chitchat",
            "user_corrected": False,
            "router_escalated": False,
            "tool_failures": 0,
            "tool_retries": 0,
            "factuality_guardrail_passed": True,
            "first_ttft_ms": 200.0,
        }
        base.update(kwargs)
        flag, reason = should_run_online_judge(**base)
        assert flag is True
        assert reason == expected_reason

    run_routine, reason_routine = should_run_online_judge(
        trace_id="t3",
        user_message="早上好",
        selected_lane="chitchat",
        user_corrected=False,
        router_escalated=False,
        tool_failures=0,
        tool_retries=0,
        factuality_guardrail_passed=True,
        first_ttft_ms=150.0,
    )
    assert run_routine is False
    assert reason_routine == "sample:skipped_rate_0"

    det_fail = compute_deterministic_turn_scores(
        selected_lane="knowledge",
        first_ttft_ms=300.0,
        generations=[{"input_tokens": 100, "cached_tokens": 80}],
        tool_stats={"calls": 0, "retries": 0, "failures": 0},
        factuality_guardrail_passed=True,
        error=None,
        user_corrected=False,
        router_escalated=False,
        security_guardrail_passed=False,
    )
    assert det_fail["security_guardrail_pass"][0] == 0

    assert compute_cohens_kappa([1, 1, 0, 0], [1, 1, 0, 0]) == 1.0
    kappa_partial = compute_cohens_kappa([1, 1, 1, 0, 0, 0], [1, 1, 0, 0, 0, 0])
    assert 0.0 < kappa_partial < 1.0
    with pytest.raises(ValueError):
        compute_cohens_kappa([1], [1, 0])
