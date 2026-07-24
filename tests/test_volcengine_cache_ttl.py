"""Regression tests for the Volcengine provider cache lifetime."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import VolcengineLLM


class VolcengineCacheTTLTest(unittest.TestCase):
    def test_prefix_and_session_cache_expire_after_one_hour(self) -> None:
        llm = VolcengineLLM(VolcengineConfig(api_key="test"))

        with patch("simpleclaw.llm.volcengine.time.time", return_value=1_000):
            body = llm._build_extra_body(cache_prefix=True, cache_enabled=True)

        self.assertEqual(VolcengineLLM._CACHE_TTL_S, 60 * 60)
        self.assertEqual(body["expire_at"], 4_600)
        self.assertEqual(body["caching"], {"type": "enabled", "prefix": True})


if __name__ == "__main__":
    unittest.main()
