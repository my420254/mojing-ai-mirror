"""Tests for main agent image analysis status notes."""

from __future__ import annotations

import unittest

from Mojing.agent.main_agent import MainAgent


class _RuntimeTaskRepo:
    def __init__(self, latest=None) -> None:
        self.latest = latest

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        self.last_query = (tenant_key, task_type)
        return self.latest


class MainAgentImageStatusTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_image_analysis_note_guides_retry(self) -> None:
        agent = MainAgent.__new__(MainAgent)
        repo = _RuntimeTaskRepo(
            {
                "status": "failed",
                "last_error": "image analysis completion timeout",
                "updated_at": "2026-04-29 05:00:00",
            }
        )
        agent._runtime_task_repo = repo

        note = await agent._image_analysis_status_note("tenant-1")

        self.assertEqual(repo.last_query, ("tenant-1", "image_analysis"))
        self.assertIsNotNone(note)
        self.assertIn("最近一次图片分析失败", note)
        self.assertIn("image analysis completion timeout", note)
        self.assertIn("重新上传清晰正脸照", note)

    async def test_no_runtime_repo_returns_none(self) -> None:
        agent = MainAgent.__new__(MainAgent)
        agent._runtime_task_repo = None

        note = await agent._image_analysis_status_note("tenant-1")

        self.assertIsNone(note)


if __name__ == "__main__":
    unittest.main()
