"""Blurry-face analysis failures ask for a new selfie instead of reusing the photo."""

from __future__ import annotations

import unittest

from Mojing.context.providers import _image_analysis_failure_content
from Mojing.runtime.activations.failures import build_runtime_task_failure_activation
from Mojing.tools.runtime_status import _task_status_guidance


class ImageFailureCopyTest(unittest.TestCase):
    def test_blurry_face_asks_for_a_new_selfie(self) -> None:
        request = build_runtime_task_failure_activation(
            tenant_key="user-1",
            source_session_key="main:chat",
            task_id="task-blur",
            task_type="image_analysis",
            error="该人脸图像整体清晰度严重不足，无法精准辨识肌肤细节",
        )
        self.assertIsNotNone(request)
        text = request.reminder_text
        self.assertIn("重新拍一张", text)
        self.assertIn("正脸自拍", text)
        self.assertIn("肌肤日记也没有生成", text)
        self.assertNotIn("刚才那张照片重新分析", text)

    def test_transient_image_failure_can_retry_the_same_photo(self) -> None:
        request = build_runtime_task_failure_activation(
            tenant_key="user-1",
            source_session_key="main:chat",
            task_id="task-timeout",
            task_type="image_analysis",
            error="upstream timeout",
        )
        self.assertIsNotNone(request)
        self.assertIn("刚才那张照片重新分析", request.reminder_text)

    def test_status_and_attention_ask_for_a_new_selfie(self) -> None:
        error = "该人脸图像整体清晰度严重不足"
        guidance = _task_status_guidance("image_analysis", "failed", error)
        attention = _image_analysis_failure_content({"last_error": error})
        for text in (guidance, attention):
            self.assertIn("正脸", text)
            self.assertIn("肌肤日记", text)
            self.assertTrue("未生成" in text or "没有生成" in text, msg=text)
            self.assertNotIn("重新分析一次", text)


if __name__ == "__main__":
    unittest.main()
