"""回归测试：肌肤日记 analyzedAt 北京时间、深度报告摘要清洗与纯模型上下文多轮不劫持。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace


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


def test_followup_turns_always_go_through_llm_context_without_hardcoded_hijack() -> None:
    from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
    from Mojing.llm.messages import AssistantMessage, UserMessage
    from Mojing.runtime.session_loop import DoneEvent, TextEvent

    loop_calls: list[str] = []

    class _FakeLoop:
        def __init__(self) -> None:
            self.llm = object()
            self.tool_registry = None
            self.context_builder = None
            self.messages = [
                UserMessage(content="北京今天天气怎么样"),
                AssistantMessage(content="北京今天晴，气温-1~10℃。"),
                UserMessage(content="今天的护肤策略怎么安排"),
                AssistantMessage(content="今天白天做好温和洁面、保湿和防晒即可。"),
            ]

        async def run(self, message: str, **_kwargs: object):
            loop_calls.append(message)
            reply = f"结合上下文回答：{message}"
            yield TextEvent(token=reply)
            yield DoneEvent(result=reply)

    for followup in ("明儿呢？", "明天呢"):
        tokens: list[str] = []
        done: list[str] = []

        async def _on_tok(tok: str) -> None:
            tokens.append(tok)

        async def _noop() -> None:
            return None

        loop = _FakeLoop()
        turn_ctx = {
            "container": SimpleNamespace(llm=object(), lite_llm=object(), mini_llm=object()),
            "loop": loop,
            "media": [],
            "on_lane_token": _on_tok,
            "flush_safety_gate": _noop,
            "reply_parts": tokens,
            "tool_result_events": [],
            "mark_simple_done": lambda txt: done.append(txt),
            "forced_lane": "standard",
            "obs_meta": {},
        }
        asyncio.run(
            run_self_hosted_main_turn(
                message=followup,
                tenant_key="00000000-0000-0000-0000-000000000001",
                session_key="main:s1",
                turn_ctx=turn_ctx,
            )
        )
        assert done == [f"结合上下文回答：{followup}"]

    assert loop_calls == ["明儿呢？", "明天呢"]
