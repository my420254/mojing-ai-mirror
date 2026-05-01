"""Regression tests for Skin Diary Markdown concern state and image order."""

from __future__ import annotations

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
    def __init__(self, docs: dict[str, str] | None = None) -> None:
        self.docs = docs or {
            "USER.md": (
                "## skin\n\n### current_concerns\n\n"
                "- 下巴闭口｜来源：用户主诉关注｜状态：待确认｜不作为图片检测结论"
            )
        }

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key
        return self.docs.get(doc_name)


class _FakeResultRepo:
    async def get_latest(self, tenant_key: str):
        del tenant_key
        return None


class _FakeRuntimeTaskRepo:
    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        del tenant_key, task_type
        return {
            "status": "succeeded",
            "updated_at": "2026-05-01 10:00:00",
            "completed_at": "2026-05-01 10:00:00",
            "last_error": None,
        }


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

    async def test_skin_diary_todo_document_is_injected(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._document_repo = _FakeDocumentRepo({
            "USER.md": "## skin\n\n（无内容）",
            "SKIN_DIARY_TODO.md": "## active\n\n- [ ] due: tonight｜观察下巴闭口",
        })  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]

        sections = await agent.fetch_dynamic_sections("tenant-1")

        joined = "\n".join(sections)
        self.assertIn("用户皮肤任务", joined)
        self.assertIn("观察下巴闭口", joined)

    async def test_generation_runtime_task_status_is_injected(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._document_repo = _FakeDocumentRepo()  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]
        agent._runtime_task_repo = _FakeRuntimeTaskRepo()  # type: ignore[attr-defined]

        sections = await agent.fetch_dynamic_sections("tenant-1")

        joined = "\n".join(sections)
        self.assertIn("肌肤日记生成任务状态", joined)
        self.assertIn("skin_diary_generated", joined)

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

if __name__ == "__main__":
    unittest.main()
