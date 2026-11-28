"""MojingTelemetry (Langfuse) 单元测试：成本核算、缓存防重算、测试隔离、幂等收尾与在线评分。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from Mojing.infra.langfuse_client import (
    MojingTelemetry,
    compute_generation_cost_and_usage,
)


def test_compute_generation_cost_and_usage_splits_cached_without_double_counting() -> None:
    usage_details, cost_details = compute_generation_cost_and_usage(
        "doubao-seed-2-0-pro-260215",
        {
            "input_tokens": 19684,
            "output_tokens": 160,
            "cached_tokens": 19456,
        },
    )
    assert usage_details == {
        "input": 228,
        "cache_read_input_tokens": 19456,
        "output": 160,
        "total": 19844,
    }
    assert cost_details is not None
    # uncached 228 * 0.55/1M + cached 19456 * 0.11/1M + output 160 * 2.20/1M
    expected_input_cost = round((228 * 0.55 + 19456 * 0.11) / 1_000_000.0, 8)
    expected_output_cost = round((160 * 2.20) / 1_000_000.0, 8)
    assert cost_details["input"] == expected_input_cost
    assert cost_details["output"] == expected_output_cost
    assert cost_details["total"] == round(expected_input_cost + expected_output_cost, 8)
    assert cost_details["total"] > 0

    mini_usage, mini_cost = compute_generation_cost_and_usage(
        "doubao-seed-2-0-mini-260428",
        {"input_tokens": 1000, "output_tokens": 200, "cached_tokens": 0},
    )
    assert mini_usage == {"input": 1000, "output": 200, "total": 1200}
    assert mini_cost is not None
    assert mini_cost["input"] == round(1000 * 0.08 / 1_000_000.0, 8)
    assert mini_cost["output"] == round(200 * 0.28 / 1_000_000.0, 8)


def test_telemetry_disabled_by_default_under_pytest() -> None:
    with patch.dict(
        os.environ,
        {
            "LANGFUSE_PUBLIC_KEY": "pk-test",
            "LANGFUSE_SECRET_KEY": "sk-test",
            "PYTEST_CURRENT_TEST": "tests/infra/test_langfuse_client.py::test",
        },
        clear=False,
    ):
        os.environ.pop("MOJING_LANGFUSE_FORCE_ENABLE", None)
        t = MojingTelemetry()
        assert t.is_enabled is False
        assert t.client is None


def test_trace_lifecycle_child_spans_cost_scores_and_idempotent_finish() -> None:
    fake_client = MagicMock()
    root_span = MagicMock()
    root_span.trace_id = "0123456789abcdef0123456789abcdef"
    child_router = MagicMock()
    child_gen = MagicMock()
    root_span.start_observation.side_effect = [child_router, child_gen]
    fake_client.start_observation.return_value = root_span

    with (
        patch.dict(
            os.environ,
            {
                "LANGFUSE_PUBLIC_KEY": "pk-test",
                "LANGFUSE_SECRET_KEY": "sk-test",
                "MOJING_LANGFUSE_FORCE_ENABLE": "1",
            },
            clear=False,
        ),
        patch("Mojing.infra.langfuse_client.Langfuse", return_value=fake_client),
    ):
        t = MojingTelemetry()
        assert t.is_enabled is True

        tr = t.start_trace(
            trace_id="0123456789abcdef0123456789abcdef",
            session_id="main:s1",
            user_id="user_abc",
            input_text="昨天的深度报告有吗？",
        )
        t.trace_child_span(
            tr,
            name="intent_router",
            as_type="chain",
            start_time_ns=1_000_000_000,
            end_time_ns=1_005_000_000,
            input_data="昨天的深度报告有吗？",
            output_data={"lane": "hard"},
        )
        t0 = 1_010_000_000
        t1 = 2_510_000_000
        first_tok = datetime(2026, 11, 22, 11, 0, 1, tzinfo=timezone.utc)
        t.trace_generation(
            tr,
            name="llm",
            model="doubao-seed-2-0-pro-260215",
            prompt={"last_user_message": "昨天的深度报告有吗？"},
            completion="有的哦，昨天已生成完成",
            usage={"input_tokens": 10000, "output_tokens": 100, "cached_tokens": 9000},
            start_time_ns=t0,
            end_time_ns=t1,
            completion_start_time=first_tok,
        )
        t.score_turn(
            tr,
            scores={
                "ttft_ms": (524.0, "NUMERIC", "lane=hard"),
                "factuality_guardrail_pass": (1, "BOOLEAN", "passed"),
            },
        )
        t.finish_trace(tr, output_text="有的哦，昨天已生成完成")
        # 第二次 finish_trace 必须幂等跳过，不能重复调用 end()
        t.finish_trace(tr, output_text="重复调用")

    assert root_span.end.call_count == 1
    child_router.end.assert_called_once_with(end_time=1_005_000_000)
    child_gen.end.assert_called_once_with(end_time=t1)
    gen_kwargs = root_span.start_observation.call_args_list[1].kwargs
    assert gen_kwargs["usage_details"] == {
        "input": 1000,
        "cache_read_input_tokens": 9000,
        "output": 100,
        "total": 10100,
    }
    assert gen_kwargs["cost_details"]["total"] > 0
    assert gen_kwargs["completion_start_time"] == first_tok
    assert root_span.score_trace.call_count == 2


def test_resolve_managed_prompt_version_caches_and_falls_back_on_error() -> None:
    fake_client = MagicMock()
    prompt_v4 = MagicMock()
    prompt_v4.version = 4
    prompt_v3 = MagicMock()
    prompt_v3.version = 3
    fake_client.get_prompt.side_effect = [prompt_v4, prompt_v3, RuntimeError("langfuse offline")]

    with (
        patch.dict(
            os.environ,
            {
                "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
                "LANGFUSE_SECRET_KEY": "sk-lf-test",
                "MOJING_LANGFUSE_DISABLED": "0",
                "MOJING_LANGFUSE_FORCE_ENABLE": "1",
            },
            clear=False,
        ),
        patch("Mojing.infra.langfuse_client.Langfuse", return_value=fake_client),
    ):
        t = MojingTelemetry()
        # First lookup hits client and caches v4
        assert t.resolve_managed_prompt_version("mojing.main_advisor", label="production") == 4
        assert t.resolve_managed_prompt_version("mojing.main_advisor", label="production") == 4
        assert fake_client.get_prompt.call_count == 1

        # Distinct label resolves independently
        assert t.resolve_managed_prompt_version("mojing.main_advisor", label="ab-control") == 3
        assert fake_client.get_prompt.call_count == 2

        # Error falls back safely without raising
        assert t.resolve_managed_prompt_version("mojing.main_advisor", label="missing-label", fallback_version=2) == 2
        assert fake_client.get_prompt.call_count == 3
