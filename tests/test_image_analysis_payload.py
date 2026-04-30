"""Tests for image analysis task payload contract."""

from __future__ import annotations

import unittest

from Mojing.tools.image_tools import build_image_analysis_envelope


class ImageAnalysisPayloadTest(unittest.TestCase):
    def test_payload_uses_image_field_for_external_tool_contract(self) -> None:
        task = build_image_analysis_envelope(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            image_ref="https://example.com/face.png",
            query="",
            source="upload",
        )

        self.assertEqual(task.payload["image"], "https://example.com/face.png")
        self.assertEqual(task.payload["session_id"], "main:tenant-1")
        self.assertEqual(task.payload["session_key"], "main:tenant-1")
        self.assertNotIn("image_ref", task.payload)


if __name__ == "__main__":
    unittest.main()
