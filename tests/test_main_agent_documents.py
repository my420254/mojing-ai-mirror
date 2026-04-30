"""Tests for tenant document injection in MainAgent."""

from __future__ import annotations

import unittest

from Mojing.agent.main_agent import MainAgent


class _DocRepo:
    def __init__(self, docs: dict[str, str]) -> None:
        self.docs = docs

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key
        return self.docs.get(doc_name)


class _ImageRepo:
    async def get_latest_time(self, tenant_key: str):
        del tenant_key
        return None


class MainAgentDocumentsTest(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_dynamic_sections_injects_tenant_soul_and_boundaries(self) -> None:
        agent = MainAgent.__new__(MainAgent)
        agent._document_repo = _DocRepo(
            {
                "USER.md": "## style\n\n- 回复长度偏好：简短",
                "SOUL.md": "- 偏好直接说结论",
                "BOUNDARIES.md": "- 拒绝聊年龄",
            }
        )
        agent._image_repo = _ImageRepo()
        agent._runtime_task_repo = None
        agent._deep_report_repo = None

        sections = await agent.fetch_dynamic_sections("tenant-1")
        joined = "\n\n".join(sections)

        self.assertIn("## style", joined)
        self.assertIn("【用户沟通偏好 · SOUL.md】", joined)
        self.assertIn("偏好直接说结论", joined)
        self.assertIn("【用户红线 · 不要触碰】", joined)
        self.assertIn("拒绝聊年龄", joined)


if __name__ == "__main__":
    unittest.main()
