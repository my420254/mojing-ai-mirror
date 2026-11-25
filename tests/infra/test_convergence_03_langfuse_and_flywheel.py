"""Ticket 03 TDD tests for Langfuse full visibility, observability PII boundary, and A/B + Bad Case flywheel.

Covers G-OBS-01 and G-OBS-02 invariants.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace


def test_g_obs_01_observability_redaction_strips_identity_preserves_clinical_facts() -> None:
    from Mojing.infra.pii_redactor import redact_for_observability

    raw = (
        "用户手机号 13812345678，身份证 440106199203151234，住址广州市天河区体育西路108号3栋1204室，"
        "坐标 23.1291, 113.2644，密钥 Bearer sk-secret-9988776655。\n"
        "当前状态：怀孕16周（孕哺特殊期），对秘鲁香脂 +++ 强阳性过敏。\n"
        "化验指标：ALT 85 U/L，总IgE 320 IU/mL，临床诊断：轻度玫瑰痤疮。"
    )
    cleaned = redact_for_observability(raw)

    # Identity & secrets 100% masked
    assert "13812345678" not in cleaned
    assert "138****5678" in cleaned
    assert "440106199203151234" not in cleaned
    assert "23.1291, 113.2644" not in cleaned
    assert "sk-secret-9988776655" not in cleaned
    assert "1204室" not in cleaned

    # Clinical & business facts 100% preserved
    assert "怀孕16周" in cleaned
    assert "秘鲁香脂 +++ 强阳性" in cleaned
    assert "ALT 85 U/L" in cleaned
    assert "总IgE 320 IU/mL" in cleaned
    assert "轻度玫瑰痤疮" in cleaned


def test_g_obs_01_trace_summary_has_zero_truncation_and_includes_visible_tools() -> None:
    from Mojing.llm.messages import AssistantMessage, SystemMessage, ToolResultMessage, UserMessage
    from Mojing.llm.volcengine_chat_model import _summarize_messages_for_trace

    static_prompt = "STATIC_PREFIX_START " + ("S" * 2600) + " STATIC_PREFIX_END"
    dynamic_ctx = "DYNAMIC_CTX_START 孕16周 ALT 85 U/L 13812345678 " + ("D" * 1200) + " DYNAMIC_CTX_END"
    long_tool_json = json.dumps(
        {"ok": True, "allergens": ["秘鲁香脂"], "notes": "N" * 1400},
        ensure_ascii=False,
    )

    msgs = [
        SystemMessage(content=static_prompt, additional_kwargs={"cache_scope": "static_prefix"}),
        SystemMessage(content=dynamic_ctx, additional_kwargs={"cache_scope": "dynamic_tail"}),
        UserMessage(content="我怀孕了，ALT 85 U/L，能用含秘鲁香脂的面霜吗？联系13812345678"),
        AssistantMessage(content="", tool_calls=[]),
        ToolResultMessage(tool_call_id="tc_1", name="list_skincare_cabinet", content=long_tool_json),
    ]
    visible_tools = [
        {"type": "function", "function": {"name": "list_skincare_cabinet", "description": "查询护肤柜"}},
        {"type": "function", "function": {"name": "query_weather", "description": "查询天气"}},
    ]

    summary = _summarize_messages_for_trace(msgs, visible_tools=visible_tools)

    assert "static_system_prompt" in summary
    assert "STATIC_PREFIX_END" in summary["static_system_prompt"]
    assert len(summary["static_system_prompt"]) >= 2600
    assert summary.get("static_prompt_version")

    assert "dynamic_context" in summary
    assert "DYNAMIC_CTX_END" in summary["dynamic_context"]
    assert "ALT 85 U/L" in summary["dynamic_context"]
    assert "13812345678" not in summary["dynamic_context"]
    assert "138****5678" in summary["dynamic_context"]

    assert summary.get("visible_tools") == ["list_skincare_cabinet", "query_weather"]
    assert "NNNN" in summary["current_turn_tool_results"][0]["content"]
    assert len(summary["messages"]) == len(msgs)


def test_g_obs_01_langfuse_tool_call_no_1000_char_truncation_and_redacts_phone() -> None:
    from Mojing.infra.langfuse_client import MojingTelemetry

    recorded: list[dict] = []

    class _FakeSpan:
        def end(self, **_kw):
            return None

    class _FakeTrace:
        trace_id = "a" * 32
        _mojing_user_id = "u1"
        _mojing_session_id = "s1"
        _mojing_tags = []

        def start_observation(self, **kwargs):
            recorded.append(kwargs)
            return _FakeSpan()

    tel = MojingTelemetry.__new__(MojingTelemetry)
    tel._enabled = True
    tel._client = SimpleNamespace()
    import contextlib
    tel._propagate_trace_attrs = lambda **_kw: contextlib.nullcontext()
    tel._apply_span_timing_and_end = lambda *a, **kw: None

    long_result = json.dumps(
        {
            "ok": True,
            "phone": "13812345678",
            "lab": "ALT 85 U/L",
            "payload": "X" * 1600,
        },
        ensure_ascii=False,
    )
    tel.trace_tool_call(
        _FakeTrace(),
        tool_name="retrieve_evidence",
        arguments={"query": "13812345678 ALT 85 U/L"},
        result=long_result,
        duration_ms=12.3,
    )

    assert len(recorded) == 1
    out = recorded[0]["output"]
    assert len(out) > 1500
    assert "13812345678" not in out
    assert "138****5678" in out
    assert "ALT 85 U/L" in out


def test_g_obs_02_bad_case_correction_export_and_prompt_ab_comparison() -> None:
    from eval.langfuse_bad_case_miner import (
        classify_trace_bad_case,
        export_bad_cases_to_golden_format,
    )
    from eval.run_prompt_iteration_experiment import compare_prompt_versions
    from Mojing.infra.ab_experiment import is_user_correction_message
    from Mojing.infra.eval_rubrics import compute_deterministic_turn_scores

    assert is_user_correction_message("不对，我说的是眼霜不是面霜") is True
    scores = compute_deterministic_turn_scores(
        selected_lane="standard",
        first_ttft_ms=800.0,
        generations=[{"input_tokens": 1000, "cached_tokens": 900, "output_tokens": 50}],
        tool_stats={"calls": 1, "retries": 0, "failures": 0},
        factuality_guardrail_passed=True,
        error=None,
        user_corrected=True,
        router_escalated=False,
        rag_hits=0,
        security_guardrail_passed=True,
    )
    assert scores["user_no_correction"][0] == 0

    severity, reasons = classify_trace_bad_case(
        {"user_no_correction": {"value": 0}},
        include_latency=False,
    )
    assert severity == "P1_DEGRADED"
    assert any("user_correction" in r or "correction" in r for r in reasons)

    exported = export_bad_cases_to_golden_format(
        [
            {
                "trace_id": "trace-obs-02-1",
                "severity": "P1_DEGRADED",
                "reasons": reasons,
                "user_input": "不对，我说的是眼霜不是面霜",
                "assistant_output": "好的，已记录面霜",
                "context_summary": {"stage": "normal"},
                "tool_calls": ["list_skincare_cabinet"],
            }
        ]
    )
    assert len(exported) == 1
    assert exported[0]["case_id"] == "prod_trace-obs-02-1"
    assert exported[0]["user_input"] == "不对，我说的是眼霜不是面霜"
    assert exported[0]["tool_calls"] == ["list_skincare_cabinet"]

    diff_table = compare_prompt_versions(
        v1_name="v1",
        v1_metrics={"accuracy": 0.80, "ttft_p50_ms": 950.0, "avg_tokens": 6200.0},
        v2_name="v2",
        v2_metrics={"accuracy": 0.93, "ttft_p50_ms": 820.0, "avg_tokens": 4100.0},
    )
    assert diff_table["v1_name"] == "v1"
    assert diff_table["v2_name"] == "v2"
    assert round(diff_table["deltas"]["accuracy"], 4) == 0.13
    assert round(diff_table["deltas"]["ttft_p50_ms"], 1) == -130.0
    assert round(diff_table["deltas"]["avg_tokens"], 1) == -2100.0
