"""Tests for Skin Diary current-concern card tool."""

from __future__ import annotations

import json
import sys
import types
import unittest

try:
    import loguru  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
        info=lambda *_, **__: None,
        debug=lambda *_, **__: None,
        warning=lambda *_, **__: None,
        error=lambda *_, **__: None,
    )))

from Mojing.tools.record_skin_concern import RecordSkinConcernTool


class RecordSkinConcernToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_returns_confirmation_card_and_postprocess_hint_without_repo(self) -> None:
        tool = RecordSkinConcernTool()
        tool.set_context(tenant_key="tenant-1")

        result = await tool.execute(
            label="下巴闭口",
            issue_type="闭口",
            body_part="下巴",
            source="user_claim",
            evidence="我的下巴闭口没检测出来",
        )
        payload = json.loads(result.content)

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "current_concern_card_ready")
        self.assertEqual(payload["concern"]["label"], "下巴闭口")
        self.assertEqual(payload["card"]["type"], "skin_diary_current_concern_card")
        self.assertEqual(payload["card"]["items"][0]["source"], "user_claim")
        self.assertIn("不作为本次图片检测结论", payload["message_focus"])

        hint = payload["postprocess_hint"]
        self.assertEqual(hint["type"], "skin_diary_current_concern")
        self.assertEqual(hint["target_doc"], "USER.md")
        self.assertEqual(hint["operation"], "upsert_current_concern")
        self.assertEqual(hint["current_concern"]["label"], "下巴闭口")

    async def test_normalizes_invalid_source_and_status(self) -> None:
        payload = json.loads((await RecordSkinConcernTool().execute(
            label="脸颊泛红",
            source="db_only",
            status="stored",
        )).content)

        self.assertEqual(payload["concern"]["source"], "user_claim")
        self.assertEqual(payload["concern"]["status"], "pending_confirmation")

    async def test_clips_long_free_text_fields(self) -> None:
        payload = json.loads((await RecordSkinConcernTool().execute(
            label=" 下巴   闭口 " * 20,
            sensation="刺痛" * 100,
            evidence="用户说下巴闭口很明显" * 100,
            note="后续重点观察" * 100,
        )).content)

        concern = payload["concern"]
        self.assertLessEqual(len(concern["label"]), 64)
        self.assertNotIn("  ", concern["label"])
        self.assertLessEqual(len(concern["sensation"]), 128)
        self.assertLessEqual(len(concern["evidence"]), 500)
        self.assertLessEqual(len(concern["note"]), 500)


if __name__ == "__main__":
    unittest.main()
