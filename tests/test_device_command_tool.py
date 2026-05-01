"""Tests for Mojing device command integration."""

from __future__ import annotations

import json
import unittest

from Mojing.api.request_utils import (
    normalize_origin_session_key,
    normalize_session_key,
    resolve_agent_chat_context,
    resolve_volcano_context,
)
from Mojing.tools.device_command import DeviceCommandTool


class DeviceCommandToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_device_returns_user_visible_failure(self) -> None:
        tool = DeviceCommandTool(api_url="http://example.invalid/device")

        result = await tool.execute(command="volume_up")
        payload = json.loads(result.content)

        self.assertFalse(result.ok)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "missing_device")
        self.assertIn("缺少设备信息", payload["error"])

    async def test_context_accepts_device_id_and_code(self) -> None:
        tool = DeviceCommandTool(api_url="http://example.invalid/device")
        tool.set_context(device_id="123", device_code="abc")

        self.assertEqual(tool._device_id, 123)
        self.assertEqual(tool._device_code, "abc")

    def test_validates_supported_command(self) -> None:
        tool = DeviceCommandTool(api_url="http://example.invalid/device")

        self.assertEqual(tool.validate_params({"command": "volume_up"}), [])
        self.assertIn("unsupported command", tool.validate_params({"command": "bad"})[0])


class DeviceContextParsingTest(unittest.TestCase):
    def test_agent_chat_reads_device_fields(self) -> None:
        ctx = resolve_agent_chat_context(
            {
                "tenant_key": "tenant-1",
                "message": "把灯调亮一点",
                "user_context": {"deviceCode": "mirror-1"},
            }
        )

        self.assertEqual(ctx["device_code"], "mirror-1")

    def test_volcano_custom_reads_camel_case_device_fields(self) -> None:
        ctx = resolve_volcano_context(
            {
                "custom": json.dumps({"user_id": "u1", "deviceId": "42", "deviceCode": "mirror-42"}),
                "messages": [{"role": "user", "content": "拍一张照片"}],
            },
            {},
        )

        self.assertEqual(ctx["device_id"], "42")
        self.assertEqual(ctx["device_code"], "mirror-42")

    def test_volcano_custom_keeps_internal_main_session_id(self) -> None:
        ctx = resolve_volcano_context(
            {
                "custom": json.dumps({"user_id": "334", "session_id": "main:session_334_x"}),
                "messages": [{"role": "user", "content": "拍一张照片"}],
            },
            {},
        )

        self.assertEqual(ctx["tenant_key"], "334")
        self.assertEqual(ctx["session_key"], "main:session_334_x")
        self.assertEqual(ctx["origin_session_key"], "main:session_334_x")

    def test_agent_chat_context_wraps_frontend_session_id_as_main_session(self) -> None:
        ctx = resolve_agent_chat_context(
            {
                "user_id": "334",
                "user_context": {"session_id": "session_334_1777472228080"},
                "message": "拍一张照片",
            }
        )

        self.assertEqual(ctx["tenant_key"], "334")
        self.assertEqual(ctx["session_key"], "main:session_334_1777472228080")
        self.assertEqual(ctx["origin_session_key"], "main:session_334_1777472228080")

    def test_agent_chat_context_wraps_numeric_tenant_frontend_session(self) -> None:
        ctx = resolve_agent_chat_context(
            {
                "user_id": "290",
                "session_id": "session_290_1770106399774_U992Dj",
                "message": "拍一张照片",
            }
        )

        self.assertEqual(ctx["tenant_key"], "290")
        self.assertEqual(ctx["session_key"], "main:session_290_1770106399774_U992Dj")
        self.assertEqual(ctx["origin_session_key"], "main:session_290_1770106399774_U992Dj")

    def test_agent_chat_context_does_not_double_wrap_internal_session_key(self) -> None:
        ctx = resolve_agent_chat_context(
            {
                "user_id": "334",
                "session_id": "skin_diary:334",
                "message": "看看肌肤日记",
            }
        )

        self.assertEqual(ctx["session_key"], "skin_diary:334")
        self.assertEqual(ctx["origin_session_key"], "main:334")

    def test_agent_chat_subagent_context_uses_explicit_parent_main_session(self) -> None:
        ctx = resolve_agent_chat_context(
            {
                "user_id": "290",
                "session_id": "skin_diary:290",
                "origin_session_id": "session_290_1770106399774_U992Dj",
                "message": "看看肌肤日记",
            }
        )

        self.assertEqual(ctx["session_key"], "skin_diary:290")
        self.assertEqual(ctx["origin_session_key"], "main:session_290_1770106399774_U992Dj")

    def test_volcano_subagent_context_uses_explicit_parent_main_session(self) -> None:
        ctx = resolve_volcano_context(
            {
                "custom": json.dumps({
                    "user_id": "290",
                    "session_id": "deep_report:290",
                    "originSessionId": "session_290_1770106399774_U992Dj",
                }),
                "messages": [{"role": "user", "content": "解读报告"}],
            },
            {},
        )

        self.assertEqual(ctx["session_key"], "deep_report:290")
        self.assertEqual(ctx["origin_session_key"], "main:session_290_1770106399774_U992Dj")

    def test_event_stream_can_share_session_normalization_contract(self) -> None:
        self.assertEqual(
            normalize_session_key("session_290_1770106399774_U992Dj", "290"),
            "main:session_290_1770106399774_U992Dj",
        )
        self.assertEqual(
            normalize_session_key("main:session_290_1770106399774_U992Dj", "290"),
            "main:session_290_1770106399774_U992Dj",
        )
        self.assertEqual(normalize_session_key("skin_diary:290", "290"), "skin_diary:290")
        self.assertEqual(normalize_session_key("deep_report:290", "290"), "deep_report:290")

    def test_origin_session_normalization_always_targets_main_session(self) -> None:
        self.assertEqual(
            normalize_origin_session_key(
                "session_290_1770106399774_U992Dj",
                "290",
                session_key="skin_diary:290",
            ),
            "main:session_290_1770106399774_U992Dj",
        )
        self.assertEqual(
            normalize_origin_session_key("", "290", session_key="main:session_290_x"),
            "main:session_290_x",
        )
        self.assertEqual(
            normalize_origin_session_key("", "290", session_key="skin_diary:290"),
            "main:290",
        )


if __name__ == "__main__":
    unittest.main()
