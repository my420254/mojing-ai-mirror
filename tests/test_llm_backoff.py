from __future__ import annotations

import unittest
from unittest.mock import patch

from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.llm.config import VolcengineConfig


class _Flaky(LLMProvider):
    def __init__(self) -> None:
        super().__init__(VolcengineConfig(api_key="test"))
        self.calls = 0

    async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
        del messages, tools, max_tokens, temperature, tool_choice
        self.calls += 1
        if self.calls < 3:
            raise RuntimeError("429 rate limit")
        yield TextChunk("ok")


class LLMBackoffTest(unittest.IsolatedAsyncioTestCase):
    async def test_transient_retry_waits_a_jittered_slice_of_the_cap(self) -> None:
        provider = _Flaky()
        slept: list[float] = []

        async def _sleep(delay: float) -> None:
            slept.append(delay)

        with (
            patch("simpleclaw.llm.base.random.uniform", return_value=0.25) as uniform,
            patch("simpleclaw.llm.base.asyncio.sleep", _sleep),
        ):
            chunks = [chunk async for chunk in provider.stream_with_retry([])]

        self.assertEqual([chunk.token for chunk in chunks], ["ok"])
        self.assertEqual(provider.calls, 3)
        self.assertEqual(slept, [0.25, 0.25])
        self.assertEqual([call.args for call in uniform.call_args_list], [(0, 1), (0, 2)])

    async def test_fallback_llm_recovers_when_primary_fails_before_first_token(self) -> None:
        class _Fallback(LLMProvider):
            def __init__(self) -> None:
                super().__init__(VolcengineConfig(api_key="test", model="lite-fallback"))
                self.calls = 0

            async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
                del messages, tools, max_tokens, temperature, tool_choice
                self.calls += 1
                yield TextChunk("from-fallback")

        class _FailingPrimary(LLMProvider):
            def __init__(self, fallback: LLMProvider) -> None:
                super().__init__(VolcengineConfig(api_key="test"), fallback_llm=fallback)

            async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
                del messages, tools, max_tokens, temperature, tool_choice
                raise RuntimeError("503 service unavailable")
                yield TextChunk("")

        async def _noop_sleep(_: float) -> None:
            return None

        fallback = _Fallback()
        primary = _FailingPrimary(fallback)
        with patch("simpleclaw.llm.base.asyncio.sleep", _noop_sleep):
            chunks = [chunk async for chunk in primary.stream_with_retry([])]

        self.assertEqual([chunk.token for chunk in chunks], ["from-fallback"])
        self.assertEqual(fallback.calls, 1)

    async def test_fallback_llm_not_invoked_after_first_token_streamed(self) -> None:
        class _Fallback(LLMProvider):
            def __init__(self) -> None:
                super().__init__(VolcengineConfig(api_key="test", model="lite-fallback"))
                self.calls = 0

            async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
                del messages, tools, max_tokens, temperature, tool_choice
                self.calls += 1
                yield TextChunk("duplicate")

        class _MidStreamFail(LLMProvider):
            def __init__(self, fallback: LLMProvider) -> None:
                super().__init__(VolcengineConfig(api_key="test"), fallback_llm=fallback)

            async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
                del messages, tools, max_tokens, temperature, tool_choice
                yield TextChunk("partial")
                raise RuntimeError("connection reset")

        fallback = _Fallback()
        primary = _MidStreamFail(fallback)
        seen: list[str] = []
        with self.assertRaises(RuntimeError):
            async for chunk in primary.stream_with_retry([]):
                seen.append(chunk.token)

        self.assertEqual(seen, ["partial"])
        self.assertEqual(fallback.calls, 0)

    def test_volcengine_llm_accepts_fallback_llm(self) -> None:
        from simpleclaw.llm.volcengine import VolcengineLLM

        fb = VolcengineLLM(VolcengineConfig(api_key="test", model="lite"))
        main = VolcengineLLM(VolcengineConfig(api_key="test", model="pro"), fallback_llm=fb)
        self.assertIs(main.fallback_llm, fb)
