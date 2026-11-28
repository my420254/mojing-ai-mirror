"""TDD tests for retiring RedisTaskQueue/subagent_dispatch, PG internal task recovery, and remember exposure."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_no_redis_task_queue_or_xreadgroup_or_subagent_dispatch_worker() -> None:
    import Mojing.runtime as rt
    import Mojing.runtime.task_queue as tq
    from Mojing.config import make_task_queue
    from Mojing.runtime.streams import MojingTaskStream

    assert not hasattr(tq, "RedisTaskQueue"), "RedisTaskQueue must be removed"
    assert not hasattr(rt, "RedisTaskQueue"), "RedisTaskQueue export must be removed"
    assert not hasattr(MojingTaskStream, "SUBAGENT_DISPATCH"), (
        "MojingTaskStream.SUBAGENT_DISPATCH must be retired"
    )
    assert not (ROOT / "Mojing/runtime/executors/subagent.py").exists(), (
        "Dead subagent_dispatch executor file must be removed"
    )

    # Scan production code for Redis Streams commands
    forbidden = ("xreadgroup", "xautoclaim", "xgroup_create")
    offenders: list[str] = []
    for py_file in (ROOT / "Mojing").rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden:
            if token in content:
                offenders.append(f"{py_file.relative_to(ROOT)}:{token}")
    assert not offenders, f"Redis Streams commands still present: {offenders}"

    # Even with REDIS_URL configured, make_task_queue() must return InMemoryTaskQueue
    old_redis = os.environ.get("REDIS_URL")
    try:
        os.environ["REDIS_URL"] = "redis://127.0.0.1:6379/0"
        q = make_task_queue()
        assert isinstance(q, tq.InMemoryTaskQueue)
        assert not hasattr(q, "_url")
    finally:
        if old_redis is None:
            os.environ.pop("REDIS_URL", None)
        else:
            os.environ["REDIS_URL"] = old_redis


def test_config_make_redis_url_independent_of_task_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    from Mojing.config import make_redis_url

    monkeypatch.setenv("RUNTIME_TASK_REDIS_URL", "")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/2")
    assert make_redis_url() == "redis://127.0.0.1:6379/2"

    monkeypatch.setenv("RUNTIME_TASK_REDIS_URL", "redis://127.0.0.1:6379/5")
    assert make_redis_url() == "redis://127.0.0.1:6379/5"


@pytest.mark.asyncio
async def test_in_memory_queue_refcounted_pending_and_pg_recovery_service() -> None:
    from Mojing.runtime.internal_recovery import InternalTaskRecoveryService
    from Mojing.runtime.streams import MojingTaskStream
    from Mojing.runtime.task_protocol import TaskEnvelope
    from Mojing.runtime.task_queue import InMemoryTaskQueue
    from Mojing.runtime.task_types import MojingTaskType

    queue = InMemoryTaskQueue()
    env1 = TaskEnvelope(
        task_id="t_post_1",
        task_type=MojingTaskType.SKIN_PROFILE_SYNC,
        stream=MojingTaskStream.SKIN_PROFILE_SYNC,
        payload={"tenant_key": "u1"},
        tenant_key="u1",
        session_key="main:s1",
    )
    await queue.enqueue(env1)
    assert queue.has_pending("t_post_1") is True

    # Simulate TaskWorker retry order: enqueue(retry) BEFORE ack(original_msg)
    msgs = await queue.consume(
        MojingTaskStream.SKIN_PROFILE_SYNC, consumer_group="mojing", consumer_name="c1"
    )
    assert len(msgs) == 1
    assert queue.has_pending("t_post_1") is True
    await queue.enqueue(env1)
    await queue.ack(msgs[0], consumer_group="mojing")
    # Must STILL be pending because retry copy is in queue!
    assert queue.has_pending("t_post_1") is True

    msgs2 = await queue.consume(
        MojingTaskStream.SKIN_PROFILE_SYNC, consumer_group="mojing", consumer_name="c1"
    )
    await queue.ack(msgs2[0], consumer_group="mojing")
    assert queue.has_pending("t_post_1") is False

    # Now test InternalTaskRecoveryService:
    # - t_already_in_mem is already pending in queue -> skipped
    # - t_orphan_dream is orphan in PG -> recovered into queue preserving task_id
    # - outbox task is excluded by repo call contract
    env_in_mem = TaskEnvelope(
        task_id="t_in_mem",
        task_type=MojingTaskType.SKIN_PROFILE_SYNC,
        stream=MojingTaskStream.SKIN_PROFILE_SYNC,
        payload={"tenant_key": "u1"},
        tenant_key="u1",
    )
    await queue.enqueue(env_in_mem)

    orphan_mem = TaskEnvelope(
        task_id="mem_orphan_99",
        task_type=MojingTaskType.MEMORY_EXTRACT,
        stream=MojingTaskStream.MEMORY_EXTRACT,
        payload={"tenant_key": "u1", "source": "main"},
        tenant_key="u1",
        scope_key="memory_extract:u1:main",
    )
    fake_repo = SimpleNamespace(
        claim_recoverable_internal_tasks=AsyncMock(return_value=[env_in_mem, orphan_mem])
    )
    recovery = InternalTaskRecoveryService(
        repo=fake_repo,
        task_queue=queue,
        interval_s=60.0,
    )
    recovered_count = await recovery.sweep_once(is_startup=True)
    assert recovered_count == 1

    # Verify excluded_task_types passed to repo includes all 4 Outbox task types + subagent_dispatch + dream
    call_kwargs = fake_repo.claim_recoverable_internal_tasks.call_args.kwargs
    excluded = set(call_kwargs["excluded_task_types"])
    assert {
        "deep_research",
        "image_analysis",
        "skin_diary_generation",
        "cabinet_product_research",
        "subagent_dispatch",
        "dream",
    }.issubset(excluded)

    mem_msgs = await queue.consume(
        MojingTaskStream.MEMORY_EXTRACT, consumer_group="mojing", consumer_name="c1"
    )
    assert len(mem_msgs) == 1
    assert mem_msgs[0].task.task_id == "mem_orphan_99"


def test_remember_tool_unlocked_and_no_orphan_skill_unlock_keys() -> None:
    from Mojing.agent.turn_orchestrator import _pre_expose_domain_tools_for_turn
    from Mojing.skills import _MAIN_AGENT_VISIBLE_SKILLS
    from Mojing.tools.builtin.skill import SKILL_UNLOCK_TOOLS
    from Mojing.tools.catalog import ToolExposureState

    # 1. SKILL_UNLOCK_TOOLS must have zero orphan keys outside _MAIN_AGENT_VISIBLE_SKILLS
    orphan_keys = set(SKILL_UNLOCK_TOOLS.keys()) - set(_MAIN_AGENT_VISIBLE_SKILLS)
    assert not orphan_keys, f"Orphan SKILL_UNLOCK_TOOLS keys found: {orphan_keys}"

    # 2. _pre_expose_domain_tools_for_turn unlocks remember on explicit memory / safety utterances
    for text in (
        "帮我记住我对水杨酸过敏",
        "记一下我现在正在备孕",
        "我对烟酰胺严重不耐受",
        "刚做完光子嫩肤要注意什么",
    ):
        exp = ToolExposureState()
        fake_loop = SimpleNamespace(tool_registry=SimpleNamespace(exposure_state=exp, availability_state=None))
        _pre_expose_domain_tools_for_turn(text, None, fake_loop)
        assert "remember" in exp.exposed_tools, f"remember not exposed for: {text}"

    # 3. Pure weather query does NOT expose remember
    exp_weather = ToolExposureState()
    fake_loop_w = SimpleNamespace(tool_registry=SimpleNamespace(exposure_state=exp_weather, availability_state=None))
    _pre_expose_domain_tools_for_turn("今天天津天气怎么样", None, fake_loop_w)
    assert "remember" not in exp_weather.exposed_tools
