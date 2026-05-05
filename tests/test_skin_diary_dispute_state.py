"""Regression tests for Skin Diary Markdown concern state and tools."""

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
    async def get_latest_record_excluding(self, tenant_key: str, exclude_refs: list[str] | None = None):
        del tenant_key, exclude_refs
        return {"image_ref": "original-image-url"}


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
    async def test_tool_registry_registers_fetch_latest_image_when_image_repo_exists(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._llm = None  # type: ignore[attr-defined]
        agent._document_repo = _FakeDocumentRepo()  # type: ignore[attr-defined]
        agent._skin_profile_repo = object()  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]
        agent._image_repo = _FakeImageRepo()  # type: ignore[attr-defined]
        agent._runtime_task_repo = None  # type: ignore[attr-defined]
        agent._crop_endpoint_url = ""  # type: ignore[attr-defined]
        agent._crop_timeout_s = 20  # type: ignore[attr-defined]

        registry = agent.make_tool_registry("tenant-1")

        self.assertIn("generate_skin_diary", registry.tool_names)
        self.assertIn("fetch_latest_image", registry.tool_names)

    async def test_tool_registry_skips_fetch_latest_image_without_image_repo(self) -> None:
        agent = object.__new__(SkinDiarySubagent)
        agent._llm = None  # type: ignore[attr-defined]
        agent._document_repo = _FakeDocumentRepo()  # type: ignore[attr-defined]
        agent._skin_profile_repo = object()  # type: ignore[attr-defined]
        agent._result_repo = _FakeResultRepo()  # type: ignore[attr-defined]
        agent._image_repo = None  # type: ignore[attr-defined]
        agent._runtime_task_repo = None  # type: ignore[attr-defined]
        agent._crop_endpoint_url = ""  # type: ignore[attr-defined]
        agent._crop_timeout_s = 20  # type: ignore[attr-defined]

        registry = agent.make_tool_registry("tenant-1")

        self.assertIn("generate_skin_diary", registry.tool_names)
        self.assertNotIn("fetch_latest_image", registry.tool_names)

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

if __name__ == "__main__":
    unittest.main()
