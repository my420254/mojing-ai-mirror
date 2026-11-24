from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

from rank_bm25 import BM25Plus

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.main.main_agent import MainAgent  # noqa: E402
from Mojing.context import (  # noqa: E402
    LONG_TEXT_UPLOAD_HINT_CHARS,
    LONG_TEXT_UPLOAD_HINT_TOKENS,
    LongTextUploadAttentionProvider,
)
from Mojing.context.assembler import estimate_message_tokens  # noqa: E402
from Mojing.context.types import ContextBuildContext  # noqa: E402
from Mojing.llm.messages import UserMessage  # noqa: E402
from Mojing.product_resolver.bm25 import BM25  # noqa: E402
from Mojing.rag.zh_tokenizer import SegmentedBM25  # noqa: E402


class TestStandardRankBm25AndLongTextHint(unittest.IsolatedAsyncioTestCase):
    def test_bm25_and_segmented_bm25_delegate_to_rank_bm25_plus(self) -> None:
        docs = ["对酒精和香精轻微敏感", "油痘肌夏季适用控油水杨酸", "敏感肌屏障修护霜"]
        bm = BM25(docs)
        sbm = SegmentedBM25(docs)
        self.assertIsInstance(bm._engine, BM25Plus)
        self.assertIsInstance(sbm._engine, BM25Plus)

        bm_scores = bm.scores("酒精过敏不能用")
        sbm_scores = sbm.scores("酒精敏感")
        self.assertIsInstance(bm_scores, list)
        self.assertTrue(all(isinstance(x, float) for x in bm_scores))
        self.assertGreater(bm_scores[0], bm_scores[1])
        self.assertGreater(sbm_scores[0], sbm_scores[1])

    def test_bm25_and_segmented_bm25_edge_cases(self) -> None:
        # 1. Empty corpus must return [] without ZeroDivisionError
        self.assertEqual(BM25([]).scores("防晒"), [])
        self.assertEqual(SegmentedBM25([]).scores("谷丙转氨酶"), [])

        # 2. All-empty / punctuation-only docs must return 0.0 list of matching length
        self.assertEqual(BM25(["", "   ", "，。！"]).scores("敏感肌"), [0.0, 0.0, 0.0])
        self.assertEqual(SegmentedBM25(["", "   "]).scores("ALT"), [0.0, 0.0])

        # 3. Single-document corpus: matching query must stay strictly > 0, miss == 0.0
        single = BM25(["对酒精过敏"], ns=(2, 3))
        hit_scores = single.scores("酒精过敏")
        miss_scores = single.scores("防晒霜")
        self.assertEqual(len(hit_scores), 1)
        self.assertGreater(hit_scores[0], 0.0)
        self.assertEqual(miss_scores, [0.0])

        single_seg = SegmentedBM25(["谷丙转氨酶 ALT 68 U/L"])
        self.assertGreater(single_seg.scores("谷丙转氨酶")[0], 0.0)
        self.assertEqual(single_seg.scores("骨密度")[0], 0.0)

        # 4. Empty query returns all 0.0
        self.assertEqual(BM25(["酒精", "水杨酸"]).scores(""), [0.0, 0.0])
        self.assertEqual(SegmentedBM25(["酒精", "水杨酸"]).scores("  "), [0.0, 0.0])

    async def test_long_text_upload_attention_provider_boundaries(self) -> None:
        provider = LongTextUploadAttentionProvider()
        self.assertEqual(provider.char_threshold, LONG_TEXT_UPLOAD_HINT_CHARS)
        self.assertEqual(provider.token_threshold, LONG_TEXT_UPLOAD_HINT_TOKENS)

        # Empty / whitespace
        self.assertEqual(
            await provider.collect_attention(ContextBuildContext(session_key="s", tenant_key="u", query="   ")),
            [],
        )

        # Find exact token threshold boundary under estimate_message_tokens:
        # 953 chars -> int(953 / 1.6) + 4 = 599 < 600
        # 954 chars -> int(954 / 1.6) + 4 = 600 == 600
        below_text = "测" * 953
        at_token_text = "测" * 954
        self.assertLess(estimate_message_tokens(UserMessage(content=below_text)), LONG_TEXT_UPLOAD_HINT_TOKENS)
        self.assertGreaterEqual(
            estimate_message_tokens(UserMessage(content=at_token_text)), LONG_TEXT_UPLOAD_HINT_TOKENS
        )

        self.assertEqual(
            await provider.collect_attention(ContextBuildContext(session_key="s", tenant_key="u", query=below_text)),
            [],
        )
        packets = await provider.collect_attention(
            ContextBuildContext(session_key="s", tenant_key="u", query=at_token_text)
        )
        self.assertEqual(len(packets), 1)
        pkt = packets[0]
        self.assertEqual(pkt.source, "long_text_upload_hint")
        self.assertEqual(pkt.placement, "before_last_user")
        self.assertEqual(pkt.lifetime, "one_turn")
        self.assertIn("个人文档上传", pkt.content)
        self.assertIn("/agent/personal-docs/upload", pkt.content)

        # Independent char_threshold boundary check when token_threshold is set high
        char_only = LongTextUploadAttentionProvider(char_threshold=1200, token_threshold=10000)
        self.assertEqual(
            await char_only.collect_attention(
                ContextBuildContext(session_key="s", tenant_key="u", query="a" * 1199)
            ),
            [],
        )
        self.assertEqual(
            len(
                await char_only.collect_attention(
                    ContextBuildContext(session_key="s", tenant_key="u", query="a" * 1200)
                )
            ),
            1,
        )

        # Realistic medical checkup report paste triggers hint
        report = (
            "2026年综合体检报告\n"
            + "\n".join(
                f"项目{i}: 谷丙转氨酶 ALT {40 + i} U/L (参考 0-40), 血糖 {5.1 + i * 0.05:.2f} mmol/L, 备注复查"
                for i in range(30)
            )
        )
        report_pkts = await provider.collect_attention(
            ContextBuildContext(session_key="s", tenant_key="u", query=report)
        )
        self.assertEqual(len(report_pkts), 1)
        self.assertEqual(report_pkts[0].lifetime, "one_turn")

    def test_main_agent_registers_long_text_upload_attention_provider(self) -> None:
        src = inspect.getsource(MainAgent._attention_providers)
        self.assertIn("LongTextUploadAttentionProvider()", src)


if __name__ == "__main__":
    unittest.main()
