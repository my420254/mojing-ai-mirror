"""Regression tests for structured postprocess hints."""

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

from Mojing.agent.postprocess import PostprocessHook
from simpleclaw.harness.hooks import TurnContext
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk


class _MemoryDocumentRepo:
    def __init__(self, initial_user_md: str = "") -> None:
        self.docs = {"USER.md": initial_user_md}

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key
        return self.docs.get(doc_name)

    async def set(self, tenant_key: str, doc_name: str, content: str) -> None:
        del tenant_key
        self.docs[doc_name] = content


class _HintAwareLLM:
    def __init__(self, updated_skin_section: str) -> None:
        self.updated_skin_section = updated_skin_section
        self.calls: list[list[dict]] = []

    async def stream_with_retry(self, messages, **_):
        self.calls.append(messages)
        if len(self.calls) == 1:
            user_message = [m for m in messages if m.get("role") == "user"][-1]["content"]
            assert "skin_diary_current_concern" in user_message
            assert "下巴闭口" in user_message
            yield ToolCallChunk(
                id="call-update-user-md",
                name="update_user_section",
                arguments={
                    "section": "skin",
                    "content": self.updated_skin_section,
                },
            )
            return

        yield TextChunk("done.")


class PostprocessHintTest(unittest.IsolatedAsyncioTestCase):
    async def test_skin_diary_current_concern_hint_updates_user_md(self) -> None:
        initial_user_md = "## skin\n\n（无内容）\n\n## lifestyle\n\n（无内容）"
        updated_user_md = (
            "## skin\n\n"
            "### current_concerns\n\n"
            "- 下巴闭口｜来源：用户主诉关注｜状态：待确认｜部位：下巴｜类型：闭口｜"
            "不作为图片检测结论\n\n"
            "## lifestyle\n\n（无内容）"
        )
        updated_skin_section = (
            "### current_concerns\n\n"
            "- 下巴闭口｜来源：用户主诉关注｜状态：待确认｜部位：下巴｜类型：闭口｜"
            "不作为图片检测结论"
        )
        repo = _MemoryDocumentRepo(initial_user_md)
        llm = _HintAwareLLM(updated_skin_section)
        hook = PostprocessHook(llm=llm, document_repo=repo)  # type: ignore[arg-type]

        result = await hook.on_turn_end(TurnContext(
            tenant_key="tenant-1",
            session_key="skin_diary:tenant-1",
            user_message="我下巴明明有闭口，你没检测出来",
            assistant_reply="我先按你的主诉作为当前关注记下来，但不作为本次图片检测结论。",
            postprocess_hints=[{
                "type": "skin_diary_current_concern",
                "target_doc": "USER.md",
                "operation": "upsert_current_concern",
                "markdown_section": "skin.current_concerns",
                "current_concern": {
                    "label": "下巴闭口",
                    "source": "user_claim",
                    "status": "pending_confirmation",
                    "body_part": "下巴",
                    "issue_type": "闭口",
                },
                "instructions": "写入 USER.md，并标明用户主诉关注，不作为图片检测结论。",
            }],
        ))

        self.assertEqual(result.status, "succeeded")
        self.assertIn("下巴闭口", repo.docs["USER.md"])
        self.assertIn("不作为图片检测结论", repo.docs["USER.md"])
        self.assertIn("## lifestyle", repo.docs["USER.md"])


if __name__ == "__main__":
    unittest.main()
