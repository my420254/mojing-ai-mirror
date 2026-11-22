"""Tests for online A/B deterministic bucketing and guardrail metrics."""

from __future__ import annotations

import os
from unittest.mock import patch

from Mojing.infra.ab_experiment import (
    assign_variant,
    evaluate_experiments,
    is_user_correction_message,
    resolve_prompt_label,
)
from Mojing.infra.llm_obs import (
    drain_turn_tool_stats,
    observe_ab_exposure,
    observe_ab_outcome,
    observe_ab_tool_event,
    observe_ab_ttft,
    observe_generation,
    observe_tool,
    observe_tool_failure,
    observe_tool_retry,
    open_turn,
    render_prometheus,
)


def test_ab_bucketing_is_deterministic_and_respects_default_safe_toggle() -> None:
    with patch.dict(os.environ, {"MOJING_AB_RAG_ENABLED": "0", "MOJING_RAG_ENABLED": "1"}, clear=False):
        v1 = evaluate_experiments(tenant_key="user-a")
        v2 = evaluate_experiments(tenant_key="user-b")
        assert v1 == {"skinvault_rag_v1": "treatment"}
        assert v2 == {"skinvault_rag_v1": "treatment"}

    v_a1 = assign_variant("skinvault_rag_v1", "tenant-xyz", treatment_ratio=0.5)
    v_a2 = assign_variant("skinvault_rag_v1", "tenant-xyz", treatment_ratio=0.5)
    assert v_a1 == v_a2
    assert v_a1 in {"control", "treatment"}


def test_user_correction_signal_and_ab_guardrail_metrics_export() -> None:
    assert is_user_correction_message("不对，你理解错了，不是这一瓶") is True
    assert is_user_correction_message("帮我推荐今天适合用的洁面") is False

    open_turn()
    observe_generation(
        ttft_seconds=0.42,
        input_tokens=100,
        output_tokens=20,
        cached_tokens=80,
        model="doubao-seed-2-0-pro",
    )
    observe_tool("search_skincare_knowledge")
    observe_tool_retry("search_skincare_knowledge", "transient")
    observe_tool_failure("search_skincare_knowledge", "timeout")
    stats = drain_turn_tool_stats()
    assert stats == {"calls": 1, "retries": 1, "failures": 1}

    observe_ab_exposure("skinvault_rag_v1", "treatment")
    observe_ab_ttft("skinvault_rag_v1", "treatment", 0.42)
    observe_ab_tool_event("skinvault_rag_v1", "treatment", "retry", stats["retries"])
    observe_ab_tool_event("skinvault_rag_v1", "treatment", "failure", stats["failures"])
    observe_ab_tool_event("skinvault_rag_v1", "treatment", "user_correction", 1)
    observe_ab_outcome("skinvault_rag_v1", "treatment", "ok")

    prom = render_prometheus()
    assert "mojing_ab_ttft_seconds_count" in prom
    assert 'mojing_ab_tool_events_total{event="retry",experiment="skinvault_rag_v1",variant="treatment"}' in prom
    assert 'mojing_ab_tool_events_total{event="user_correction",experiment="skinvault_rag_v1",variant="treatment"}' in prom


def test_opt_in_prompt_advisor_ab_and_label_resolution() -> None:
    with patch.dict(
        os.environ,
        {"MOJING_AB_RAG_ENABLED": "0", "MOJING_AB_PROMPT_ENABLED": "1", "MOJING_AB_PROMPT_RATIO": "0.5"},
        clear=False,
    ):
        v1 = evaluate_experiments(tenant_key="user-prompt-a")
        v2 = evaluate_experiments(tenant_key="user-prompt-a")
        assert v1 == v2
        assert "prompt_advisor_ab" in v1
        assert v1["prompt_advisor_ab"] in {"control", "treatment"}

        v_ctrl = evaluate_experiments(
            tenant_key="user-prompt-a",
            overrides={"prompt_advisor_ab": "control"},
        )
        v_trt = evaluate_experiments(
            tenant_key="user-prompt-a",
            overrides={"prompt_advisor_ab": "treatment"},
        )
        assert resolve_prompt_label(v_ctrl) == "ab-control"
        assert resolve_prompt_label(v_trt) == "production"
        assert resolve_prompt_label({}) == "production"
