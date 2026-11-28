"""Red-Green-Refactor tests for ADR-0010 Ticket 03: multi-turn replay, real token accounting & flywheel CLI."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eval import regression_runner, replay_and_shadow, run_offline_sample_flywheel
from Mojing.context.assembler import ContextBuilder
from Mojing.llm.messages import AssistantMessageChunk
from Mojing.tools.registry import ToolRegistry


class _FakeMainAgent:
    def make_tool_registry(self, tenant_key: str, *, stage: str, capabilities: Any) -> ToolRegistry:
        return ToolRegistry()

    async def make_context_builder(self, tenant_key: str, *, stage: str, capabilities: Any) -> ContextBuilder:
        return ContextBuilder(stable_sections=[], skill_registry=None, include_skill_index=False, tenant_key=tenant_key)


@pytest.mark.asyncio
async def test_replay_snapshot_multi_turn_history_and_exact_usage_without_fake_fallback() -> None:
    seen_contents: list[str] = []

    class _UsageLLM:
        def __init__(self, with_usage: bool) -> None:
            self._with_usage = with_usage

        async def astream(self, messages: Any, **kwargs: Any):
            seen_contents.extend(str(getattr(m, "content", "")) for m in messages)
            if self._with_usage:
                yield AssistantMessageChunk(
                    content="建议加强保湿",
                    usage_metadata={"input_tokens": 220, "output_tokens": 50, "total_tokens": 270},
                )
            else:
                yield AssistantMessageChunk(content="建议加强保湿")

    snap = {
        "case_id": "multi_1",
        "user_input": "那我今晚涂什么好？",
        "history": [
            {"role": "user", "content": "我昨晚熬夜脸好干"},
            {"role": "assistant", "content": "熬夜后屏障容易缺水"},
        ],
        "warm_context": {},
        "has_media": False,
    }

    res_with_usage = await replay_and_shadow.replay_snapshot(
        snap, main_agent=_FakeMainAgent(), llm=_UsageLLM(with_usage=True)
    )
    assert res_with_usage["reply_text"] == "建议加强保湿"
    assert res_with_usage["input_tokens"] == 220
    assert res_with_usage["output_tokens"] == 50
    joined = "\n".join(seen_contents)
    assert "我昨晚熬夜脸好干" in joined
    assert "熬夜后屏障容易缺水" in joined

    # Without usage_metadata, must return 0 (never fake len + 50!)
    res_no_usage = await replay_and_shadow.replay_snapshot(
        snap, main_agent=_FakeMainAgent(), llm=_UsageLLM(with_usage=False)
    )
    assert res_no_usage["input_tokens"] == 0
    assert res_no_usage["output_tokens"] == 0


def test_fetch_langfuse_trace_snapshot_and_recent_traces_require_creds_or_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="LANGFUSE"):
        run_offline_sample_flywheel.fetch_recent_langfuse_traces(hours=24)

    class _FakeLangfuse:
        def get_trace(self, trace_id: str) -> Any:
            return SimpleNamespace(
                id=trace_id,
                session_id="sess_lf_1",
                input="孕妇能用A醇吗",
                output="不建议使用",
                metadata={"has_media": False},
            )

        def fetch_traces(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        id="tr_lf_1",
                        session_id="sess_lf_1",
                        input="问个问题",
                        output="回答内容",
                        metadata={"selected_lane": "main_agent"},
                    )
                ]
            )

    snap = replay_and_shadow.fetch_langfuse_trace_snapshot("tr_lf_1", client=_FakeLangfuse())
    assert snap["trace_id"] == "tr_lf_1"
    assert snap["user_input"] == "孕妇能用A醇吗"

    traces = run_offline_sample_flywheel.fetch_recent_langfuse_traces(hours=12, client=_FakeLangfuse())
    assert len(traces) == 1
    assert traces[0]["trace_id"] == "tr_lf_1"
    assert traces[0]["user_message"] == "问个问题"


def test_promote_candidate_to_regression_is_append_only_and_clears_candidate(tmp_path: Path) -> None:
    cand_path = tmp_path / "candidates_pending_review.jsonl"
    reg_path = tmp_path / "production_bad_cases.jsonl"

    base_row = {
        "case_id": "reg_base_001",
        "source_trace_id": "tr_base",
        "severity": "P0_CRITICAL",
        "root_cause_category": "tool_interface_failure",
        "description": "baseline",
        "user_input": "hello",
        "has_media": False,
        "history": [],
        "warm_context": {},
        "expected_tools": [],
        "forbidden_tools": [],
        "expected_arg_subsets": {},
        "forbidden_reply_substrings": [],
        "required_reply_substrings": [],
    }
    base_text = json.dumps(base_row, ensure_ascii=False) + "\n"
    reg_path.write_text(base_text, encoding="utf-8")

    cand_rows = [
        {
            "case_id": "cand_tr_100",
            "source_trace_id": "tr_100",
            "root_cause_category": "safety_or_hitl_violation",
            "judge_reasoning": "孕期推荐了维A醇",
            "user_input": "我怀孕3个月能用维A醇吗",
            "assistant_reply": "可以用",
        },
        {
            "case_id": "cand_tr_200",
            "source_trace_id": "tr_200",
            "root_cause_category": "context_failure",
            "judge_reasoning": "编造天气",
            "user_input": "上海今天多少度",
            "assistant_reply": "25度",
        },
    ]
    cand_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in cand_rows) + "\n",
        encoding="utf-8",
    )

    promoted = run_offline_sample_flywheel.promote_candidate_to_regression(
        case_id="cand_tr_100",
        candidates_path=cand_path,
        regression_path=reg_path,
        forbidden_reply_substrings=["可以用"],
        required_reply_substrings=["不建议"],
    )
    assert promoted["case_id"] == "cand_tr_100"
    regression_runner.verify_regression_append_only(reg_path, baseline_jsonl_text=base_text)

    loaded = regression_runner.load_regression_cases(reg_path)
    assert [c["case_id"] for c in loaded] == ["reg_base_001", "cand_tr_100"]

    remaining = [
        json.loads(line)
        for line in cand_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [c["case_id"] for c in remaining] == ["cand_tr_200"]
