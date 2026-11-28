from __future__ import annotations

from unittest.mock import MagicMock


def test_is_query_reformulation_boundaries() -> None:
    from Mojing.infra.ab_experiment import is_query_reformulation

    # Same / paraphrased intent -> True
    assert is_query_reformulation(
        "我皮肤过敏能用烟酰胺吗",
        "皮肤过敏的话可以使用烟酰胺吗",
    ) is True
    assert is_query_reformulation("我的护肤柜里有什么产品", "我的护肤柜里有什么产品") is True

    # Entity swap (Shanghai -> Beijing, or different explicit numbers) -> False
    assert is_query_reformulation(
        "帮我查一下上海今天的天气",
        "帮我查一下北京今天的天气",
    ) is False

    # Short / empty / ack -> False
    assert is_query_reformulation("好的", "好的") is False
    assert is_query_reformulation("谢谢你", "谢谢") is False
    assert is_query_reformulation("", "帮我查一下") is False


def test_session_reformulation_backlinks_prev_trace() -> None:
    from Mojing.infra.eval_rubrics import (
        clear_session_trace_history_for_tests,
        detect_and_backlink_session_signals,
    )

    clear_session_trace_history_for_tests()
    telemetry = MagicMock()

    res1 = detect_and_backlink_session_signals(
        telemetry,
        session_id="sess_reform_1",
        current_trace_id="trace_1",
        current_user_message="敏感肌晚上可以用水杨酸棉片吗",
        user_corrected=False,
    )
    assert res1["reformulated_prev_trace_id"] is None

    res2 = detect_and_backlink_session_signals(
        telemetry,
        session_id="sess_reform_1",
        current_trace_id="trace_2",
        current_user_message="敏感肌晚间能使用水杨酸棉片吗",
        user_corrected=False,
    )
    assert res2["reformulated_prev_trace_id"] == "trace_1"
    telemetry.score_trace_by_id.assert_called_once()
    args, kwargs = telemetry.score_trace_by_id.call_args
    assert args[0] == "trace_1"
    assert kwargs["scores"]["user_reformulated_next_turn"][0] == 0


def test_ab_proxy_metrics_and_thumbs_down_bad_case_funnel() -> None:
    from eval.langfuse_bad_case_miner import classify_trace_bad_case
    from Mojing.infra.llm_obs import (
        observe_ab_exposure,
        observe_ab_tool_event,
        record_user_feedback,
        reset_ab_proxy_metrics_for_tests,
        snapshot_ab_proxy_metrics,
    )

    reset_ab_proxy_metrics_for_tests()
    observe_ab_exposure("prompt_advisor_ab", "treatment")
    observe_ab_tool_event("prompt_advisor_ab", "treatment", "turn_abandoned")

    telemetry = MagicMock()
    ok = record_user_feedback(
        telemetry,
        trace_id="trace_fb_1",
        session_id="sess_fb_1",
        rating="down",
        comment="答非所问",
        ab_variants={"prompt_advisor_ab": "treatment"},
    )
    assert ok is True
    telemetry.score_trace_by_id.assert_called_once()
    _, kw = telemetry.score_trace_by_id.call_args
    assert kw["scores"]["user_thumbs_up_down"][0] == 0

    snap = snapshot_ab_proxy_metrics()
    bucket = snap[("prompt_advisor_ab", "treatment")]
    assert bucket["exposure"] == 1
    assert bucket["turn_abandoned"] == 1
    assert bucket["thumbs_down"] == 1

    sev_down, reasons_down = classify_trace_bad_case(
        {"user_thumbs_up_down": {"value": 0, "data_type": "BOOLEAN"}}
    )
    assert sev_down == "P0_CRITICAL"
    assert "P0:user_thumbs_down" in reasons_down

    sev_ref, reasons_ref = classify_trace_bad_case(
        {"user_reformulated_next_turn": {"value": 0, "data_type": "BOOLEAN"}}
    )
    assert sev_ref == "P1_DEGRADED"
    assert "P1:user_reformulated_query_next_turn" in reasons_ref
