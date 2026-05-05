from __future__ import annotations

import json
import unittest
from datetime import datetime

from Mojing.tools.fetch_latest_image import FetchLatestImageTool


class _ImageRepo:
    def __init__(self, record=None) -> None:
        self.record = record
        self.calls: list[tuple[str, list[str]]] = []

    async def get_latest_record_excluding(self, tenant_key: str, exclude_refs: list[str] | None = None):
        self.calls.append((tenant_key, list(exclude_refs or [])))
        return self.record


class FetchLatestImageToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_latest_image_excluding_current_turn_media(self) -> None:
        repo = _ImageRepo({
            "job_id": "job-1",
            "image_id": "img-1",
            "image_ref": "https://example.com/history.png",
            "status": "user_md_synced",
            "created_at": datetime(2026, 5, 4, 10, 0, 0),
        })
        tool = FetchLatestImageTool(image_repo=repo)  # type: ignore[arg-type]
        tool.set_context(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            media=["https://example.com/current.png"],
            query="和上次比怎么样？",
        )

        result = await tool.execute()
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(repo.calls, [("tenant-1", ["https://example.com/current.png"])])
        self.assertEqual(payload["action"], "image_fetched")
        self.assertEqual(payload["image_url"], "https://example.com/history.png")
        self.assertEqual(payload["source"], "latest_before_current_turn")
        self.assertTrue(payload["excluded_current_turn"])

    async def test_returns_execution_fallback_when_record_disappears_after_gate(self) -> None:
        repo = _ImageRepo(None)
        tool = FetchLatestImageTool(image_repo=repo)  # type: ignore[arg-type]
        tool.set_context(tenant_key="tenant-1")

        result = await tool.execute()
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["action"], "image_unavailable")
        self.assertEqual(payload["reason"], "image_record_unavailable")


if __name__ == "__main__":
    unittest.main()
