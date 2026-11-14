"""原文记录：型号和柜内编号在压缩后仍按原文可读，并对比窗口参数。"""

from __future__ import annotations

import json
import unittest

from simpleclaw.context.compressor import ContextCompressor
from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.memory.base import MemoryItem

from Mojing.agent.memory.exact_records import (
    extract_exact_facts,
    format_pinned_records,
    merge_exact_fact,
    retain_exact_records,
)
from Mojing.storage.memory_repo import AgentMemory


def _fact_turn() -> list:
    return [
        UserMessage(content="我的精华型号是242，先记一下。"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(
                id="c1",
                name="lookup_skincare_cabinet_product_status",
                arguments={"brand": "修丽可", "product_name": "色修"},
            )],
        ),
        ToolResultMessage(
            call_id="c1",
            content=json.dumps(
                {"ok": True, "product_id": 1605, "brand": "修丽可", "product_name": "色修"},
                ensure_ascii=False,
            ),
        ),
    ]


def _filler(index: int) -> list:
    user = ("今天皮肤还是有点干，先聊聊保湿和作息。" * 4) + f"第{index}次"
    assistant = "先把保湿做稳，这一轮先不叠加新功效。" * 4
    return [UserMessage(content=user), AssistantMessage(content=assistant)]


def _visible_text(messages: list) -> str:
    parts: list[str] = []
    for message in messages:
        content = getattr(message, "content", "")
        if isinstance(content, str):
            parts.append(content)
    return "\n".join(parts)


async def filler_turns_until_model_leaves(
    *,
    max_tokens: int,
    target_tokens: int,
    min_keep_tokens: int,
    limit: int = 180,
) -> int | None:
    """返回型号 242 第一次离开模型眼前窗口时，后面已经聊了多少轮。一直留着则是 None。"""
    compressor = ContextCompressor(
        max_tokens=max_tokens,
        target_tokens=target_tokens,
        min_keep_tokens=min_keep_tokens,
    )
    for turns in range(1, limit + 1):
        messages = _fact_turn()
        for index in range(turns):
            messages.extend(_filler(index))
        result = await compressor.compress_window(messages)
        if "242" not in _visible_text(result.current):
            return turns
    return None


class _Memory:
    def __init__(self) -> None:
        self.items: dict[str, MemoryItem] = {}

    async def list_exact_records(self) -> list[MemoryItem]:
        return list(self.items.values())

    async def store(self, key, content, *, description="", metadata=None, memory_type="chitchat"):
        del memory_type
        self.items[key] = MemoryItem(
            key=key,
            content=content,
            description=description,
            metadata=dict(metadata or {}),
        )


class ExactRecordTests(unittest.IsolatedAsyncioTestCase):
    def test_user_product_phrase_is_copied(self) -> None:
        facts = extract_exact_facts([
            UserMessage(content="我在用的珂润身体乳很好用。"),
        ], seq_base=1)
        phrases = [fact.description for fact in facts]
        self.assertIn("珂润身体乳", phrases)
        facts = extract_exact_facts([
            UserMessage(content="我的手机号是123456789。"),
            UserMessage(content="我的精华型号是242。"),
        ], seq_base=1)
        self.assertEqual([fact.description for fact in facts], ["242"])
        self.assertIn("242", facts[0].content)
        self.assertNotIn("123456789", facts[0].content)

    def test_cabinet_id_is_copied_only_from_cabinet_tool(self) -> None:
        messages = _fact_turn()
        messages.append(ToolResultMessage(
            call_id="other",
            content=json.dumps({"product_id": 9999, "brand": "别的", "product_name": "东西"}),
        ))
        facts = extract_exact_facts(messages, seq_base=1)
        values = {fact.description for fact in facts}
        self.assertIn("242", values)
        self.assertIn("1605", values)
        self.assertNotIn("9999", values)

    def test_newer_model_supersedes_and_older_replay_does_not(self) -> None:
        first = extract_exact_facts([UserMessage(content="精华型号是242。")], seq_base=10)[0]
        second = extract_exact_facts([UserMessage(content="精华型号是243。")], seq_base=20)[0]
        merged = merge_exact_fact(
            MemoryItem(key=first.key, content=first.content, description=first.description, metadata={"seq": first.seq}),
            second,
        )
        self.assertIsNotNone(merged)
        assert merged is not None
        self.assertIn("243", merged.content)
        self.assertIn("242", merged.metadata["previous"][0]["content"])
        replay = merge_exact_fact(
            MemoryItem(key=merged.key, content=merged.content, description="243", metadata={"seq": merged.seq, "previous": merged.metadata["previous"]}),
            first,
        )
        self.assertIsNone(replay)

    async def test_dropped_slice_keeps_verbatim_record(self) -> None:
        messages = _fact_turn()
        for index in range(40):
            messages.extend(_filler(index))
        compressor = ContextCompressor(max_tokens=2200, target_tokens=1000, min_keep_tokens=600)
        result = await compressor.compress_window(messages)
        self.assertNotIn("242", _visible_text(result.current))
        memory = _Memory()
        written = await retain_exact_records(memory, result.dropped, seq_base=1)
        self.assertTrue(written)
        pinned = format_pinned_records(list(memory.items.values()))
        self.assertIn("242", pinned)
        self.assertIn("1605", pinned)
        self.assertIn("这个编号我没记下", pinned)
        self.assertIn("不要合成一个新编号", pinned)

    async def test_summarizer_cannot_overwrite_exact_topic(self) -> None:
        db = _Db()
        memory = AgentMemory(db, tenant_key="t1", source="main")
        await memory.store("product_model:精华:型号", "精华的型号是999", memory_type="record")
        self.assertEqual(db.conn.executed, [])

    async def test_window_sizes_drop_the_model_at_different_turns(self) -> None:
        current = await filler_turns_until_model_leaves(max_tokens=2200, target_tokens=1000, min_keep_tokens=600)
        library = await filler_turns_until_model_leaves(max_tokens=6000, target_tokens=3000, min_keep_tokens=1500)
        tighter = await filler_turns_until_model_leaves(max_tokens=1500, target_tokens=800, min_keep_tokens=400)
        wider = await filler_turns_until_model_leaves(max_tokens=4000, target_tokens=1800, min_keep_tokens=900)
        self.assertIsNotNone(tighter)
        self.assertIsNotNone(current)
        self.assertIsNotNone(wider)
        self.assertIsNotNone(library)
        assert tighter is not None and current is not None and wider is not None and library is not None
        self.assertLess(tighter, current)
        self.assertLess(current, wider)
        self.assertLess(wider, library)
        print(
            "\n窗口对比：型号242离开眼前时，中间已经插入的闲聊轮数\n"
            f"1500/800/400 -> {tighter} 轮\n"
            f"2200/1000/600（现在用的） -> {current} 轮\n"
            f"4000/1800/900 -> {wider} 轮\n"
            f"6000/3000/1500（库默认） -> {library} 轮\n"
        )


class _Conn:
    def __init__(self) -> None:
        self.executed: list = []

    async def execute(self, sql, *params):
        self.executed.append((sql, params))

    async def fetch(self, sql, *params):
        self.executed.append((sql, params))
        return []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Db:
    def __init__(self) -> None:
        self.conn = _Conn()

    def acquire(self):
        return self.conn


if __name__ == "__main__":
    unittest.main()
