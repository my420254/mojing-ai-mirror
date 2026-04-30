"""Tests for image analysis task payload contract."""

from __future__ import annotations

import unittest

from Mojing.tools.image_tools import build_image_analysis_envelope
from Mojing.tools.image_tools import AnalyzeImageTool


class ImageAnalysisPayloadTest(unittest.TestCase):
    def test_payload_uses_image_field_for_external_tool_contract(self) -> None:
        task = build_image_analysis_envelope(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            origin_session_key="main:session_123_1777472228080",
            image_ref="https://example.com/face.png",
            query="",
            source="upload",
        )

        self.assertEqual(task.payload["image"], "https://example.com/face.png")
        self.assertEqual(task.payload["session_id"], "main:session_123_1777472228080")
        self.assertEqual(task.payload["session_key"], "main:tenant-1")
        self.assertEqual(task.payload["origin_session_key"], "main:session_123_1777472228080")
        self.assertNotIn("image_ref", task.payload)


class _FakeImageRepo:
    async def get_latest(self, tenant_key: str) -> str | None:
        return "https://example.com/latest.png"


class AnalyzeImageToolPayloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_context_uses_origin_session_for_external_payload(self) -> None:
        tool = AnalyzeImageTool(image_repo=_FakeImageRepo())  # type: ignore[arg-type]
        tool.set_context(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            origin_session_key="main:session_123_1777472228080",
            media=["https://example.com/face.png"],
        )

        task = await tool.prepare_task()

        self.assertEqual(task.payload["session_key"], "main:tenant-1")
        self.assertEqual(task.payload["session_id"], "main:session_123_1777472228080")


if __name__ == "__main__":
    unittest.main()
