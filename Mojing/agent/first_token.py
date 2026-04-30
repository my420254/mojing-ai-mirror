"""First-token opener lane.

This lane is deliberately outside the main ReactLoop:
- no tools
- no cold-path reminder
- no main-agent dynamic sections
- only a stable opener prompt plus shared conversation history
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger

from simpleclaw.core.messages import AssistantMessage, ToolResultMessage, UserMessage
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import VolcengineLLM

from Mojing.storage.llm_cache_repo import LLMCacheRepository, SessionCacheRecord

_FIRST_TOKEN_PROMPT_PATH = Path(__file__).parent.parent / "workspace" / "first_token.md"
_CACHE_EXPIRE_S = 2 * 24 * 60 * 60
_MAX_ACTIVE_WINDOW_CHARS = 3200
_MAX_LAST_REPLY_CHARS = 1200


@dataclass(slots=True)
class FirstTokenResult:
    text: str
    response_id: str
    cache_hit: bool


@dataclass(slots=True)
class _SharedContext:
    active_window_text: str
    last_main_reply: str
    context_version: int
    context_fingerprint: str


class FirstTokenAgent:
    """Generate a short opener through a no-tools Responses session cache."""

    provider = "volcengine"
    lane = "opener"
    cache_mode = "session_chain"

    def __init__(
        self,
        *,
        llm: VolcengineLLM,
        cache_repo: LLMCacheRepository,
        timeout_s: float = 0.8,
        enabled: bool = True,
    ) -> None:
        self._llm = llm
        self.config = llm.config
        self._cache_repo = cache_repo
        self.timeout_s = timeout_s
        self.enabled = enabled
        self._system_prompt = _load_prompt()
        self._prompt_fingerprint = _hash(self._system_prompt)

    async def generate(
        self,
        *,
        tenant_key: str,
        session_key: str,
        user_message: str,
        history: list,
        consolidated_from: int,
    ) -> FirstTokenResult | None:
        """Return a short opener and persist the new session response id."""
        return await self.generate_stream(
            tenant_key=tenant_key,
            session_key=session_key,
            user_message=user_message,
            history=history,
            consolidated_from=consolidated_from,
            on_token=None,
        )

    async def generate_stream(
        self,
        *,
        tenant_key: str,
        session_key: str,
        user_message: str,
        history: list,
        consolidated_from: int,
        on_token: Callable[[str], Awaitable[None]] | None,
    ) -> FirstTokenResult | None:
        """Stream a short opener, buffer it, then persist the session response id."""
        if not self.enabled:
            return None
        if not self._system_prompt.strip():
            return None
        if not user_message.strip():
            return None

        shared = _build_shared_context(history, consolidated_from=consolidated_from)
        record = await self._cache_repo.get_session_cache(
            provider=self.provider,
            lane=self.lane,
            tenant_key=tenant_key,
            session_key=session_key,
            model=self.config.model,
            thinking_type=_thinking_type(self.config),
            cache_mode=self.cache_mode,
            prompt_fingerprint=self._prompt_fingerprint,
            context_version=shared.context_version,
        )

        input_items = self._build_input(record, shared, user_message)
        visible_parts: list[str] = []
        first_delta_logged = False
        logger.info(
            "first_token start tenant={} session={} model={} cache_hit={} input_items={} prev_resp={} active_chars={} last_main_chars={}",
            tenant_key,
            session_key,
            self.config.model,
            bool(record),
            len(input_items),
            (record.response_id if record else "")[:24],
            len(shared.active_window_text),
            len(shared.last_main_reply),
        )

        async def _on_text(delta: str) -> None:
            nonlocal first_delta_logged
            if not first_delta_logged:
                logger.info("first_token first_delta tenant={} session={}", tenant_key, session_key)
                first_delta_logged = True
            remaining = 80 - sum(len(part) for part in visible_parts)
            if remaining <= 0:
                return
            clipped = delta[:remaining]
            visible_parts.append(clipped)
            if on_token is not None and clipped:
                await on_token(clipped)

        response = await self._llm.stream_session(
            input_items=input_items,
            previous_response_id=record.response_id if record else None,
            max_tokens=self.config.max_tokens,
            temperature=self.config.temperature,
            on_text=_on_text,
        )
        response_id = response.response_id
        text = _normalize_opener("".join(visible_parts) or response.output_text)
        if not text:
            await self._cache_repo.invalidate_session_cache(
                provider=self.provider,
                lane=self.lane,
                tenant_key=tenant_key,
                session_key=session_key,
                cache_mode=self.cache_mode,
            )
            return None

        base_response_id = (record.base_response_id or record.response_id) if record else response_id
        turn_count = (record.turn_count if record else 0) + 1
        expire_at = int(time.time()) + _CACHE_EXPIRE_S
        try:
            await self._cache_repo.upsert_session_cache(
                provider=self.provider,
                lane=self.lane,
                tenant_key=tenant_key,
                session_key=session_key,
                model=self.config.model,
                thinking_type=_thinking_type(self.config),
                cache_mode=self.cache_mode,
                prompt_fingerprint=self._prompt_fingerprint,
                context_version=shared.context_version,
                main_consolidated_from=consolidated_from,
                context_fingerprint=shared.context_fingerprint,
                response_id=response_id,
                base_response_id=base_response_id,
                turn_count=turn_count,
                expire_at=expire_at,
                metadata={
                    "cache_hit": bool(record),
                    "last_main_reply_chars": len(shared.last_main_reply),
                    "active_window_chars": len(shared.active_window_text),
                    "streamed": bool(on_token),
                },
            )
        except Exception as exc:
            logger.warning(
                "first_token session cache upsert failed tenant={} session={}: {}",
                tenant_key, session_key, exc,
            )
        logger.info(
            "first_token generated tenant={} session={} cache_hit={} chars={} resp_id={}",
            tenant_key, session_key, bool(record), len(text), response_id[:24],
        )
        return FirstTokenResult(text=text, response_id=response_id, cache_hit=bool(record))

    def _build_input(
        self,
        record: SessionCacheRecord | None,
        shared: _SharedContext,
        user_message: str,
    ) -> list[dict[str, Any]]:
        if record is not None:
            items: list[dict[str, Any]] = []
            if shared.last_main_reply:
                items.append({
                    "type": "message",
                    "role": "assistant",
                    "content": (
                        "上一轮主 agent 最终回复，仅作为对话连续性上下文：\n"
                        f"{shared.last_main_reply}"
                    ),
                })
            items.append({"type": "message", "role": "user", "content": user_message})
            return items

        items = [{
            "type": "message",
            "role": "system",
            "content": self._system_prompt,
        }]
        if shared.active_window_text:
            items.append({
                "type": "message",
                "role": "user",
                "content": "以下是近期共享对话历史，只用于保持上下文连续：\n" + shared.active_window_text,
            })
        items.append({"type": "message", "role": "user", "content": user_message})
        return items


def _load_prompt() -> str:
    if not _FIRST_TOKEN_PROMPT_PATH.exists():
        return ""
    return _FIRST_TOKEN_PROMPT_PATH.read_text(encoding="utf-8").strip()


def _thinking_type(config: VolcengineConfig) -> str:
    return "enabled" if config.thinking else "disabled"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _build_shared_context(history: list, *, consolidated_from: int) -> _SharedContext:
    active = history[consolidated_from:]
    active_text = _render_active_window(active)
    return _SharedContext(
        active_window_text=active_text,
        last_main_reply=_last_main_reply(active),
        context_version=int(consolidated_from or 0),
        context_fingerprint=_hash(active_text),
    )


def _render_active_window(messages: list) -> str:
    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            text = _content_to_text(msg.content)
            if text:
                lines.append(f"用户：{text}")
        elif isinstance(msg, AssistantMessage):
            if msg.content:
                lines.append(f"助手：{msg.content}")
        elif isinstance(msg, ToolResultMessage):
            continue
        if sum(len(line) for line in lines) >= _MAX_ACTIVE_WINDOW_CHARS:
            break
    text = "\n".join(lines)
    if len(text) <= _MAX_ACTIVE_WINDOW_CHARS:
        return text
    return text[-_MAX_ACTIVE_WINDOW_CHARS:]


def _last_main_reply(messages: list) -> str:
    """Return the latest assistant text in the active business history."""
    for msg in reversed(messages):
        if isinstance(msg, AssistantMessage) and msg.content.strip():
            text = msg.content.strip()
            return text[-_MAX_LAST_REPLY_CHARS:]
    return ""


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return str(content or "").strip()
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict):
            if item.get("type") in {"image_url", "input_image"} or "image_url" in item:
                parts.append("[用户上传了图片]")
            else:
                text = item.get("text") or item.get("content")
                if text:
                    parts.append(str(text))
        elif item:
            parts.append(str(item))
    return "\n".join(p.strip() for p in parts if p and str(p).strip()).strip()


def _normalize_opener(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    # Keep this lane visibly short even if the model ignores max_output_tokens.
    return text[:80]
