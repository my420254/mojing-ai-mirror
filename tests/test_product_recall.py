"""过去提到的瓶名只能引用原文。"""

from __future__ import annotations

import unittest

from simpleclaw.core.messages import AssistantMessage, UserMessage

from Mojing.agent.memory.product_recall import (
    grounded_past_product_reply,
    resolve_past_product_reply,
)


class PastProductRecallTests(unittest.IsolatedAsyncioTestCase):
    def test_other_questions_stay_with_the_model(self) -> None:
        self.assertIsNone(grounded_past_product_reply("今天天气怎么样", ["珂润身体乳"]))
        self.assertIsNone(grounded_past_product_reply("我柜里的身体乳是哪个", ["我在用珂润身体乳"]))

    def test_name_in_the_original_words_is_quoted(self) -> None:
        reply = grounded_past_product_reply(
            "我两天前说的身体乳是哪个来着？",
            ["我在用的珂润身体乳很好用。"],
        )
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("珂润", reply)
        self.assertNotIn("没留下", reply)

    def test_praise_without_a_name_is_not_invented(self) -> None:
        reply = grounded_past_product_reply(
            "我之前说的那个身体乳是哪个？",
            ["这瓶身体乳很好用。"],
        )
        self.assertEqual(reply, "这瓶的名字我没留下。")

    async def test_assistant_invention_is_not_a_source(self) -> None:
        reply = await resolve_past_product_reply(
            question="我两天前说的身体乳是哪个来着？",
            messages=[
                UserMessage(content="这瓶身体乳很好用。"),
                AssistantMessage(content="那是薇诺娜身体乳。"),
            ],
            db=None,
            tenant_key="",
        )
        self.assertEqual(reply, "这瓶的名字我没留下。")

    async def test_user_sentence_is_quoted(self) -> None:
        reply = await resolve_past_product_reply(
            question="我之前说很好用的身体乳是哪个？",
            messages=[UserMessage(content="我在用的珂润身体乳很好用。")],
            db=None,
            tenant_key="",
        )
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("珂润身体乳", reply)


if __name__ == "__main__":
    unittest.main()
