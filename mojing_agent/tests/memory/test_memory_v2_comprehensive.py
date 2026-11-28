"""Memory v2 综合测试：Hybrid MiniLM+BM25、双时态冲突状态机、Ebbinghaus 衰减与异步热度计数。"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.router import classify_turn_intent_detailed  # noqa: E402
from Mojing.agent.semantic_router import (  # noqa: E402
    encode_semantic_text,
    get_semantic_router,
    reset_semantic_router_for_tests,
)
from Mojing.memory.base import MemoryItem  # noqa: E402
from Mojing.storage.memory_repo import (  # noqa: E402
    MEMORY_STATE_ACTIVE,
    MEMORY_STATE_ARCHIVED,
    MEMORY_STATE_CONFLICTED,
    MEMORY_STATE_OUTDATED,
    AgentMemory,
    compute_ebbinghaus_retention,
    rank_memory_items,
)


class _StatefulMemoryTableConn:
    """有状态内存 PG 仿真连接，忠实执行 AgentMemory 的双时态 SQL、过滤、归档与并发计数更新。"""

    def __init__(self, rows: dict[str, dict], *, touch_delay_s: float = 0.0) -> None:
        self.rows = rows
        self.touch_delay_s = touch_delay_s
        self.executed_sqls: list[str] = []

    async def execute(self, sql: str, *params):
        self.executed_sqls.append(sql)
        normalized = " ".join(sql.split())
        now = datetime.now(UTC)
        if "INSERT INTO agent.agent_memory_entries" in normalized:
            if ":hist:" in str(params[0]) or len(params) == 14:
                (
                    mid,
                    uid,
                    source,
                    mtype,
                    topic,
                    desc,
                    content,
                    tok,
                    meta_json,
                    state,
                    valid_from,
                    superseded_by,
                    imp,
                    emb_json,
                ) = params
                self.rows[mid] = {
                    "memory_id": mid,
                    "user_id": uid,
                    "tenant_key": uid,
                    "source": source,
                    "memory_type": mtype,
                    "topic": topic,
                    "description": desc,
                    "content": content,
                    "token_count": tok,
                    "metadata_json": meta_json,
                    "state": state,
                    "valid_from": valid_from or now,
                    "valid_to": now,
                    "superseded_by": superseded_by,
                    "access_count": 0,
                    "last_accessed_at": None,
                    "last_referenced_at": None,
                    "importance": imp,
                    "embedding": emb_json,
                    "created_at": valid_from or now,
                    "updated_at": now,
                    "deleted": False,
                }
            else:
                (
                    mid,
                    uid,
                    source,
                    mtype,
                    topic,
                    desc,
                    content,
                    tok,
                    meta_json,
                    imp,
                    emb_json,
                    keep_vf,
                ) = params
                old = self.rows.get(mid)
                vf = keep_vf if (old and keep_vf is not None) else now
                self.rows[mid] = {
                    "memory_id": mid,
                    "user_id": uid,
                    "tenant_key": uid,
                    "source": source,
                    "memory_type": mtype,
                    "topic": topic,
                    "description": desc,
                    "content": content,
                    "token_count": tok,
                    "metadata_json": meta_json,
                    "state": MEMORY_STATE_ACTIVE,
                    "valid_from": vf,
                    "valid_to": None,
                    "superseded_by": None,
                    "access_count": (old.get("access_count", 0) if old else 0),
                    "last_accessed_at": (old.get("last_accessed_at") if old else None),
                    "last_referenced_at": (old.get("last_referenced_at") if old else None),
                    "importance": imp,
                    "embedding": emb_json if emb_json is not None else (old.get("embedding") if old else None),
                    "created_at": (old.get("created_at") if old else now),
                    "updated_at": now,
                    "deleted": False,
                }
        elif "SET state = 'conflicted'" in normalized:
            mid, meta_json = params
            if mid in self.rows and not self.rows[mid]["deleted"]:
                self.rows[mid]["state"] = MEMORY_STATE_CONFLICTED
                self.rows[mid]["metadata_json"] = meta_json
                self.rows[mid]["updated_at"] = now
        elif "SET state = 'outdated'" in normalized:
            old_id, new_id = params
            if old_id in self.rows and not self.rows[old_id]["deleted"]:
                self.rows[old_id]["state"] = MEMORY_STATE_OUTDATED
                self.rows[old_id]["valid_to"] = now
                self.rows[old_id]["superseded_by"] = new_id
                self.rows[old_id]["updated_at"] = now
        elif "SET content = $2" in normalized and "state = 'active'" in normalized:
            mid, content, desc, tok, meta_json, imp, emb_json = params
            if mid in self.rows and not self.rows[mid]["deleted"]:
                row = self.rows[mid]
                row["content"] = content
                row["description"] = desc
                row["token_count"] = tok
                row["metadata_json"] = meta_json
                row["state"] = MEMORY_STATE_ACTIVE
                row["valid_from"] = now
                row["valid_to"] = None
                row["superseded_by"] = None
                row["importance"] = imp
                if emb_json is not None:
                    row["embedding"] = emb_json
                row["updated_at"] = now
        elif "SET state = 'archived'" in normalized:
            victim_ids = set(params[0])
            for mid, row in self.rows.items():
                if mid in victim_ids and not row["deleted"]:
                    row["state"] = MEMORY_STATE_ARCHIVED
                    row["updated_at"] = now
        elif "SET deleted = true" in normalized:
            uid, source, topic = params
            for row in self.rows.values():
                if row["user_id"] == uid and row["source"] == source and row["topic"] == topic and not row["deleted"]:
                    row["deleted"] = True
                    row["updated_at"] = now
        elif "SET access_count = COALESCE(access_count, 0) + 1" in normalized:
            if self.touch_delay_s > 0:
                await asyncio.sleep(self.touch_delay_s)
            uid, source, keys = params
            key_set = set(keys)
            for row in self.rows.values():
                if row["user_id"] == uid and row["source"] == source and row["topic"] in key_set and not row["deleted"]:
                    row["access_count"] = int(row.get("access_count", 0)) + 1
                    row["last_accessed_at"] = now
                    row["last_referenced_at"] = now
                    row["updated_at"] = now

    async def fetch(self, sql: str, *params):
        self.executed_sqls.append(sql)
        normalized = " ".join(sql.split())
        if "WHERE memory_id = $1" in normalized:
            mid = params[0]
            row = self.rows.get(mid)
            if not row or row["deleted"]:
                return []
            if "AND state = 'active'" in normalized and row.get("state") != MEMORY_STATE_ACTIVE:
                return []
            copy_r = dict(row)
            copy_r["embedding_text"] = row.get("embedding")
            return [copy_r]
        if "WHERE user_id = $1 AND source = $2 AND memory_type = 'record' AND deleted = false" in normalized:
            uid, source = params
            out = [dict(r) for r in self.rows.values() if r["user_id"] == uid and r["source"] == source and r["memory_type"] == "record" and not r["deleted"]]
            out.sort(key=lambda r: r["updated_at"], reverse=True)
            return out
        if "WHERE user_id = $1 AND source = $2 AND topic = $3 AND deleted = false" in normalized:
            uid, source, topic = params
            out = [dict(r) for r in self.rows.values() if r["user_id"] == uid and r["source"] == source and r["topic"] == topic and not r["deleted"]]
            out.sort(key=lambda r: (r.get("valid_from") or r["created_at"], r["created_at"]), reverse=True)
            return out
        if "WHERE user_id = $1 AND source = $2 AND deleted = false AND state = 'active' AND memory_type <> 'record'" in normalized:
            uid, source = params[0], params[1]
            q_vec = None
            if len(params) >= 4 and isinstance(params[2], str) and params[2].startswith("["):
                q_vec = [float(x) for x in json.loads(params[2])]
                limit: int | None = int(params[3])
            elif "LIMIT " in normalized and len(params) >= 3:
                limit = int(params[2])
            else:
                limit = None
            out = []
            for r in self.rows.values():
                if r["user_id"] == uid and r["source"] == source and not r["deleted"] and r["state"] == MEMORY_STATE_ACTIVE and r["memory_type"] != "record":
                    if "AND embedding IS NOT NULL" in normalized and not r.get("embedding"):
                        continue
                    copy_r = dict(r)
                    copy_r["seen_at"] = r["last_accessed_at"] or r["last_referenced_at"] or r["updated_at"] or r["created_at"]
                    if q_vec is not None and r.get("embedding"):
                        d_vec = [float(x) for x in json.loads(r["embedding"])]
                        denom = float(np.linalg.norm(q_vec) * np.linalg.norm(d_vec))
                        copy_r["vec_score"] = max(0.0, min(1.0, float(np.dot(q_vec, d_vec) / denom))) if denom > 1e-12 else 0.0
                    else:
                        copy_r["vec_score"] = None
                    out.append(copy_r)
            if "ORDER BY importance DESC" in normalized:
                out.sort(
                    key=lambda r: (int(r.get("importance", 3) or 3), int(r.get("access_count", 0) or 0), r["updated_at"]),
                    reverse=True,
                )
            elif q_vec is not None:
                out.sort(key=lambda r: float(r.get("vec_score") or 0.0), reverse=True)
            else:
                out.sort(key=lambda r: (r["memory_type"] == "skin", r["seen_at"], r["created_at"]), reverse=True)
            return out[:limit]
        return []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _StatefulMemoryDB:
    def __init__(self, *, touch_delay_s: float = 0.0) -> None:
        self.rows: dict[str, dict] = {}
        self.touch_delay_s = touch_delay_s

    def acquire(self):
        return _StatefulMemoryTableConn(self.rows, touch_delay_s=self.touch_delay_s)


class TestMemoryV2Comprehensive(unittest.IsolatedAsyncioTestCase):
    @settings(max_examples=40, deadline=None)
    @given(
        age1=st.floats(min_value=0.1, max_value=180.0, allow_nan=False, allow_infinity=False),
        age2=st.floats(min_value=0.1, max_value=180.0, allow_nan=False, allow_infinity=False),
        acc1=st.integers(min_value=0, max_value=50),
        acc2=st.integers(min_value=0, max_value=50),
        imp1=st.integers(min_value=1, max_value=5),
        imp2=st.integers(min_value=1, max_value=5),
    )
    def test_property_ebbinghaus_retention_monotonicity_and_bounds(
        self, age1: float, age2: float, acc1: int, acc2: int, imp1: int, imp2: int
    ) -> None:
        """性质测试：Ebbinghaus 保持率恒在 [0,1]，随天数衰减，随访问次数与重要度单调上升。"""
        r = compute_ebbinghaus_retention(age1, acc1, imp1)
        self.assertGreaterEqual(r, 0.0)
        self.assertLessEqual(r, 1.0)

        older, newer = max(age1, age2), min(age1, age2)
        if older > newer:
            self.assertLessEqual(
                compute_ebbinghaus_retention(older, acc1, imp1),
                compute_ebbinghaus_retention(newer, acc1, imp1),
            )

        hi_acc, lo_acc = max(acc1, acc2), min(acc1, acc2)
        if hi_acc > lo_acc:
            self.assertGreater(
                compute_ebbinghaus_retention(age1, hi_acc, imp1),
                compute_ebbinghaus_retention(age1, lo_acc, imp1),
            )

        hi_imp, lo_imp = max(imp1, imp2), min(imp1, imp2)
        if hi_imp > lo_imp:
            self.assertGreater(
                compute_ebbinghaus_retention(age1, acc1, hi_imp),
                compute_ebbinghaus_retention(age1, acc1, lo_imp),
            )

    @settings(max_examples=40, deadline=None)
    @given(perm=st.permutations([0, 1, 2, 3, 4]))
    def test_property_hybrid_ranking_permutation_invariant_and_state_filtered(self, perm: list[int]) -> None:
        """性质测试：Hybrid 排序对输入排列严格不变，且非 active 状态绝不出现在输出中。"""
        now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
        pool = [
            MemoryItem(
                key="ingredient:niacinamide",
                content="涂烟酰胺精华两颊泛红刺痛不耐受",
                description="烟酰胺刺激泛红",
                metadata={"state": "active", "seen_at": now - timedelta(days=5), "importance": 5, "access_count": 3, "vec_score": 0.95},
            ),
            MemoryItem(
                key="lifestyle:travel",
                content="明天准备去三亚旅行防晒",
                description="出差防晒",
                metadata={"state": "active", "seen_at": now - timedelta(days=1), "importance": 2, "access_count": 0, "vec_score": 0.25},
            ),
            MemoryItem(
                key="old:outdated",
                content="美白精华烟酰胺效果很好",
                description="已过期旧记忆",
                metadata={"state": "outdated", "seen_at": now, "importance": 5, "access_count": 10, "vec_score": 1.0},
            ),
            MemoryItem(
                key="old:conflicted",
                content="高浓度烟酰胺可以每日叠加",
                description="待核实冲突",
                metadata={"state": "conflicted", "seen_at": now, "importance": 5, "access_count": 10, "vec_score": 1.0},
            ),
            MemoryItem(
                key="noise:lunch",
                content="今天中午吃了牛肉面",
                description="午饭",
                metadata={"state": "active", "seen_at": now, "importance": 1, "access_count": 0, "vec_score": 0.0},
            ),
        ]
        shuffled = [pool[i] for i in perm]
        ranked = rank_memory_items(
            "美白精华推荐",
            shuffled,
            top_k=5,
            min_relevance=0.22,
            now=now,
        )
        keys = [it.key for it in ranked]
        self.assertEqual(keys[0], "ingredient:niacinamide")
        self.assertNotIn("old:outdated", keys)
        self.assertNotIn("old:conflicted", keys)
        self.assertNotIn("noise:lunch", keys)

    def test_semantic_router_cache_hit_zero_recompute(self) -> None:
        """验证同一轮用户消息经 L1 路由后，紧接着 Memory 编码直接命中 LRU 缓存，0 次额外 ONNX 调用。"""
        reset_semantic_router_for_tests()
        router = get_semantic_router()
        router.ensure_initialized()
        query = "冬天换季两颊紧绷泛红用什么修护"
        classify_turn_intent_detailed(query)

        orig_embed = router._embedder.embed
        call_count = 0

        def counting_embed(texts):
            nonlocal call_count
            call_count += 1
            return orig_embed(texts)

        # 直接挂到普通函数 wrapper 测真实缓存（非 unittest.mock 类型触发 bypass）
        router._embedder.embed = counting_embed
        try:
            vec = encode_semantic_text(query)
            self.assertIsNotNone(vec)
            self.assertEqual(call_count, 0)
            self.assertAlmostEqual(float(np.linalg.norm(vec)), 1.0, places=4)
        finally:
            router._embedder.embed = orig_embed

    async def test_bitemporal_state_machine_conflict_and_history_lifecycle(self) -> None:
        """验证双时态演化链：active -> outdated 快照留存，conflicted 隔离，resolve_conflict 重激活。"""
        db = _StatefulMemoryDB()
        mem = AgentMemory(db, tenant_key="u_test", source="main")

        await mem.store("user.city", "用户现居沈阳，冬季室内暖气干燥", description="常住沈阳", importance=4)
        await mem.store("user.city", "用户近期已搬到广州，气候潮湿偏热", description="现居广州", importance=4)

        hist = await mem.get_history("user.city")
        states = [h["state"] for h in hist]
        self.assertEqual(len(hist), 2)
        self.assertIn(MEMORY_STATE_ACTIVE, states)
        self.assertIn(MEMORY_STATE_OUTDATED, states)
        outdated_row = next(h for h in hist if h["state"] == MEMORY_STATE_OUTDATED)
        self.assertIsNotNone(outdated_row["valid_to"])
        self.assertTrue(outdated_row["superseded_by"])
        self.assertIn("沈阳", outdated_row["content"])

        # 活跃检索只能捞出最新广州，绝不能泄露旧沈阳
        active = await mem.retrieve(query="护肤气候城市", top_k=5, include_records=False)
        self.assertEqual(len(active), 1)
        self.assertIn("广州", active[0].content)

        # 冲突挂起后完全退出活跃检索，直至 resolve_conflict
        marked = await mem.mark_conflicted("user.city", "用户说下个月又回沈阳出差", reason="暂不明确常驻")
        self.assertTrue(marked)
        blocked = await mem.retrieve(query="护肤气候城市", top_k=5, include_records=False)
        self.assertEqual(blocked, [])

        await mem.resolve_conflict("user.city", "用户仍常驻广州，只是下周去沈阳出差3天", description="常住广州+短期出差")
        restored = await mem.retrieve(query="护肤气候城市", top_k=5, include_records=False)
        self.assertEqual(len(restored), 1)
        self.assertIn("常驻广州", restored[0].content)
        self.assertEqual(len(await mem.get_history("user.city")), 3)

    async def test_ebbinghaus_archive_bounds_and_nonblocking_async_touch(self) -> None:
        """N-1 / N / N+1 归档边界压测 + 慢 DB 注入验证前台检索不被 _touch 阻塞 + 租户隔离。"""
        slow_db = _StatefulMemoryDB(touch_delay_s=0.35)
        mem_a = AgentMemory(slow_db, tenant_key="tenant_A", source="main")
        mem_b = AgentMemory(slow_db, tenant_key="tenant_B", source="main")

        now = datetime.now(UTC)
        # 为 tenant_A 写入 120 条记忆（故意制造陈年低优 vs 高重要高访问差异）
        for i in range(120):
            await mem_a.store(
                f"topic:{i:03d}",
                f"第{i}条护肤讨论记录，涉及角质修护与保湿精华使用习惯",
                description=f"话题{i}",
                importance=5 if i == 0 else 1,
            )
            mid = next(
                k for k, v in slow_db.rows.items() if v["user_id"] == "tenant_A" and v["topic"] == f"topic:{i:03d}" and v["state"] == "active"
            )
            if i == 0:
                slow_db.rows[mid]["access_count"] = 25
                slow_db.rows[mid]["last_accessed_at"] = now - timedelta(days=2)
            else:
                slow_db.rows[mid]["last_accessed_at"] = now - timedelta(days=90 + i)

        await mem_b.store("secret:B", "tenant_B 私有敏感成分配方", description="租户B私密", importance=5)

        archived_count = await mem_a.archive_cold_memories(max_active=100)
        self.assertEqual(archived_count, 20)
        # 恰好保留 100 条活跃；再调用一次应返回 0（幂等 N 边界）
        self.assertEqual(await mem_a.archive_cold_memories(max_active=100), 0)

        active_a_topics = {
            v["topic"]
            for v in slow_db.rows.values()
            if v["user_id"] == "tenant_A" and v["state"] == MEMORY_STATE_ACTIVE
        }
        self.assertEqual(len(active_a_topics), 100)
        self.assertIn("topic:000", active_a_topics)  # 高重要度 + 高访问频次必定存活

        # 验证前台检索不被 350ms 的 _touch 写延迟卡住（异步 fire-and-forget）
        t0 = time.perf_counter()
        results_a = await mem_a.retrieve("保湿修护精华", top_k=5, include_records=False)
        fg_elapsed_s = time.perf_counter() - t0
        self.assertTrue(results_a)
        self.assertLess(fg_elapsed_s, 0.20, f"Foreground retrieve blocked on touch write: {fg_elapsed_s:.3f}s")
        self.assertTrue(all(it.key != "secret:B" for it in results_a))  # 跨租户零泄露

        await mem_a.flush_pending_touches()
        # 确认后台 touch 任务确实已将 topic:000 的 access_count 加 1
        row_0 = next(v for v in slow_db.rows.values() if v["user_id"] == "tenant_A" and v["topic"] == "topic:000")
        self.assertGreaterEqual(row_0["access_count"], 26)


if __name__ == "__main__":
    unittest.main()
