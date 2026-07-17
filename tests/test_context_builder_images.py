import json
import unittest

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.messages import AssistantMessage, MediaRef, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.llm.volcengine import VolcengineLLM


class ContextBuilderImageHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_token_opener_is_skipped_after_formal_assistant_reply(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        history = [
            UserMessage("摸起来硬硬的，有点痛，还没冒白头"),
            AssistantMessage("知道啦"),
            AssistantMessage("我看一下之前那张照片。"),
            UserMessage("那今天怎么处理？"),
        ]

        messages = await builder.build(history)
        assistant_messages = [m for m in messages if m["role"] == "assistant"]

        self.assertEqual([m["content"] for m in assistant_messages], ["我看一下之前那张照片。"])

    async def test_current_turn_first_token_opener_is_kept_for_continuation(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        history = [
            UserMessage("摸起来硬硬的，有点痛，还没冒白头"),
            AssistantMessage("知道啦"),
        ]

        messages = await builder.build(history)
        assistant_messages = [m for m in messages if m["role"] == "assistant"]

        self.assertEqual([m["content"] for m in assistant_messages], ["知道啦"])

    async def test_current_turn_first_token_opener_is_kept_across_react_followup(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        history = [
            UserMessage("你漏了我下巴的痘痘啊"),
            AssistantMessage("知道啦"),
            AssistantMessage(
                "",
                [ToolCall(id="call-1", name="load_skill", arguments={"name": "skin_diary.current_concern_review"})],
            ),
            ToolResultMessage(call_id="call-1", content="场景 skill 已激活。"),
        ]

        messages = await builder.build(history)
        assistant_messages = [m for m in messages if m["role"] == "assistant"]

        self.assertEqual(assistant_messages[0]["content"], "知道啦")
        self.assertEqual(assistant_messages[1]["tool_calls"][0]["function"]["name"], "load_skill")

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

    async def test_retrieve_evidence_image_result_with_media_injects_model_visible_image(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        payload = {
            "ok": True,
            "action": "image_fetched",
            "image_url": "https://example.com/history.png",
            "uploaded_at": "2026-05-04 10:00:00",
            "source": "latest_known",
            "message_focus": "这是一张用户之前上传的皮肤照。",
        }
        history = [
            UserMessage("你看一下我之前那张图，痘印还明显吗？"),
            AssistantMessage(
                "我看一下之前那张照片。",
                [ToolCall(id="call-1", name="retrieve_evidence", arguments={"route": "historical_image"})],
            ),
            ToolResultMessage(
                call_id="call-1",
                content=json.dumps(payload, ensure_ascii=False),
                media=[
                    MediaRef(
                        type="image",
                        url="https://example.com/history.png",
                        media_id="img-1",
                        source="retrieve_evidence.historical_image",
                    )
                ],
            ),
        ]

        messages = await builder.build(history)

        self.assertEqual(messages[-1]["role"], "user")
        self.assertIsInstance(messages[-1]["content"], list)
        self.assertEqual(messages[-1]["content"][1]["image_url"]["url"], "https://example.com/history.png")

    async def test_tool_result_media_injects_model_visible_image(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        payload = {
            "ok": True,
            "action": "photo_ready",
            "message_focus": "照片已经返回，请基于图片继续分析。",
        }
        history = [
            UserMessage("拍一张照片看看"),
            AssistantMessage(
                "",
                [ToolCall(id="call-1", name="capture_photo", arguments={})],
            ),
            ToolResultMessage(
                call_id="call-1",
                content=json.dumps(payload, ensure_ascii=False),
                media=[
                    MediaRef(
                        type="image",
                        url="https://example.com/photo.png",
                        media_id="photo-1",
                        source="capture_photo",
                    )
                ],
            ),
        ]

        messages = await builder.build(history)

        self.assertEqual(messages[-1]["role"], "user")
        self.assertIsInstance(messages[-1]["content"], list)
        self.assertEqual(messages[-1]["content"][1]["image_url"]["url"], "https://example.com/photo.png")

    async def test_json_only_retrieve_evidence_image_result_does_not_inject_image(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        payload = {
            "ok": True,
            "action": "image_fetched",
            "image_url": "https://example.com/history.png",
        }
        history = [
            UserMessage("你看一下我之前那张图，痘印还明显吗？"),
            AssistantMessage(
                "我看一下之前那张照片。",
                [ToolCall(id="call-1", name="retrieve_evidence", arguments={"route": "historical_image"})],
            ),
            ToolResultMessage(call_id="call-1", content=json.dumps(payload, ensure_ascii=False)),
        ]

        messages = await builder.build(history)

        image_contexts = [
            m for m in messages
            if isinstance(m.get("content"), list)
            and any(part.get("image_url", {}).get("url") == "https://example.com/history.png"
                    for part in m["content"] if isinstance(part, dict))
        ]
        self.assertEqual(image_contexts, [])

    async def test_old_retrieve_evidence_image_result_does_not_reinject_image_after_new_user_turn(self):
        builder = ContextBuilder(["stable"], tenant_key="tenant_a")
        payload = {
            "ok": True,
            "action": "image_fetched",
            "image_url": "https://example.com/history.png",
        }
        history = [
            UserMessage("你看一下我之前那张图，痘印还明显吗？"),
            AssistantMessage(
                "我看一下之前那张照片。",
                [ToolCall(id="call-1", name="retrieve_evidence", arguments={"route": "historical_image"})],
            ),
            ToolResultMessage(
                call_id="call-1",
                content=json.dumps(payload, ensure_ascii=False),
                media=[
                    MediaRef(
                        type="image",
                        url="https://example.com/history.png",
                        media_id="img-1",
                        source="retrieve_evidence.historical_image",
                    )
                ],
            ),
            AssistantMessage("看到了，痘印不算突兀。"),
            UserMessage("那我今天怎么护肤？"),
        ]

        messages = await builder.build(history)

        image_contexts = [
            m for m in messages
            if isinstance(m.get("content"), list)
            and any(part.get("image_url", {}).get("url") == "https://example.com/history.png"
                    for part in m["content"] if isinstance(part, dict))
        ]
        self.assertEqual(image_contexts, [])


class ToolResultMediaBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_photo_ready_result_keeps_fc_text_and_adds_model_visible_image(self):
        builder = ContextBuilder(
            ["stable"],
            tenant_key="tenant_a",
        )
        payload = {
            "ok": True,
            "action": "photo_ready",
            "command": "capture_photo",
            "captureRequestId": "capture-1",
            "photoUrl": "https://example.com/device-photo.png",
            "cleanPhotoUrl": "https://example.com/device-photo-clean.png",
        }
        history = [
            UserMessage("可以，拍吧"),
            AssistantMessage(
                "",
                [ToolCall(id="call-photo", name="device_command", arguments={"command": "capture_photo"})],
            ),
            ToolResultMessage(call_id="call-photo", content=json.dumps(payload, ensure_ascii=False)),
        ]
        history[-1].media.append(MediaRef(
            type="image",
            url="https://example.com/device-photo-clean.png",
            media_id="capture-1",
            source="device_command.capture_photo",
        ))

        messages = await builder.build(history)

        tool_messages = [message for message in messages if message["role"] == "tool"]
        self.assertEqual(tool_messages[0]["content"], json.dumps(payload, ensure_ascii=False))
        self.assertEqual(messages[-1]["role"], "user")
        self.assertEqual(
            messages[-1]["content"][1]["image_url"]["url"],
            "https://example.com/device-photo-clean.png",
        )
        converted = VolcengineLLM._convert_messages(messages)
        self.assertTrue(any(item.get("type") == "function_call_output" for item in converted))
        self.assertTrue(
            any(
                block.get("type") == "input_image"
                and block.get("image_url") == "https://example.com/device-photo-clean.png"
                for item in converted
                for block in (item.get("content") if isinstance(item.get("content"), list) else [])
            )
        )

    async def test_old_photo_ready_result_is_not_reinjected_after_new_user_turn(self):
        builder = ContextBuilder(
            ["stable"],
            tenant_key="tenant_a",
        )
        payload = {
            "ok": True,
            "action": "photo_ready",
            "command": "capture_photo",
            "photoUrl": "https://example.com/device-photo.png",
        }
        history = [
            UserMessage("可以，拍吧"),
            AssistantMessage("", [ToolCall(id="call-photo", name="device_command", arguments={})]),
            ToolResultMessage(
                call_id="call-photo",
                content=json.dumps(payload),
                media=[
                    MediaRef(
                        type="image",
                        url="https://example.com/device-photo.png",
                        media_id="capture-1",
                        source="device_command.capture_photo",
                    )
                ],
            ),
            AssistantMessage("我看到照片了。"),
            UserMessage("那今晚怎么护理？"),
        ]

        messages = await builder.build(history)

        image_messages = [
            message
            for message in messages
            if isinstance(message.get("content"), list)
            and any(
                isinstance(part, dict) and part.get("type") == "image_url"
                for part in message["content"]
            )
        ]
        self.assertEqual(image_messages, [])


if __name__ == "__main__":
    unittest.main()
