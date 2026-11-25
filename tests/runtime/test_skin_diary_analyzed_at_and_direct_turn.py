"""TDD: 修复肌肤日记 analyzedAt 纯日期 00:00 问题、深度报告摘要清洗与直连任务毫秒级响应。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock


class _FakeConn:
    def __init__(self, sa_row: dict | None, persisted: list[tuple]) -> None:
        self._sa_row = sa_row
        self._persisted = persisted

    async def fetchrow(self, query: str, *args: object):
        if "FROM backend.skin_analyses" in query:
            return self._sa_row
        return None

    async def fetch(self, query: str, *args: object):
        return []

    async def execute(self, query: str, *args: object):
        if "INSERT INTO backend.skin_diaries" in query:
            self._persisted.append(args)
        return "INSERT 0 1"


class _AcquireCtx:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_: object) -> bool:
        return False


class _FakeDB:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def acquire(self) -> _AcquireCtx:
        return _AcquireCtx(self._conn)


def test_skin_diary_executor_sets_analyzed_at_with_shanghai_time_not_midnight() -> None:
    import json

    from Mojing.runtime.executors.skin_diary import _execute_external_skin_diary
    from Mojing.runtime.task_protocol import TaskEnvelope
    from Mojing.runtime.task_types import MojingTaskType

    # 2026-11-25 10:21:35 UTC == 2026-11-25 18:21:35 Asia/Shanghai
    photo_ts = datetime(2026, 11, 25, 10, 21, 35, tzinfo=UTC)
    persisted: list[tuple] = []
    conn = _FakeConn(
        sa_row={
            "task_id": "img-task-1",
            "image_url": "https://example.com/face.jpg",
            "created_at": photo_ts,
        },
        persisted=persisted,
    )
    db = _FakeDB(conn)
    task = TaskEnvelope(
        task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        stream="skin_diary",
        tenant_key="00000000-0000-0000-0000-000000000001",
        session_key="main:s1",
        payload={
            "diary_date": "2026-11-25",
            "user_md": "# 用户档案",
        },
    )

    async def fake_generator(*, diary_date: str, user_md: str):
        del diary_date, user_md
        return SimpleNamespace(
            state="stable",
            stateLabel="今日状态稳定！",
            summary="今日状态很不错",
            chips=[],
            morningSteps=[],
            eveningSteps=[],
        )

    res = asyncio.run(
        _execute_external_skin_diary(
            task,
            skin_diary_service=None,
            runtime_task_repo=SimpleNamespace(_db=db),
            activation_service=None,
            diary_generator=fake_generator,
        )
    )
    assert res.status == "succeeded"
    assert len(persisted) == 1
    payload_json = json.loads(persisted[0][-1])
    assert payload_json["analyzedAt"] == "2026-11-25 18:21:35"


def test_clean_deep_report_summary_strips_markdown_tables_and_footnotes() -> None:
    from Mojing.runtime.executors.deep_report import _clean_deep_report_summary

    raw = "# 杨小镜个人护肤方案报告 ## 一、肤况总览 | 信号名称 | 分布区域 | 核心机制 | |:---|:---|:---| | 雀斑 | 鼻子 | 紫外线 [^1][^2] |"
    out1 = _clean_deep_report_summary(
        raw,
        overview_json={"introText": "魔镜已经记录下你的五维肌肤能量，整体状态稳稳在线。"},
        signal_names=["雀斑", "PIH黑痘印", "大美女"],
    )
    assert "#" not in out1
    assert "|" not in out1
    assert "[^" not in out1
    assert "雀斑" in out1

    out2 = _clean_deep_report_summary(raw, overview_json={}, signal_names=[])
    assert "#" not in out2
    assert "|" not in out2
    assert ":---" not in out2
    assert "信号名称" not in out2
    assert "雀斑" in out2


def test_direct_async_task_intent_executes_tool_with_zero_llm_calls_and_preserves_questions() -> None:
    import json

    from Mojing.agent.turn_orchestrator import (
        _resolve_direct_async_task_intent,
        run_self_hosted_main_turn,
    )
    from Mojing.tools.base import Tool, ToolResult
    from Mojing.tools.catalog import ToolExposureState
    from Mojing.tools.registry import ToolRegistry

    # 1. Explicit triggers match; questions / multi-intent discussions do NOT match
    assert _resolve_direct_async_task_intent("给我生成肌肤日记") == ("generate_skin_diary", {})
    assert _resolve_direct_async_task_intent("做今日的肌肤日记") == ("generate_skin_diary", {})
    refresh_match = _resolve_direct_async_task_intent("刷新今日肌肤日记")
    assert refresh_match is not None
    assert refresh_match[0] == "generate_skin_diary"
    assert refresh_match[1].get("regeneration_reason")
    assert _resolve_direct_async_task_intent("我想做深度报告") == ("deep_research", {})
    assert _resolve_direct_async_task_intent("为什么我的肌肤日记显示闭口？") is None
    assert _resolve_direct_async_task_intent("深度报告里的雀斑是什么意思") is None

    # 2. Full turn execution invokes deferred tool directly with ZERO LLM calls and emits task card
    called_args: list[dict] = []

    class _DummySkinDiaryTool(Tool):
        name = "generate_skin_diary"
        description = "dummy"
        parameters = {"type": "object", "properties": {}}
        should_defer = True

        async def execute(self, **kwargs: object) -> ToolResult:
            called_args.append(dict(kwargs))
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": True,
                        "action": "submitted",
                        "status": "queued",
                        "task_id": "t-123",
                        "card": {"card_kind": "task", "task_id": "t-123"},
                    },
                    ensure_ascii=False,
                ),
                ok=True,
            )

    exposure = ToolExposureState()
    reg = ToolRegistry(exposure_state=exposure)
    reg.register(_DummySkinDiaryTool())

    llm_called = False

    class _NeverCalledLLM:
        def astream(self, *_args: object, **_kwargs: object):
            nonlocal llm_called
            llm_called = True
            raise AssertionError("LLM must not be invoked for unambiguous direct async task")

    tokens: list[str] = []
    cards: list[dict] = []
    done_texts: list[str] = []
    q: asyncio.Queue = asyncio.Queue()

    async def _on_token(tok: str) -> None:
        tokens.append(tok)

    async def _flush() -> None:
        return None

    loop = SimpleNamespace(
        messages=[],
        tool_registry=reg,
        llm=_NeverCalledLLM(),
        context_builder=None,
    )
    container = SimpleNamespace(
        llm=_NeverCalledLLM(),
        lite_llm=_NeverCalledLLM(),
        mini_llm=_NeverCalledLLM(),
    )
    turn_ctx = {
        "container": container,
        "loop": loop,
        "media": [],
        "on_lane_token": _on_token,
        "flush_safety_gate": _flush,
        "reply_parts": tokens,
        "tool_result_events": [],
        "queue": q,
        "extract_card": lambda raw: json.loads(raw).get("card"),
        "on_card": lambda c: (cards.append(c) or c),
        "mark_simple_done": lambda txt: done_texts.append(txt),
        "forced_lane": "standard",
        "obs_meta": {},
    }

    asyncio.run(
        run_self_hosted_main_turn(
            message="给我生成肌肤日记",
            tenant_key="00000000-0000-0000-0000-000000000001",
            session_key="main:s1",
            turn_ctx=turn_ctx,
        )
    )

    assert llm_called is False
    assert len(called_args) == 1
    assert len(cards) == 1
    assert cards[0]["task_id"] == "t-123"
    assert len(done_texts) == 1
    assert "肌肤日记" in done_texts[0]
    assert len(loop.messages) == 2


