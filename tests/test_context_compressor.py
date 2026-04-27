"""Tests for context token estimation."""

from __future__ import annotations

import unittest

from simpleclaw.context.compressor import estimate_content_tokens
from simpleclaw.core.messages import UserMessage
from simpleclaw.context.compressor import _estimate_tokens


class ContextCompressorEstimateTest(unittest.TestCase):
    def test_chinese_estimate_is_cjk_aware(self) -> None:
        text = "这是一个中文上下文估算测试" * 10

        self.assertGreater(estimate_content_tokens(text), len(text) // 2)

    def test_multimodal_content_counts_text_and_url(self) -> None:
        content = [
            {"type": "text", "text": "帮我看看这张脸最近状态"},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
        ]

        self.assertGreater(estimate_content_tokens(content), 1)

    def test_message_estimator_handles_multimodal_user_message(self) -> None:
        msg = UserMessage(content=[
            {"type": "text", "text": "这张照片看起来怎么样"},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
        ])

        self.assertGreater(_estimate_tokens([msg]), 1)


if __name__ == "__main__":
    unittest.main()
