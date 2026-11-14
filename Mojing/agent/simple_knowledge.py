"""Simple Knowledge runner for Mojing Agent.

Handles direct skincare QA and instructions using doubao-seed-2-0-lite with
the compact short_knowledge.md prompt, 0 tools, and dedicated prefix caching.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger
from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.messages import AssistantMessage, UserMessage
from simpleclaw.core.timing import elapsed_ms
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.llm.volcengine import VolcengineLLM

from Mojing.config import make_simple_knowledge_llm_config

_ROOT = Path(__file__).resolve().parents[1]
_SHORT_KNOWLEDGE_PROMPT_PATH = _ROOT / "workspace" / "device" / "short_knowledge.md"

# Escalation triggers: if Lite model mentions needing to check cabinet, photos, or weather
_ESCALATION_PHRASES = (
    "我去查柜子",
    "帮你查一下柜子",
    "查一下私有柜",
    "我帮你看看照片",
    "我先看看照片",
    "我查一下天气",
    "看你的实际产品或当面照片",
)


class SimpleKnowledgeRunner:
    """Executes single-turn skincare QA through lightweight Lite model."""

    def __init__(
        self,
        *,
        llm: VolcengineLLM | None = None,
        cache_repo: Any | None = None,
        redis_client: Any | None = None,
    ) -> None:
        self._llm = llm or VolcengineLLM(
            make_simple_knowledge_llm_config(),
            cache_repo=cache_repo,
            prefix_cache_lane="device_simple_knowledge",
        )
        self._redis = redis_client
        self._prompt_text = ""
        if _SHORT_KNOWLEDGE_PROMPT_PATH.is_file():
            self._prompt_text = _SHORT_KNOWLEDGE_PROMPT_PATH.read_text(encoding="utf-8")

    async def run(
        self,
        message: str,
        *,
        history: list,
        tenant_key: str,
        session_key: str,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        interrupt_event: asyncio.Event | None = None,
    ) -> tuple[str, bool]:
        """Stream knowledge answer.

        Returns:
            tuple[str, bool]: (reply_text, needs_escalation)
        """
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        # Include recent turns for conversational continuity (e.g. "那早上呢")
        recent_turns = [m for m in history[-6:] if isinstance(m, (UserMessage, AssistantMessage))]
        recent_turns.append(UserMessage(message))

        # ⚡ Redis 语义/响应缓存快速路径 (0 Token 极速返回)
        # 仅针对无上下文的多轮依赖的标准护肤问答生效 (单轮直问)
        cache_key = None
        if self._redis is not None and len(recent_turns) == 1:
            q_norm = message.strip().lower()
            h = hashlib.sha256(q_norm.encode("utf-8")).hexdigest()
            cache_key = f"mojing:knowledge_resp:{h}"
            try:
                cached_answer = await self._redis.get(cache_key)
                if cached_answer:
                    logger.info(
                        "⚡ redis_cache_hit key={} query='{}' (0 Token return)",
                        cache_key, message[:30]
                    )
                    chunk_size = 4
                    for i in range(0, len(cached_answer), chunk_size):
                        if interrupt_event is not None and interrupt_event.is_set():
                            raise asyncio.CancelledError
                        piece = cached_answer[i : i + chunk_size]
                        if on_token is not None:
                            await on_token(piece)
                        await asyncio.sleep(0.005)
                    return cached_answer, False
            except asyncio.CancelledError:
                raise
            except Exception as cache_err:
                logger.debug("Redis knowledge cache check failed: {}", cache_err)

        builder = ContextBuilder(
            stable_sections=[self._prompt_text],
            tenant_key=tenant_key,
            cache_lane="device_simple_knowledge",
            cache_session_key=session_key,
            prefix_cache_tenant_key="__mojing_shared__",
            prefix_cache_session_key="__shared_knowledge__",
        )

        items = await builder.build_runtime_items(recent_turns, query=message)
        reply_parts: list[str] = []
        needs_escalation = False

        logger.info(
            "⏱ ttft knowledge.started session={} tenant={} +{}ms history_n={}",
            session_key, tenant_key, elapsed_ms(), len(recent_turns),
        )

        async for chunk in self._llm.stream(items, tools=None, max_tokens=256, temperature=0.2):
            if interrupt_event is not None and interrupt_event.is_set():
                raise asyncio.CancelledError
            if isinstance(chunk, TextChunk) and chunk.token:
                reply_parts.append(chunk.token)
                if on_token is not None:
                    await on_token(chunk.token)

        full_text = "".join(reply_parts).strip()

        # Check if the model explicitly requested escalation
        for phrase in _ESCALATION_PHRASES:
            if phrase in full_text:
                logger.warning(
                    "🚦 knowledge.escalation_triggered session={} phrase='{}'",
                    session_key, phrase
                )
                needs_escalation = True
                break

        # 写入 Redis 缓存 (24h TTL)
        if cache_key and self._redis is not None and not needs_escalation and full_text:
            try:
                await self._redis.set(cache_key, full_text, ex=86400)
            except Exception as cache_err:
                logger.debug("Redis knowledge cache write failed: {}", cache_err)

        return full_text, needs_escalation
