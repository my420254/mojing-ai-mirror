from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.memory.product_grounding import _REPLACEMENT, ProductSentenceGate, sentence_is_ungrounded  # noqa: E402
from Mojing.agent.skin.skin_guardrail import verify_skin_memory  # noqa: E402
from Mojing.agent.skin.skin_trend import ConcernTrend, SeverityPoint  # noqa: E402
from Mojing.memory.base import MemoryItem  # noqa: E402
from Mojing.rag.skinvault_retriever import SkinVaultRetriever, score_chunk, should_pre_retrieve  # noqa: E402
from Mojing.storage.memory_repo import rank_memory_items  # noqa: E402


class TestMemoryDefenseAndRagBoundaries(unittest.IsolatedAsyncioTestCase):
    @settings(max_examples=40, deadline=None)
    @given(perm=st.permutations([0, 1, 2, 3]))
    def test_property_rank_memory_items_order_invariant_by_seen_at_and_relevance(self, perm: list[int]) -> None:
        base_items = [
            MemoryItem(key="allergen:乙醇", content="用户对高浓度变性乙醇刺痛敏感", description="乙醇过敏", metadata={"seen_at": "2026-10-01T10:00:00+00:00"}),
            MemoryItem(key="chitchat:1", content="周末去公园散步看了花", description="日常闲聊", metadata={"seen_at": "2026-11-18T10:00:00+00:00"}),
            MemoryItem(key="goal:barrier", content="修护角质屏障减少乙醇刺激", description="屏障修护", metadata={"seen_at": "2026-10-15T10:00:00+00:00"}),
            MemoryItem(key="chitchat:2", content="今天中午吃了牛肉面", description="午饭", metadata={"seen_at": "2026-11-17T10:00:00+00:00"}),
        ]
        shuffled = [base_items[i] for i in perm]
        ranked = rank_memory_items("乙醇过敏修护", shuffled, top_k=4)
        top_keys = {ranked[0].key, ranked[1].key}
        self.assertEqual(top_keys, {"allergen:乙醇", "goal:barrier"})

    @settings(max_examples=40, deadline=None)
    @given(chunk_size=st.integers(min_value=1, max_value=10))
    def test_property_product_sentence_gate_catches_ungrounded_products_for_any_chunk_split(self, chunk_size: int) -> None:
        allowed = "用户护肤柜中有：珂润润浸保湿面霜、理肤泉B5修护霜。"
        text = "今晚先涂珂润面霜。明天可以试试海蓝之谜面霜！"
        gate = ProductSentenceGate(allowed)
        out_parts: list[str] = []
        for idx in range(0, len(text), chunk_size):
            out_parts.extend(gate.push(text[idx : idx + chunk_size]))
        out_parts.append(gate.finish())
        result = "".join(out_parts)

        self.assertIn("珂润面霜", result)
        self.assertNotIn("海蓝之谜面霜", result)
        self.assertIn(_REPLACEMENT, result)
        self.assertTrue(sentence_is_ungrounded("试试雅诗兰黛精华。", allowed))
        self.assertFalse(sentence_is_ungrounded("温和保湿面霜就好。", allowed))

    def test_product_sentence_gate_allows_same_record_shorthand_blocks_mashups_and_preserves_newline(self) -> None:
        allowed_json = (
            '[{"brand": "修丽可", "product_name": "植萃舒缓亮妍精华露（色修）", "category": "精华"}, '
            '{"brand": "怡丽丝尔", "product_name": "优悦活颜眼唇抚纹精华霜", "category": "眼霜"}]'
        )
        # Shorthand / omitted sub-line within the SAME product record -> allowed
        self.assertFalse(sentence_is_ungrounded("- 修丽可色修精华\n", allowed_json))
        self.assertFalse(sentence_is_ungrounded("- 怡丽丝尔眼唇抚纹精华霜\n", allowed_json))

        # Fabricated series under real brand, fabricated brand, or cross-product mashup -> still blocked
        self.assertTrue(sentence_is_ungrounded("试试修丽可紫米精华。", allowed_json))
        self.assertTrue(sentence_is_ungrounded("试试修丽可眼唇抚纹精华。", allowed_json))
        self.assertTrue(sentence_is_ungrounded("试试雅诗兰黛精华。", allowed_json))

        # Blocked bullet line must keep its trailing newline so the next bullet doesn't glue onto it
        gate = ProductSentenceGate(allowed_json)
        out = "".join(
            [
                *gate.push("- 雅诗兰黛精华\n- 修丽可色修精华\n"),
                gate.finish(),
            ]
        )
        self.assertEqual(out, f"{_REPLACEMENT}\n- 修丽可色修精华\n")

    def test_skin_memory_guardrail_rejects_directional_contradiction_and_allows_conservative_mix(self) -> None:
        t_improved = ConcernTrend(
            concern="acne",
            region="forehead",
            theme="痘痘",
            points=(SeverityPoint(date(2026, 11, 1), 2), SeverityPoint(date(2026, 11, 15), 1)),
            direction="改善",
            window_start=date(2026, 11, 1),
            window_end=date(2026, 11, 15),
            coverage=1.0,
        )
        t_worse = ConcernTrend(
            concern="redness",
            region="cheek",
            theme="泛红",
            points=(SeverityPoint(date(2026, 11, 1), 1), SeverityPoint(date(2026, 11, 15), 2)),
            direction="加重",
            window_start=date(2026, 11, 1),
            window_end=date(2026, 11, 15),
            coverage=1.0,
        )
        # Claiming 加重 when ONLY actual trend is 改善 -> rejected with factual skeleton
        res_bad = verify_skin_memory(description="额头痘痘一直加重", content="最近恶化严重", trends=[t_improved])
        self.assertFalse(res_bad.ok)
        self.assertTrue(res_bad.violations)
        self.assertTrue(res_bad.skeleton_description)

        # Mixed trends: claiming 改善 when at least one concern improved -> conservatively allowed
        res_mix = verify_skin_memory(description="额头痘痘有所改善", content="整体观察中", trends=[t_improved, t_worse])
        self.assertTrue(res_mix.ok)

    async def test_skinvault_retriever_pregnancy_boost_cutoffs_and_sql_error_propagation(self) -> None:
        self.assertTrue(should_pre_retrieve("备孕能用高浓度视黄醇吗？"))
        self.assertFalse(should_pre_retrieve("今天晚上吃什么饭？"))

        preg_score = score_chunk(
            query="怀孕可以用视黄醇吗",
            title="视黄醇妊娠禁忌",
            content="孕期严禁使用视黄醇/维A酸类衍生物。",
            metadata={"ingredients": ["视黄醇"], "risk": "high"},
            pregnancy_risk=True,
            vector_score=0.8,
        )
        plain_score = score_chunk(
            query="怀孕可以用视黄醇吗",
            title="普通保湿介绍",
            content="甘油和角鲨烷提供基础保湿。",
            metadata={"ingredients": ["甘油"]},
            pregnancy_risk=False,
            vector_score=0.2,
        )
        self.assertGreater(preg_score, plain_score)

        class _FailingDB:
            async def fetch(self, sql: str, *args):
                del sql, args
                raise RuntimeError("pg connection dropped")

        retriever = SkinVaultRetriever(_FailingDB())
        with patch("Mojing.rag.embedder.aembed_query", return_value=[0.1, 0.2]):
            with self.assertRaises(RuntimeError):
                await retriever.search("视黄醇")


if __name__ == "__main__":
    unittest.main()
