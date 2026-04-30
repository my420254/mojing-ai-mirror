"""Regression tests for Skin Diary Markdown concern state and image order."""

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

try:
    import aiomysql  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault(
        "aiomysql",
        types.SimpleNamespace(
            create_pool=None,
            Pool=object,
            pool=types.SimpleNamespace(_PoolConnectionContextManager=object),
        ),
    )

from simpleclaw.core.messages import ToolResultMessage

from Mojing.storage.subagent_store import _extract_postprocess_hints
from Mojing.subagent.skin_diary import SkinDiarySubagent


class _FakeImageRepo:
    async def get_latest(self, tenant_key: str) -> str:
        del tenant_key
        return "original-image-url"

    async def get_latest_excluding(self, tenant_key: str, exclude_refs: list[str]) -> str:
        del tenant_key, exclude_refs
        return "original-image-url"


class _FakeRetakeLatestImageRepo:
    async def get_latest(self, tenant_key: str) -> str:
        del tenant_key
        return "retake-image-url"

    async def get_latest_excluding(self, tenant_key: str, exclude_refs: list[str]) -> str:
        del tenant_key
        self.exclude_refs = exclude_refs
        return "original-image-url"


class _FakeDocumentRepo:
    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key, doc_name
        return "## skin\n\n### current_concerns\n\n- 下巴闭口｜来源：用户主诉关注｜状态：待确认｜不作为图片检测结论"


class _FakeResultRepo:
    async def get_latest(self, tenant_key: str):
        del tenant_key
        return None


class SkinDiaryMarkdownStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_turn_media_orders_original_before_retake(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._image_repo = _FakeImageRepo()  # type: ignore[attr-defined]

        refs = await agent.prepare_turn_media(
            "tenant-1",
            message="我重拍了，帮我再看下巴闭口",
            media=["retake-image-url"],
        )

        self.assertEqual(refs, ["original-image-url", "retake-image-url"])

    async def test_prepare_turn_media_excludes_current_retake_when_latest_is_retake(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        repo = _FakeRetakeLatestImageRepo()
        agent._image_repo = repo  # type: ignore[attr-defined]

        refs = await agent.prepare_turn_media(
            "tenant-1",
            message="我重拍了，帮我再看下巴闭口",
            media=["retake-image-url"],
        )

        self.assertEqual(repo.exclude_refs, ["retake-image-url"])
        self.assertEqual(refs, ["original-image-url", "retake-image-url"])

    async def test_user_md_current_concerns_are_injected_from_markdown(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._document_repo = _FakeDocumentRepo()  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]

        sections = await agent.fetch_dynamic_sections("tenant-1")

        self.assertEqual(len(sections), 1)
        self.assertIn("current_concerns", sections[0])
        self.assertIn("下巴闭口", sections[0])

    async def test_turn_dynamic_section_describes_image_order_for_retake(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._document_repo = _FakeDocumentRepo()  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]
        agent._image_repo = _FakeImageRepo()  # type: ignore[attr-defined]

        sections = await agent.fetch_turn_dynamic_sections(
            "tenant-1",
            message="我重拍了，再看下巴闭口",
            media=["retake-image-url"],
        )

        joined = "\n".join(sections)
        self.assertIn("第一张是原肌肤日记/原检测图", joined)
        self.assertIn("第二张及之后是用户本轮重拍/补拍图", joined)


class PostprocessHintExtractionTest(unittest.TestCase):
    def test_extracts_tool_postprocess_hint_from_new_messages(self) -> None:
        hint = {
            "type": "skin_diary_current_concern",
            "target_doc": "USER.md",
            "current_concern": {"label": "下巴闭口"},
        }
        messages = [
            ToolResultMessage(
                call_id="call-1",
                content=json.dumps({"ok": True, "postprocess_hint": hint}, ensure_ascii=False),
            )
        ]

        self.assertEqual(_extract_postprocess_hints(messages), [hint])
if __name__ == "__main__":
    unittest.main()
