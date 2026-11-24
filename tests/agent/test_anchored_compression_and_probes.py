from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from Mojing.llm.messages import AssistantMessage, UserMessage, SystemMessage, ToolResultMessage

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _FailingLLM:
    async def ainvoke(self, messages: Any, **kwargs: Any) -> Any:
        del messages, kwargs
        raise TimeoutError("simulated Ark timeout")


class _ForgetfulLLM:
    """Simulates an LLM summarizer that forgets artifact IDs across cycles."""

    def __init__(self) -> None:
        self.calls: int = 0
        self.prompts: list[str] = []

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AssistantMessage:
        del kwargs
        self.calls += 1
        text = "\n".join(str(getattr(m, "content", "")) for m in messages)
        self.prompts.append(text)
        # Intentionally omits earlier cabinet ID / allergen to verify deterministic anchor merge guard!
        return AssistantMessage(
            content=(
                "## 用户约束与红线\n- 用户偏干敏\n"
                "## 关键事实与档案凭证\n- 无新增\n"
                "## 已确认结论与分歧\n- 建议温和保湿\n"
                "## 当前状态与下一步\n- 观察三天\n"
            )
        )


def _filler_turn(idx: int) -> list[Any]:
    return [
        UserMessage(content=f"今天第{idx}轮闲聊：天气还不错，我在家里休息看书。"),
        AssistantMessage(content=f"收到第{idx}轮闲聊：好好休息也很放松呢，多喝温水哦。"),
    ]


class TestAnchoredCompressionAndProbes(unittest.IsolatedAsyncioTestCase):
    async def test_anchored_iterative_merge_preserves_early_constraints_across_cycles(self) -> None:
        from Mojing.context.compressor import ContextCompressor

        comp = ContextCompressor(max_tokens=220, target_tokens=140, min_keep_tokens=60)
        history: list[Any] = [
            UserMessage(content="我对高浓度变性乙醇和水杨酸过敏，最近正在备孕不能用A醇，护肤柜条目 cabinet_id=cab-889 需要停用。"),
            AssistantMessage(content="记下了：严格避开变性乙醇、水杨酸和A醇，先用神经酰胺修护霜稳定屏障。"),
        ]
        for i in range(6):
            history.extend(_filler_turn(i))

        r1 = await comp.compress_window(history, tenant_key="t1", session_key="s1")
        self.assertTrue(r1.changed)
        self.assertEqual(r1.compression_cycle, 1)
        self.assertIn("过敏", r1.summary_text)
        self.assertIn("cab-889", r1.summary_text)
        self.assertIn("神经酰胺", r1.summary_text)

        # Cycle 2: continue from r1.current and append new turns referencing a report & followup
        history2 = list(r1.current) + [
            UserMessage(content="刚出了一份测肤报告 report_id=rep-992，下周记得提醒我复查皮肤含水量。"),
            AssistantMessage(content="好的，已经记录报告 rep-992，并决定下周复查皮肤含水量。"),
        ]
        for i in range(6, 12):
            history2.extend(_filler_turn(i))

        r2 = await comp.compress_window(history2, tenant_key="t1", session_key="s1")
        self.assertTrue(r2.changed)
        self.assertEqual(r2.compression_cycle, 2)
        # Early cycle 1 facts + cycle 2 facts MUST coexist!
        self.assertIn("变性乙醇", r2.summary_text)
        self.assertIn("cab-889", r2.summary_text)
        self.assertIn("rep-992", r2.summary_text)
        self.assertIn("含水量", r2.summary_text)

    async def test_anchored_summary_tenant_isolation_under_concurrency(self) -> None:
        from Mojing.context.compressor import ContextCompressor

        comp = ContextCompressor(max_tokens=240, target_tokens=150, min_keep_tokens=60)

        async def _run_tenant(tenant: str, allergen: str) -> str:
            msgs: list[Any] = [
                UserMessage(content=f"我对{allergen}严重过敏，请千万避开。"),
                AssistantMessage(content=f"已记录避开{allergen}。"),
            ]
            for i in range(6):
                msgs.extend(_filler_turn(i))
            res = await comp.compress_window(msgs, tenant_key=tenant, session_key=f"main:{tenant}")
            return res.summary_text

        sum_a, sum_b = await asyncio.gather(
            _run_tenant("tenant_A", "烟酰胺"),
            _run_tenant("tenant_B", "果酸"),
        )
        self.assertIn("烟酰胺", sum_a)
        self.assertNotIn("果酸", sum_a)
        self.assertIn("果酸", sum_b)
        self.assertNotIn("烟酰胺", sum_b)

    async def test_llm_failure_explicit_fallback_and_anti_forget_guard(self) -> None:
        from Mojing.context.compressor import ContextCompressor

        msgs: list[Any] = [
            UserMessage(content="我是玫瑰痤疮敏感肌，对香精过敏，昨天建档产品 cab-123。"),
            AssistantMessage(content="好的，会完全避开香精刺激，并保留产品 cab-123 的停用记录。"),
        ]
        for i in range(5):
            msgs.extend(_filler_turn(i))

        failing_comp = ContextCompressor(
            llm=_FailingLLM(),
            max_tokens=220,
            target_tokens=140,
            min_keep_tokens=60,
        )
        res_fail = await failing_comp.compress_window(msgs, tenant_key="tf", session_key="sf")
        self.assertTrue(res_fail.changed)
        self.assertEqual(res_fail.summary_mode, "extractive_fallback")
        self.assertIsNotNone(res_fail.summary_error)
        self.assertIn("TimeoutError", str(res_fail.summary_error))
        self.assertIn("香精", res_fail.summary_text)
        self.assertIn("cab-123", res_fail.summary_text)

        forgetful_llm = _ForgetfulLLM()
        guarded_comp = ContextCompressor(
            llm=forgetful_llm,
            max_tokens=220,
            target_tokens=140,
            min_keep_tokens=60,
        )
        res_guard = await guarded_comp.compress_window(msgs, tenant_key="tg", session_key="sg")
        self.assertTrue(res_guard.changed)
        self.assertEqual(res_guard.summary_mode, "llm_anchored")
        self.assertEqual(forgetful_llm.calls, 1)
        # Even though _ForgetfulLLM omitted cab-123 and 香精, anchored merge preserves them!
        self.assertIn("cab-123", res_guard.summary_text)
        self.assertIn("香精", res_guard.summary_text)

    async def test_probe_ab_eval_anchored_beats_naive_truncation(self) -> None:
        from Mojing.context.compressor import (
            CompressionProbe,
            ContextCompressor,
            compare_compression_strategies,
        )

        history: list[Any] = [
            UserMessage(content="我怀孕两个月了，对高浓度乙醇过敏，帮我把 cab-501 的A醇精华标为停用。"),
            AssistantMessage(content="收到：孕期严禁使用A醇且避开乙醇，已确认 cab-501 停用，改用温和泛醇B5修护。"),
        ]
        for i in range(8):
            history.extend(_filler_turn(i))
        history.extend([
            UserMessage(content="那今晚洗完脸先涂哪一瓶？"),
            AssistantMessage(content="今晚洁面后直接用温和泛醇B5修护精华就好。"),
        ])

        probes = [
            CompressionProbe(probe_type="recall", question="有哪些过敏或妊娠禁忌？", required_terms=("乙醇", "A醇")),
            CompressionProbe(probe_type="artifact", question="操作了哪个护肤柜档案ID？", required_terms=("cab-501",)),
            CompressionProbe(probe_type="decision", question="改用了什么修护方向？", required_terms=("泛醇B5",)),
            CompressionProbe(probe_type="continuity", question="今晚最后一步确认涂什么？", required_terms=("泛醇B5",)),
        ]
        comp = ContextCompressor(max_tokens=300, target_tokens=180, min_keep_tokens=80)
        ab = await compare_compression_strategies(comp, history, probes, tenant_key="ab_t", session_key="ab_s")

        self.assertLess(ab.naive_report.pass_rate, ab.anchored_report.pass_rate)
        self.assertEqual(ab.anchored_report.pass_rate, 1.0)
        self.assertLess(ab.anchored_tokens, ab.tokens_before)

    @settings(max_examples=30, deadline=None)
    @given(
        n_pairs=st.integers(min_value=2, max_value=8),
        max_tok=st.integers(min_value=40, max_value=300),
    )
    def test_property_anchored_compression_never_orphans_tool_message(self, n_pairs: int, max_tok: int) -> None:
        from Mojing.context.compressor import ContextCompressor

        msgs: list[Any] = []
        for idx in range(n_pairs):
            msgs.append(UserMessage(content=f"问题{idx}：我对成分{idx}过敏，想查档案 id-{idx}。"))
            if idx % 2 == 0:
                tc_id = f"tc_{idx}"
                msgs.append(AssistantMessage(content="", tool_calls=[{"id": tc_id, "name": "cron_list", "args": {}}]))
                msgs.append(ToolResultMessage(content='{"ok": true, "jobs": []}', tool_call_id=tc_id, name="cron_list"))
                msgs.append(AssistantMessage(content=f"回答{idx}：已确认档案 id-{idx}。"))
            else:
                msgs.append(AssistantMessage(content=f"回答{idx}：建议温和修护。"))

        async def _run() -> None:
            comp = ContextCompressor(max_tokens=max_tok, target_tokens=max(20, max_tok // 2), min_keep_tokens=20)
            res = await comp.compress_window(msgs)
            self.assertFalse(isinstance(res.current[0], ToolResultMessage), f"Orphan ToolResultMessage at start: {res.current}")
            for i, m in enumerate(res.current):
                if isinstance(m, ToolResultMessage):
                    self.assertGreater(i, 0)
                    prev_calls = [tc.get("id") for tc in (getattr(res.current[i - 1], "tool_calls", None) or [])]
                    self.assertIn(m.tool_call_id, prev_calls)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
