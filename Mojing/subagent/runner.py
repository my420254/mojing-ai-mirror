from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger

from Mojing.context.assembler import ContextBuilder
from Mojing.context.types import AttentionPacket, ContextSection
from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import Message
from Mojing.runtime.session_loop import (
    ErrorEvent,
    TextEvent,
)
from Mojing.runtime.session_loop import MojingSessionLoop as ReactLoop
from Mojing.tools.registry import ToolRegistry


class SubagentRunner:

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run_turn(
        self,
        message: str,
        history: list[Message],
        context_builder: ContextBuilder,
        tool_registry: ToolRegistry,
        *,
        dynamic_context_sections: list[ContextSection] | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        persist_user_input: bool = True,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        consolidated_from: int = 0,
        history_offset: int = 0,
        attention_packets: list[AttentionPacket] | None = None,
        context_metadata: dict | None = None,
        on_prompt_messages: Callable[[list[Message]], None] | None = None,
        on_attention_packets: Callable[[list[AttentionPacket]], None] | None = None,
        interrupt_event: asyncio.Event | None = None,
        on_loop_created: Callable[[ReactLoop], None] | None = None,
    ) -> tuple[list[Message], str]:
        loop = ReactLoop(
            llm=self._llm,
            tool_registry=tool_registry,
            context_builder=context_builder,
        )
        loop.messages = list(history)
        loop.history_offset = history_offset
        loop.consolidated_from = consolidated_from
        if on_loop_created is not None:
            on_loop_created(loop)
        restore_attention_capture = lambda: None
        if on_attention_packets is not None and hasattr(
            context_builder, "_collect_attention_packets"
        ):
            original_collect_attention = context_builder._collect_attention_packets

            async def _observed_collect_attention_packets(ctx, *, attention_packets):
                packets = await original_collect_attention(
                    ctx, attention_packets=attention_packets
                )
                on_attention_packets(packets)
                return packets

            context_builder._collect_attention_packets = (
                _observed_collect_attention_packets
            )

            def restore_attention_capture() -> None:
                context_builder._collect_attention_packets = original_collect_attention

        if on_prompt_messages is not None:
            original_get_messages = loop._get_messages_async

            async def _observed_get_messages_async():
                messages = await original_get_messages()
                on_prompt_messages(messages)
                return messages

            loop._get_messages_async = _observed_get_messages_async

        reply_parts: list[str] = []

        try:
            async for event in loop.run(
                message,
                persist_user_input=persist_user_input,
                dynamic_context_sections=dynamic_context_sections,
                media=media,
                model_media=model_media,
                attention_packets=attention_packets,
                context_metadata=context_metadata,
                interrupt_event=interrupt_event,
            ):
                if isinstance(event, TextEvent):
                    reply_parts.append(event.token)
                    if on_token is not None:
                        await on_token(event.token)
                elif isinstance(event, ErrorEvent):
                    logger.warning("SubagentRunner error event: {}", event.message)
        except Exception as exc:
            logger.error("SubagentRunner unexpected error: {}", exc)
        finally:
            restore_attention_capture()
            await loop.wait_background_tasks(timeout=2.0)

        return loop.messages, "".join(reply_parts)
