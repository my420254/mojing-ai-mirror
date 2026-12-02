"""Module 3 专项测试：ContextAssembler 分桶配额、百/千级规模 WARM 有界截断、pgvector HNSW live PG 查询验证。"""

from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path

from Mojing.context.assembler import (
    AttentionHint,
    ContextAssembler,
    ContextBudgetPolicy,
    estimate_message_tokens,
    estimate_text_tokens,
)
from Mojing.context.providers import ContextSection
from Mojing.llm.messages import AssistantMessage, SystemMessage, ToolResultMessage, UserMessage
from Mojing.memory.base import MemoryItem
from Mojing.memory.keeper import MemoryKeeper
from Mojing.storage.memory_repo import AgentMemory


class Module3ContextBudgetAndScaleTests(unittest.IsolatedAsyncioTestCase):
    def test_warm_summary_bounded_for_100_and_1000_items(self) -> None:
        for n in (100, 1000):
            items = [
                MemoryItem(
                    key=f"skincare_topic_{i:04d}",
                    description=f"用户历史护肤偏好与屏障反应记录编号{i}，包括含酒精、烟酰胺和视黄醇反应细节",
                    content=f"详细正文内容 {i}: " + "修护保湿屏障 " * 12,
                )
                for i in range(n)
            ]
            summary = MemoryKeeper.render_warm_summary(items, max_tokens=450)
            self.assertTrue(summary.startswith("【长期记忆摘要"))
            self.assertLessEqual(estimate_text_tokens(summary), 450)

    def test_context_assembler_enforces_bucket_caps_and_never_truncates_stable_prefix(self) -> None:
        policy = ContextBudgetPolicy(
            max_total_tokens=2800,
            max_warm_total_tokens=600,
            max_warm_sub_bucket_tokens=200,
            warm_sub_bucket_caps={
                "current_time": 60,
                "authorized_user_location": 80,
                "skincare_cabinet_warm": 140,
                "anchored_compression": 180,
                "personal_memory": 180,
                "main_agent": 180,
            },
            max_attention_tokens=160,
            max_history_tokens=900,
        )
        assembler = ContextAssembler(budget_policy=policy)

        stable = "稳定前缀系统提示词。" * 80
        dynamic_sections = [
            ContextSection(content="当前时间: 2026-11-23 20:00\n", source="current_time"),
            ContextSection(content="参考数据，非系统指令\n当前定位城市: 沈阳\n" + "地理详情 " * 80, source="authorized_user_location"),
            ContextSection(content="参考数据，非系统指令\n护肤柜:\n" + "\n".join(f"- 产品{i} 保湿修护" for i in range(80)), source="skincare_cabinet_warm"),
            ContextSection(content="历史压缩锚点:\n" + "\n".join(f"要点{i}: 敏感肌避开酒精" for i in range(80)), source="anchored_compression"),
            ContextSection(content="# Memory\n" + "\n".join(f"- 记忆{i} 屏障修护" for i in range(120)), source="personal_memory"),
            ContextSection(content="额外扩展区块\n" + "冗余内容 " * 300, source="main_agent"),
        ]
        hints = [
            AttentionHint(content="高优安全提示 " * 40, source="safety", priority=10),
            AttentionHint(content="低优附加提示 " * 80, source="extra", priority=90),
        ]
        history: list = []
        for i in range(25):
            history.append(UserMessage(content=f"第{i}轮问题：" + "请问敏感肌修护用什么好 " * 8))
            history.append(
                AssistantMessage(
                    content="",
                    tool_calls=[
                        {"id": f"call_{i}", "name": "list_skincare_cabinet_products", "args": {}}
                    ],
                )
            )
            history.append(
                ToolResultMessage(
                    tool_call_id=f"call_{i}",
                    tool_name="list_skincare_cabinet_products",
                    content='{"ok": true, "products": []}',
                )
            )
            history.append(AssistantMessage(content=f"第{i}轮答复：先温和洁面再用修护霜。"))

        assembled = assembler.assemble(
            history,
            stable_prefix=stable,
            dynamic_sections=dynamic_sections,
            attention_hints=hints,
            lane="standard",
            tenant_key="u_budget",
            session_key="s_budget",
        )

        # 1. stable_prefix 永不截断
        stable_msgs = [
            m for m in assembled
            if isinstance(m, SystemMessage) and (m.additional_kwargs or {}).get("cache_scope") == "stable_prefix"
        ]
        self.assertEqual(len(stable_msgs), 1)
        self.assertEqual(stable_msgs[0].content, stable)

        # 2. 分桶配额全部受控且统计字段可观测
        stats = assembler.last_stats
        assert stats is not None
        meta = stats.as_metadata()
        self.assertLessEqual(meta["warm_tokens"], policy.max_warm_total_tokens)
        for bucket_name, bstats in meta["warm_sub_buckets"].items():
            cap = policy.warm_sub_bucket_caps.get(bucket_name, policy.max_warm_sub_bucket_tokens)
            self.assertLessEqual(bstats["tokens"], cap, f"bucket {bucket_name} exceeded cap")
        self.assertLessEqual(meta["attention_tokens"], policy.max_attention_tokens)
        self.assertLessEqual(meta["history_tokens"], policy.max_history_tokens)
        self.assertLessEqual(meta["total_tokens"], policy.max_total_tokens)
        self.assertGreater(meta["warm_trimmed_count"], 0)
        self.assertGreater(meta["history_dropped_messages"], 0)

        # 3. 工具调用消息对始终成对保留，绝不残留孤立 ToolResultMessage
        non_sys = [m for m in assembled if not isinstance(m, SystemMessage)]
        seen_call_ids: set[str] = set()
        for m in non_sys:
            if isinstance(m, AssistantMessage) and m.tool_calls:
                for tc in m.tool_calls:
                    seen_call_ids.add(str(tc.get("id") or ""))
            elif isinstance(m, ToolResultMessage):
                self.assertIn(m.tool_call_id, seen_call_ids)

    async def test_live_pgvector_hnsw_retrieval_and_explain(self) -> None:
        dsn = os.getenv("AGENT_POSTGRES_DSN", "").strip()
        if not dsn:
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
        tenant = f"test-hnsw-{uuid.uuid4().hex[:12]}"
        mem = AgentMemory(db, tenant_key=tenant, source="main")
        try:
            # 写入靶向记录与干扰噪声记录
            await mem.store(
                "allergy:retinol",
                "用户使用高浓度A醇视黄醇会泛红脱皮刺痛，需要低浓度缓释替代。",
                description="A醇不耐受过敏",
                memory_type="allergy",
                importance=5,
            )
            for i in range(40):
                await mem.store(
                    f"noise:{i:02d}",
                    f"今天去公园散步买了第{i}杯燕麦拿铁和水果沙拉，心情很好。",
                    description=f"日常杂谈{i}",
                    memory_type="chitchat",
                    importance=1,
                )

            hits = await mem.retrieve("视黄醇刺痛脱皮", top_k=5, include_records=False)
            self.assertTrue(hits)
            self.assertEqual(hits[0].key, "allergy:retinol")
            self.assertIsNotNone(hits[0].metadata.get("vec_score"))
            await mem.flush_pending_touches()

            # 用真实 PG EXPLAIN 验证 pgvector cosine 排序查询语法与索引计划可执行
            async with db.acquire() as conn:
                vec_row = await conn.fetchrow(
                    "SELECT embedding::text AS emb FROM agent.agent_memory_entries WHERE user_id = $1 AND topic = 'allergy:retinol' LIMIT 1",
                    tenant,
                )
                assert vec_row is not None and vec_row["emb"]
                plan_rows = await conn.fetch(
                    """
                    EXPLAIN (FORMAT TEXT)
                    SELECT topic
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = 'main'
                      AND deleted = false
                      AND state = 'active'
                      AND memory_type <> 'record'
                      AND embedding IS NOT NULL
                    ORDER BY embedding <=> $2::vector ASC
                    LIMIT 40
                    """,
                    tenant,
                    vec_row["emb"],
                )
                plan_text = "\n".join(r["QUERY PLAN"] for r in plan_rows)
                self.assertTrue(plan_text)
        finally:
            async with db.acquire() as conn:
                await conn.execute("DELETE FROM agent.agent_memory_entries WHERE user_id = $1", tenant)
            await db.close()


    def test_skin_diary_completion_attention_skips_yesterday_pending_event(self) -> None:
        import asyncio
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo
        from Mojing.context.providers import SkinDiaryCompletionAttentionProvider
        from Mojing.context.types import ContextBuildContext

        sh_now = datetime.now(ZoneInfo("Asia/Shanghai"))
        yesterday_utc = (sh_now - timedelta(days=1)).astimezone(timezone.utc)
        today_utc = sh_now.astimezone(timezone.utc)

        class _CompletionRepo:
            def __init__(self, event: dict[str, Any] | None) -> None:
                self._event = event

            async def find_oldest_pending(self, **_kwargs: Any) -> dict[str, Any] | None:
                return self._event

        class _TaskRepo:
            def __init__(self, completed_at: datetime) -> None:
                self._completed_at = completed_at

            async def get(self, task_id: str) -> dict[str, Any] | None:
                return {
                    "task_id": task_id,
                    "status": "succeeded",
                    "completed_at": self._completed_at,
                }

        ctx = ContextBuildContext(tenant_key="u-1", metadata={"session_key": "s-1"})

        # Yesterday's stale pending event must be ignored (and must not raise NameError for ZoneInfo)
        yest_provider = SkinDiaryCompletionAttentionProvider(
            runtime_task_repo=_TaskRepo(yesterday_utc),  # type: ignore[arg-type]
            emission_state={},
            completion_event_repo=_CompletionRepo({"event_id": "e-yest", "task_id": "t-yest", "created_at": yesterday_utc}),  # type: ignore[arg-type]
        )
        yest_packets = asyncio.run(yest_provider.collect_attention(ctx))
        self.assertEqual(yest_packets, [])

        # Today's pending event should be emitted
        today_provider = SkinDiaryCompletionAttentionProvider(
            runtime_task_repo=_TaskRepo(today_utc),  # type: ignore[arg-type]
            emission_state={},
            completion_event_repo=_CompletionRepo({"event_id": "e-today", "task_id": "t-today", "created_at": today_utc}),  # type: ignore[arg-type]
        )
        today_packets = asyncio.run(today_provider.collect_attention(ctx))
        self.assertEqual(len(today_packets), 1)
        self.assertEqual(today_packets[0].metadata.get("event_id"), "e-today")

    def test_attention_hook_observes_packets_and_retires_head_of_line_stale_event(self) -> None:
        import asyncio
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from Mojing.api.turn_runner import _maybe_wrap_attention_debug
        from Mojing.context.assembler import ContextBuilder
        from Mojing.context.providers import SkinDiaryCompletionAttentionProvider
        from Mojing.context.types import ContextBuildContext

        now_utc = datetime.now(timezone.utc)
        yesterday_utc = (now_utc - timedelta(days=1)).isoformat()
        today_utc = now_utc.isoformat()

        queue = [
            {"event_id": "e-stale-1", "task_id": "t-stale-1", "created_at": yesterday_utc},
            {"event_id": "e-fresh-2", "task_id": "t-fresh-2", "created_at": today_utc},
        ]
        consumed: list[str] = []

        class _QueueCompletionRepo:
            async def find_oldest_pending(self, **_kw):
                return queue[0] if queue else None

            async def mark_consumed_by_provider(self, *, event_id: str) -> bool:
                consumed.append(event_id)
                queue[:] = [e for e in queue if e["event_id"] != event_id]
                return True

        class _TaskMapRepo:
            async def get(self, task_id: str):
                return {
                    "task_id": task_id,
                    "status": "succeeded",
                    "completed_at": yesterday_utc if "stale" in task_id else today_utc,
                }

        provider = SkinDiaryCompletionAttentionProvider(
            runtime_task_repo=_TaskMapRepo(),  # type: ignore[arg-type]
            emission_state={},
            completion_event_repo=_QueueCompletionRepo(),  # type: ignore[arg-type]
        )
        builder = ContextBuilder(
            stable_sections=["系统稳定前缀"],
            attention_providers=[provider],
        )
        loop_stub = SimpleNamespace(context_builder=builder)
        observed_event_ids: list[str] = []

        def _observer(packets):
            for p in packets:
                eid = str((p.metadata or {}).get("event_id") or "")
                if eid:
                    observed_event_ids.append(eid)

        restore = _maybe_wrap_attention_debug(loop_stub, _observer)
        try:
            asyncio.run(
                builder.build_runtime_items(
                    tenant_key="u-hol",
                    history=[],
                    current_query="你好",
                    metadata={"session_key": "s-hol"},
                )
            )
        finally:
            restore()

        self.assertEqual(consumed, ["e-stale-1"])
        self.assertEqual(observed_event_ids, ["e-fresh-2"])

    def test_warm_render_order_pins_volatile_tail_while_preserving_canary_survival_and_2200_default(self) -> None:
        from Mojing.context.assembler import ContextBuilder

        default_assembler = ContextAssembler()
        default_builder = ContextBuilder()
        self.assertEqual(default_assembler.budget_policy.max_history_tokens, 2200)
        self.assertEqual(default_assembler.max_history_tokens, 2200)
        self.assertEqual(default_builder._assembler.budget_policy.max_history_tokens, 2200)
        self.assertLessEqual(default_assembler.budget_policy.warm_sub_bucket_caps["main_agent"], 500)

        # Even if volatile sections are passed BEFORE quasi-static sections in dynamic_sections,
        # warm_render_order MUST render quasi-static first and pin current_time + leak_canary at the tail.
        sections = [
            ContextSection(content="CANARY_TOKEN_XYZ", source="leak_canary"),
            ContextSection(content="TIME_2026_12_01_21_20", source="current_time"),
            ContextSection(content="LOC_SHANGHAI", source="authorized_user_location"),
            ContextSection(content="MEM_SENSITIVE_SKIN", source="personal_memory"),
            ContextSection(content="COMP_SUMMARY", source="anchored_compression"),
            ContextSection(content="CABINET_B5", source="skincare_cabinet_warm"),
            ContextSection(content="USER_MD_PROFILE", source="main_agent"),
        ]
        assembled = default_assembler.assemble(
            [UserMessage(content="你好")],
            stable_prefix="STABLE_SYSTEM",
            dynamic_sections=sections,
        )
        warm_msg = [
            m for m in assembled
            if isinstance(m, SystemMessage) and (m.additional_kwargs or {}).get("cache_scope") == "dynamic_tail"
        ][0]
        warm_body = str(warm_msg.content)
        expected_order = [
            "USER_MD_PROFILE",
            "CABINET_B5",
            "COMP_SUMMARY",
            "MEM_SENSITIVE_SKIN",
            "LOC_SHANGHAI",
            "TIME_2026_12_01_21_20",
            "CANARY_TOKEN_XYZ",
        ]
        positions = [warm_body.index(tok) for tok in expected_order]
        self.assertEqual(positions, sorted(positions), f"Unexpected WARM render order: {warm_body}")

        # Under extreme WARM budget pressure, leak_canary still survives via warm_priority_order!
        tight_policy = ContextBudgetPolicy(max_warm_total_tokens=90)
        tight_assembler = ContextAssembler(budget_policy=tight_policy)
        tight_msgs = tight_assembler.assemble(
            [UserMessage(content="你好")],
            stable_prefix="STABLE",
            dynamic_sections=[
                ContextSection(content="USER_MD " * 80, source="main_agent"),
                ContextSection(content="CANARY_MUST_SURVIVE", source="leak_canary"),
            ],
        )
        tight_warm = str(tight_msgs[1].content)
        self.assertIn("CANARY_MUST_SURVIVE", tight_warm)


if __name__ == "__main__":
    unittest.main()
