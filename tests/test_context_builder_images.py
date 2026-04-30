import unittest

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.messages import AssistantMessage, UserMessage


class ContextBuilderImageHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_historical_images_are_replaced_with_placeholder(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        history = [
            UserMessage([
                {"type": "text", "text": "我传一张正脸照片"},
                {
                    "type": "image_url",
                    "image_url": {"url": "https://example.com/face.png"},
                },
            ]),
            AssistantMessage("看到了。"),
            UserMessage("现在说说我的鼻翼泛红。"),
        ]

        messages = await builder.build(history)
        user_messages = [m for m in messages if m["role"] == "user"]

        self.assertEqual(user_messages[0]["content"], "我传一张正脸照片\n[用户已上传图片]")
        self.assertNotIn("https://example.com/face.png", user_messages[0]["content"])
        self.assertEqual(user_messages[1]["content"], "现在说说我的鼻翼泛红。")

    async def test_current_turn_image_is_kept(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        image_content = [
            {"type": "text", "text": "我传一张正脸照片"},
            {
                "type": "image_url",
                "image_url": {"url": "https://example.com/face.png"},
            },
        ]

        messages = await builder.build([UserMessage(image_content)])
        user_messages = [m for m in messages if m["role"] == "user"]

        self.assertIs(user_messages[0]["content"], image_content)


if __name__ == "__main__":
    unittest.main()
