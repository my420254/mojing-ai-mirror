"""Module 2 专项测试：MemoryKeeper 并发写与冲突失效、RememberTool、锚定压缩状态跨重启恢复、memory_extract 显式失败。"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from Mojing.context.compressor import ContextCompressor
from Mojing.llm.messages import AssistantMessage, UserMessage
from Mojing.memory.base import MemoryItem
from Mojing.memory.keeper import MemoryKeeper
from Mojing.memory.memory_extract import make_memory_extract_executor
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.storage.session_store import SessionStore
from Mojing.tools.remember import RememberTool


class _FakeKeeperMemory:
    """支持 store/get_active/supersede/list_exact_records 的有状态 Memory 仿真对象。"""

    def __init__(self) -> None:
        self._tenant_key = "u_keeper"
        self._source = "main"
        self.active: dict[str, MemoryItem] = {}
        self.outdated: list[tuple[str, str]] = []
        self.store_calls = 0

    async def list_exact_records(self) -> list[MemoryItem]:
        return []

    async def get_active(self, key: str) -> MemoryItem | None:
        return self.active.get(key)

    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
        memory_type: str = "preference",
        importance: int = 3,
    ) -> None:
        self.store_calls += 1
        await asyncio.sleep(0.005)
        self.active[key] = MemoryItem(
            key=key,
            content=content,
            description=description,
            metadata={"memory_type": memory_type, "importance": importance, **(metadata or {})},
        )

    async def supersede(self, old_key: str, *, new_key: str) -> bool:
        if old_key not in self.active:
            return False
        self.active.pop(old_key)
        self.outdated.append((old_key, new_key))
        return True

    async def retrieve(self, query: str = "", top_k: int = 20, include_records: bool = True) -> list[MemoryItem]:
        del query, include_records
        return list(self.active.values())[:top_k]

    async def delete(self, key: str) -> None:
        self.active.pop(key, None)


class _StatefulSessionRepo:
    """持久化 messages + metadata_json->compression 的仿真 SessionRepository，模拟进程重启。"""

    def __init__(self) -> None:
        self.messages_by_key: dict[tuple[str, str], list[dict]] = {}
        self.consolidated_by_key: dict[tuple[str, str], int] = {}
        self.compression_by_key: dict[tuple[str, str], tuple[int, str]] = {}

    async def load_messages(self, tenant_key: str, session_key: str, *, device_scoped: bool = False):
        del device_scoped
        k = (tenant_key, session_key)
        return list(self.messages_by_key.get(k, [])), self.consolidated_by_key.get(k, 0)

    async def append_messages(
        self,
        tenant_key: str,
        session_key: str,
        new_messages: list[dict],
        start_seq: int,
        last_consolidated: int = 0,
        owner_user_id: str | None = None,
        binding_id: str | None = None,
    ) -> None:
        del start_seq, owner_user_id, binding_id
        k = (tenant_key, session_key)
        buf = self.messages_by_key.setdefault(k, [])
        buf.extend(new_messages)
        self.consolidated_by_key[k] = max(self.consolidated_by_key.get(k, 0), int(last_consolidated))

    async def update_consolidated(self, tenant_key: str, session_key: str, last_consolidated: int) -> None:
        self.consolidated_by_key[(tenant_key, session_key)] = int(last_consolidated)

    async def load_compression_state(self, tenant_key: str, session_key: str) -> tuple[int, str]:
        return self.compression_by_key.get((tenant_key, session_key), (0, ""))

    async def save_compression_state(
        self,
        tenant_key: str,
        session_key: str,
        *,
        cycle: int,
        summary_text: str,
    ) -> None:
        self.compression_by_key[(tenant_key, session_key)] = (int(cycle), str(summary_text))


class Module2MemoryAndAnchorTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_keeper_concurrency_idempotency_and_conflict(self) -> None:
        mem = _FakeKeeperMemory()
        keeper = MemoryKeeper(mem, tenant_key="u_keeper", source="main")

        # 5 并发写同一 topic + 同一内容：只应落盘 1 次，其余命中 unchanged 幂等去重
        outcomes = await asyncio.gather(
            *[
                keeper.store_fact(
                    key="allergen:alcohol",
                    content="用户对变性乙醇过敏，红线禁用含酒精化妆水",
                    description="酒精红线",
                    memory_type="allergy",
                    importance=5,
                )
                for _ in range(5)
            ]
        )
        self.assertEqual(mem.store_calls, 1)
        self.assertEqual(sum(1 for o in outcomes if o.status == "created"), 1)
        self.assertEqual(sum(1 for o in outcomes if o.status == "unchanged"), 4)

        # 旧事实先写入 -> 新事实覆盖并标 outdated + superseded_by
        await keeper.store_fact(
            key="routine:acid",
            content="每周三刷水杨酸两次",
            memory_type="routine_habit",
        )
        res = await keeper.store_fact(
            key="routine:acid_v2",
            content="敏感期停用一切果酸水杨酸，改用 B5 修护",
            memory_type="skin",
            importance=5,
            conflict_topics=("routine:acid",),
        )
        self.assertEqual(res.status, "updated")
        self.assertIn("routine:acid", res.superseded_keys)
        self.assertIn(("routine:acid", "routine:acid_v2"), mem.outdated)
        self.assertNotIn("routine:acid", mem.active)

        # exact record 受保护不可被普通 writer 覆盖
        rej = await keeper.store_fact(
            key="record:order_123",
            content="试图篡改精确记录",
            memory_type="record",
            writer="remember_tool",
        )
        self.assertEqual(rej.status, "rejected")
        self.assertEqual(rej.reason, "exact_record_protected")

    async def test_remember_tool_validation_and_live_pg_supersession(self) -> None:
        # 1. 空租户报错、精确记录受保护拒绝
        tool = RememberTool(db=_FakeKeeperMemory())
        fail_tenant = await tool.execute(topic="goal", content="美白", tenant_key="")
        self.assertFalse(fail_tenant.ok)
        self.assertIn("tenant_key_missing", fail_tenant.error or "")

        # 2. Live PostgreSQL 真实写入 + 同内容去重 + supersedes_topic 双时态冲突闭环
        dsn = os.getenv("AGENT_POSTGRES_DSN", "").strip()
        if not dsn:
            from pathlib import Path
            env_path = Path(__file__).resolve().parents[2] / ".env"
            if env_path.exists():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("AGENT_POSTGRES_DSN="):
                        dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
        if not dsn:
            self.skipTest("AGENT_POSTGRES_DSN unavailable")

        from Mojing.storage.postgres_database import PostgresDatabase

        db = PostgresDatabase(dsn=dsn)
        await db.connect()
        tenant = f"test-rem-{uuid.uuid4().hex[:12]}"
        pg_tool = RememberTool(db=db)
        try:
            r1 = await pg_tool.execute(
                topic="night_goal",
                content="当前核心目标是控油去闭口",
                memory_type="goal",
                importance=4,
                tenant_key=tenant,
            )
            self.assertTrue(r1.ok, r1.error)
            p1 = json.loads(r1.content)
            self.assertEqual(p1["action"], "created")

            # 同内容幂等 -> unchanged
            r2 = await pg_tool.execute(
                topic="night_goal",
                content="当前核心目标是控油去闭口",
                memory_type="goal",
                importance=4,
                tenant_key=tenant,
            )
            self.assertTrue(r2.ok)
            self.assertEqual(json.loads(r2.content)["action"], "unchanged")

            # 新主题推翻旧主题 -> night_goal 变 outdated 且指向 night_goal_new
            r3 = await pg_tool.execute(
                topic="night_goal_new",
                content="皮肤屏障受损，当前转为温和保湿修护维稳",
                memory_type="goal",
                importance=5,
                supersedes_topic="night_goal",
                tenant_key=tenant,
            )
            self.assertTrue(r3.ok)
            p3 = json.loads(r3.content)
            self.assertEqual(p3["action"], "updated")
            self.assertIn("night_goal", p3["superseded_topics"])

            async with db.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT topic, state, superseded_by
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1 AND deleted = false
                    """,
                    tenant,
                )
            by_topic = {r["topic"]: (r["state"], r["superseded_by"]) for r in rows}
            self.assertEqual(by_topic["night_goal"][0], "outdated")
            self.assertIsNotNone(by_topic["night_goal"][1])
            self.assertEqual(by_topic["night_goal_new"][0], "active")
        finally:
            async with db.acquire() as conn:
                await conn.execute("DELETE FROM agent.agent_memory_entries WHERE user_id = $1", tenant)
            await db.close()

    async def test_session_store_anchor_state_persists_across_restart_and_aligns_save(self) -> None:
        repo = _StatefulSessionRepo()
        fake_agent = MagicMock()
        fake_agent.make_context_builder = AsyncMock(return_value=None)
        fake_agent.make_tool_registry = MagicMock(return_value=None)

        class _SummaryLLM:
            async def ainvoke(self, messages, **kwargs):
                del messages, kwargs
                return AssistantMessage(
                    content=(
                        "<summary>\n"
                        "## User Intent\n用户正在咨询敏感肌修护方案。\n"
                        "## Key Constraints & Allergies\n- 对变性乙醇过敏\n"
                        "</summary>"
                    )
                )

        # 实例 1：运行超长对话并触发锚定压缩，保存至 repo
        comp1 = ContextCompressor(llm=_SummaryLLM(), max_tokens=220, keep_recent_messages=2)
        store1 = SessionStore(_SummaryLLM(), fake_agent, repo, compressor=comp1)

        loop1 = await store1.get_or_create("s_anchor", "u_anchor")
        msg_before_1 = loop1.absolute_message_count
        for i in range(6):
            loop1.messages.append(UserMessage(content=f"第{i}轮：请帮我评估这个含变性乙醇的高保湿精华能否搭配修护面霜" + "啊" * 40))
            loop1.messages.append(AssistantMessage(content=f"第{i}轮回复：建议先做耳后皮试再叠加修护面霜，注意避开变性乙醇。" + "嗯" * 40))
        await store1.save_turn("s_anchor", "u_anchor", msg_before_1)

        compressed = await store1.maybe_compress("s_anchor", "u_anchor")
        self.assertTrue(compressed)
        cyc1, sum1 = comp1.get_anchor_state(session_key="s_anchor", tenant_key="u_anchor")
        self.assertEqual(cyc1, 1)
        self.assertIn("变性乙醇", sum1)
        self.assertEqual(repo.compression_by_key[("u_anchor", "s_anchor")], (1, sum1))

        # 实例 2：模拟服务重启，全新 SessionStore + 全新 ContextCompressor 从 repo 恢复状态
        comp2 = ContextCompressor(llm=_SummaryLLM(), max_tokens=220, keep_recent_messages=2)
        store2 = SessionStore(_SummaryLLM(), fake_agent, repo, compressor=comp2)
        loop2 = await store2.get_or_create("s_anchor", "u_anchor")
        cyc2, sum2 = comp2.get_anchor_state(session_key="s_anchor", tenant_key="u_anchor")
        self.assertEqual(cyc2, 1)
        self.assertEqual(sum2, sum1)

        # 验证续聊 save_turn 下标严格对齐，不越界不丢新消息
        pre_total = len(repo.messages_by_key[("u_anchor", "s_anchor")])
        msg_before_2 = loop2.absolute_message_count
        loop2.messages.append(UserMessage(content="继续刚才说的修护面霜顺序"))
        loop2.messages.append(AssistantMessage(content="好，晚上先用 B5 精华再薄涂修护面霜。"))
        await store2.save_turn("s_anchor", "u_anchor", msg_before_2)
        post_msgs = repo.messages_by_key[("u_anchor", "s_anchor")]
        self.assertEqual(len(post_msgs), pre_total + 2)
        self.assertEqual(post_msgs[-2]["content"], "继续刚才说的修护面霜顺序")

    async def test_memory_extract_missing_template_fails_explicitly_and_marks_ledger_failed(self) -> None:
        ledger_store = MagicMock()
        ledger_store.update_ledger = AsyncMock()
        llm = MagicMock()
        task = TaskEnvelope(
            task_type="memory_extract",
            payload={
                "tenant_key": "u1",
                "session_key": "s1",
                "source": "main",
                "ledger_id": "ldg_missing_tpl",
                "dropped_messages": [{"role": "user", "content": "我酒精过敏"}],
            },
            stream=MojingTaskStream.MEMORY_EXTRACT,
            tenant_key="u1",
            session_key="s1",
        )
        with patch("Mojing.memory.memory_extract.load_compression_template", return_value=""):
            executor = make_memory_extract_executor(
                llm=llm,
                db=MagicMock(),
                memory_ledger_store=ledger_store,
            )
            with self.assertRaises(FileNotFoundError):
                await executor(task)

        ledger_store.update_ledger.assert_awaited()
        statuses = [c.kwargs.get("status") for c in ledger_store.update_ledger.await_args_list]
        self.assertIn("failed", statuses)
        self.assertNotIn("succeeded", statuses)


if __name__ == "__main__":
    unittest.main()
