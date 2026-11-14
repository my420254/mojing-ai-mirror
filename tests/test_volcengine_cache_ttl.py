"""Regression tests for the Volcengine provider cache lifetime."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import PrefixCacheEntry, VolcengineLLM, _with_llm_call_headers
from simpleclaw.runtime.items import RuntimeMessageItem


class VolcengineCallHeaderTest(unittest.TestCase):
    def test_with_llm_call_headers_merges_traceparent(self) -> None:
        from Mojing.api.request_link import RequestLink, bind, reset

        token = bind(RequestLink(trace_id="4bf92f3577b34da6a3ce929d0e0e4736"))
        try:
            kwargs = _with_llm_call_headers({"model": "doubao", "stream": True})
        finally:
            reset(token)
        headers = kwargs["extra_headers"]
        self.assertEqual(headers["X-Trace-Id"], "4bf92f3577b34da6a3ce929d0e0e4736")
        self.assertTrue(headers["traceparent"].startswith("00-4bf92f3577b34da6a3ce929d0e0e4736-"))

    def test_log_completion_commits_provider_usage(self) -> None:
        from types import SimpleNamespace

        from simpleclaw.runtime.turn_budget import (
            TurnTokenBudget,
            reset_current_turn_budget,
            set_current_turn_budget,
        )

        llm = VolcengineLLM(VolcengineConfig(api_key="test"))
        budget = TurnTokenBudget(max_tokens=10_000)
        token = set_current_turn_budget(budget)
        try:
            llm._log_completion(
                SimpleNamespace(
                    id="resp_1",
                    usage=SimpleNamespace(
                        input_tokens=1200,
                        output_tokens=80,
                        input_tokens_details=SimpleNamespace(cached_tokens=900),
                    ),
                )
            )
        finally:
            reset_current_turn_budget(token)
        self.assertEqual(budget.used_tokens, 1280)
        self.assertEqual(llm.last_usage["cached_tokens"], 900)


class VolcengineCacheTTLTest(unittest.TestCase):
    def test_prefix_and_session_cache_expire_after_one_hour(self) -> None:
        llm = VolcengineLLM(VolcengineConfig(api_key="test"))

        with patch("simpleclaw.llm.volcengine.time.time", return_value=1_000):
            body = llm._build_extra_body(cache_prefix=True, cache_enabled=True)

        self.assertEqual(VolcengineLLM._CACHE_TTL_S, 60 * 60)
        self.assertEqual(body["expire_at"], 4_600)
        self.assertEqual(body["caching"], {"type": "enabled", "prefix": True})


class VolcenginePrefixReuseTest(unittest.IsolatedAsyncioTestCase):
    async def test_reusing_prefix_does_not_cache_transient_turn_response(self) -> None:
        llm = VolcengineLLM(VolcengineConfig(api_key="test"))
        llm._ensure_prefix_cache = AsyncMock(return_value=PrefixCacheEntry(
            response_id="resp_shared_prefix",
            created_at=1_000,
            expire_at=4_600,
            prefix_hash="stable-hash",
        ))
        messages = [
            RuntimeMessageItem(
                role="system",
                content="stable\ndynamic",
                metadata={
                    "cache_stable_prefix": "stable",
                    "cache_dynamic_tail": "dynamic",
                },
            ),
            RuntimeMessageItem(role="user", content="hello"),
        ]

        kwargs, cache_debug = await llm._prepare_request(
            messages=messages,
            tools=[],
            max_tokens=128,
            temperature=0.2,
            tool_choice=None,
        )

        self.assertEqual(kwargs["previous_response_id"], "resp_shared_prefix")
        self.assertEqual(kwargs["extra_body"]["caching"], {"type": "enabled"})
        self.assertNotIn("prefix", kwargs["extra_body"]["caching"])
        self.assertNotIn("expire_at", kwargs["extra_body"])
        self.assertEqual(kwargs["extra_body"]["thinking"], {"type": "disabled"})
        self.assertIn("prompt_cache_key", kwargs)
        self.assertTrue(cache_debug["reused"])


if __name__ == "__main__":
    unittest.main()
