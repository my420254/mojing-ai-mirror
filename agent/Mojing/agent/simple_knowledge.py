"""Mojing Agent 通用护肤科普（Simple Knowledge）执行器。

使用轻量级 `doubao-seed-2-0-lite` 模型配合精简 `short_knowledge.md` 提示词与专用前缀缓存，
处理纯护肤科普问答（0 工具），并串联 Redis 语义缓存以及含越权词/实时信息需求的自动升级机制。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from loguru import logger

from Mojing.config import make_simple_knowledge_llm_config
from Mojing.context.assembler import ContextAssembler
from Mojing.infra.semantic_cache import SemanticQACache
from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    UserMessage,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.runtime.timing import elapsed_ms

_ROOT = Path(__file__).resolve().parents[1]
_SHORT_KNOWLEDGE_PROMPT_PATH = _ROOT / "workspace" / "device" / "short_knowledge.md"

# 自动升级触发短语：一旦轻量模型提示需要查询护肤柜、查看照片或获取实时天气/个体档案，立即切回完整 HARD 主链
_ESCALATION_PHRASES = (
    "ESCALATE_TO_TOOL_AGENT",
    "我去查柜子",
    "帮你查一下柜子",
    "查一下私有柜",
    "我帮你看看照片",
    "我先看看照片",
    "我查一下天气",
    "看你的实际产品或当面照片",
)


_FOLLOWUP_ANAPHORA = (
    "那",
    "然后",
    "它",
    "这个",
    "那个",
    "这款",
    "那款",
    "这瓶",
    "那瓶",
    "上面",
    "刚才",
    "继续",
    "为什么",
)


def _is_self_contained_cacheable_query(message: str, *, has_history: bool) -> bool:
    """判断问题是否属于无上下文依赖的独立科普提问，决定多轮场景下是否允许命中 Redis 语义缓存。"""
    text = str(message or "").strip()
    if len(text) < 4:
        return False
    if has_history:
        if len(text) < 6:
            return False
        if any(text.startswith(p) for p in _FOLLOWUP_ANAPHORA) or any(
            tok in text for tok in ("它", "这个", "那个", "这款", "那款", "刚才")
        ):
            return False
    return True


class SimpleKnowledgeRunner:
    """通过轻量 Lite 模型执行单轮零工具通用护肤科普问答。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        cache_repo: Any | None = None,
        redis_client: Any | None = None,
    ) -> None:
        if llm is None:
            sc_cfg = make_simple_knowledge_llm_config()
            cfg = VolcengineConfig(
                model=sc_cfg.model,
                api_key=sc_cfg.api_key,
                api_base=sc_cfg.api_base or "https://ark.cn-beijing.volces.com/api/v3",
                max_tokens=256,
                temperature=0.2,
                thinking=bool(getattr(sc_cfg, "thinking", False)),
                prefix_cache_lane="device_simple_knowledge",
            )
            self._llm: Any = VolcengineChatModel(config=cfg, cache_repo=cache_repo)
        else:
            self._llm = llm
        self._redis = redis_client
        self._semantic_cache = (
            SemanticQACache(redis_client) if redis_client is not None else None
        )
        self._prompt_text = ""
        if _SHORT_KNOWLEDGE_PROMPT_PATH.is_file():
            self._prompt_text = _SHORT_KNOWLEDGE_PROMPT_PATH.read_text(encoding="utf-8")
        self._prompt_text = (
            (self._prompt_text + "\n\n" if self._prompt_text else "")
            + "【严格真实性原则】你当前没有工具或实时数据权限，严禁编造实时天气、气温、用户个人记忆或具体产品库数据；"
            "如果问题依赖实时信息、用户个人档案/历史或工具查询，只输出 ESCALATE_TO_TOOL_AGENT。"
        )

    async def lookup_cache(
        self, message: str, *, has_history: bool = False
    ) -> tuple[str | None, float, str]:
        """针对独立通用护肤问答检索 Redis L1 语义缓存（0 Token 返回）。"""
        if self._semantic_cache is None:
            return None, 0.0, "skip"
        if not _is_self_contained_cacheable_query(message, has_history=has_history):
            return None, 0.0, "skip"
        try:
            return await self._semantic_cache.lookup(message)
        except Exception as cache_err:
            logger.debug("Semantic knowledge cache check failed: {}", cache_err)
            return None, 0.0, "skip"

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
        """流式生成科普回答。

        Returns:
            tuple[str, bool]: `(回复文本, 是否需升级至 Pro 全工具主链路)`。
        """
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        # Include recent turns for conversational continuity (e.g. "那早上呢")
        recent_turns = [
            m for m in history[-6:] if isinstance(m, (UserMessage, AssistantMessage))
        ]
        recent_turns.append(UserMessage(message))

        # ⚡ Redis 语义缓存快速路径 (0 Token 极速返回，严格排除个人/孕期/过敏与指代追问)
        cache_eligible = (
            self._semantic_cache is not None
            and _is_self_contained_cacheable_query(
                message, has_history=len(recent_turns) > 1
            )
        )
        if cache_eligible:
            try:
                cached_answer, sim, mode = await self._semantic_cache.lookup(message)
                if cached_answer:
                    logger.info(
                        "⚡ semantic_cache_hit mode={} sim={} query='{}' (0 Token return)",
                        mode,
                        sim,
                        message[:30],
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
                logger.debug("Semantic knowledge cache check failed: {}", cache_err)

        reply_parts: list[str] = []
        needs_escalation = False
        buffered: list[str] = []
        flushed = False

        async def _emit(tok: str) -> None:
            nonlocal flushed
            if on_token is None:
                return
            if flushed:
                await on_token(tok)
                return
            buffered.append(tok)
            joined = "".join(buffered)
            if any(phrase in joined for phrase in _ESCALATION_PHRASES):
                return
            # 前瞻缓冲至少达到最大升级触发短语长度（约 32 字符）再开始向 SSE 吐字，
            # 防止内部标识语 `ESCALATE_TO_TOOL_AGENT` 提前漏出给端上客户端。
            if len(joined) >= 32:
                flushed = True
                await on_token(joined)
                buffered.clear()

        logger.info(
            "⏱ ttft knowledge.started session={} tenant={} +{}ms history_n={}",
            session_key,
            tenant_key,
            elapsed_ms(),
            len(recent_turns),
        )

        if isinstance(self._llm, LLMProvider):
            lc_history = [
                UserMessage(content=m.content)
                if isinstance(m, (UserMessage, UserMessage))
                else AssistantMessage(content=m.content or "")
                for m in recent_turns
            ]
            lc_messages = ContextAssembler().assemble(
                system_prompt=self._prompt_text,
                history=lc_history,
            )
            async for chunk in self._llm.astream(lc_messages):
                if interrupt_event is not None and interrupt_event.is_set():
                    raise asyncio.CancelledError
                if isinstance(chunk, AssistantMessageChunk) and chunk.content:
                    tok = str(chunk.content)
                    reply_parts.append(tok)
                    await _emit(tok)
        else:
            async for chunk in self._llm.stream(
                recent_turns, tools=None, max_tokens=256, temperature=0.2
            ):
                if interrupt_event is not None and interrupt_event.is_set():
                    raise asyncio.CancelledError
                tok = (
                    getattr(chunk, "content", None)
                    or getattr(chunk, "token", None)
                    or ""
                )
                if tok:
                    reply_parts.append(str(tok))
                    await _emit(str(tok))

        full_text = "".join(reply_parts).strip()

        # 检查完整输出中是否包含需要升级由工具 Agent 接管的信号词
        for phrase in _ESCALATION_PHRASES:
            if phrase in full_text:
                logger.warning(
                    "🚦 knowledge.escalation_triggered session={} phrase='{}'",
                    session_key,
                    phrase,
                )
                needs_escalation = True
                break

        if not needs_escalation and not flushed and buffered and on_token is not None:
            await on_token("".join(buffered))

        # 写入 Redis 语义缓存 (24h TTL)
        if cache_eligible and not needs_escalation and full_text:
            await self._semantic_cache.store(message, full_text)

        return full_text, needs_escalation
