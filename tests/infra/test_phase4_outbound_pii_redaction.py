from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from Mojing.llm.messages import AssistantMessage, UserMessage, SystemMessage, ToolResultMessage


class Phase4OutboundPiiRedactionTests(unittest.IsolatedAsyncioTestCase):
    def test_redact_pii_masks_mobile_idcard_email_bearer_and_coordinates(self) -> None:
        from Mojing.infra.pii_redactor import redact_pii

        raw = (
            "手机号13812345678，身份证110101199001011234，"
            "邮箱alice@example.com，Authorization: Bearer secret_token_123456，"
            "定位31.230412,121.473702；"
            "临床诊断：特应性皮炎；病历号：MR998811；ALT: 88 U/L，血糖 6.8 mmol/L"
        )
        masked = redact_pii(raw)
        self.assertNotIn("13812345678", masked)
        self.assertNotIn("110101199001011234", masked)
        self.assertNotIn("alice@example.com", masked)
        self.assertNotIn("secret_token_123456", masked)
        self.assertNotIn("31.230412", masked)
        self.assertNotIn("121.473702", masked)
        self.assertNotIn("特应性皮炎", masked)
        self.assertNotIn("MR998811", masked)
        self.assertNotIn("88 U/L", masked)
        self.assertNotIn("6.8 mmol/L", masked)

    async def test_volcengine_prepare_request_redacts_pii_and_coordinates_on_all_outbound_lanes(self) -> None:
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

        model = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro",
                api_key="test-key",
                prefix_cache=False,
            )
        )
        msgs = [
            SystemMessage(content="你是魔镜，帮用户分析肤质。"),
            UserMessage(
                content=[
                    {"type": "text", "text": "我手机13900001111，邮箱bob@test.com，坐标39.904200,116.407396，帮看下皮肤"},
                    {"type": "image_url", "image_url": {"url": "https://cdn.example.com/face.jpg"}},
                ]
            ),
            AssistantMessage(content="", tool_calls=[{"id": "c1", "name": "query_weather", "args": {"city": "北京"}}]),
            ToolResultMessage(
                content=json.dumps({"ok": True, "latitude": 39.9042, "longitude": 116.4074, "phone": "13900001111"}, ensure_ascii=False),
                tool_call_id="c1",
                name="query_weather",
            ),
        ]
        kwargs = await model._prepare_request(msgs, tools=None, stream=True)
        serialized = json.dumps(kwargs["input"], ensure_ascii=False)
        self.assertNotIn("13900001111", serialized)
        self.assertNotIn("bob@test.com", serialized)
        self.assertNotIn("39.9042", serialized)
        self.assertNotIn("116.407", serialized)
        self.assertIn("https://cdn.example.com/face.jpg", serialized)
        self.assertIn("帮看下皮肤", serialized)

    async def test_volcengine_prepare_request_fails_closed_when_redactor_raises(self) -> None:
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

        model = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-mini-260428",
                api_key="test-key",
                prefix_cache=False,
            )
        )
        with patch("Mojing.infra.pii_redactor.redact_pii", side_effect=ValueError("redactor down")):
            with self.assertRaises(RuntimeError) as ctx:
                await model._prepare_request([UserMessage(content="你好")], tools=None, stream=True)
            self.assertIn("outbound_pii_redaction_failed", str(ctx.exception))

    async def test_volcengine_prepare_request_sanitizes_image_url_query_and_blocks_private_host(self) -> None:
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

        model = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro",
                api_key="test-key",
                prefix_cache=False,
            )
        )
        msg_ok = UserMessage(
            content=[
                {"type": "image_url", "image_url": {"url": "https://cdn.example.com/face.jpg?phone=13800001111&sign=abc"}},
            ]
        )
        kwargs = await model._prepare_request([msg_ok], tools=None, stream=True)
        serialized = json.dumps(kwargs["input"], ensure_ascii=False)
        self.assertNotIn("13800001111", serialized)
        self.assertIn("sign=abc", serialized)

        msg_private = UserMessage(
            content=[
                {"type": "image_url", "image_url": {"url": "http://127.0.0.1:8080/internal.jpg"}},
            ]
        )
        with self.assertRaises(RuntimeError) as ctx:
            await model._prepare_request([msg_private], tools=None, stream=True)
        self.assertIn("outbound_image_url_blocked", str(ctx.exception))
