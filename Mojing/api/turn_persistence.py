"""Turn persistence, rollback snapshot helpers, and legacy opener helpers."""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from simpleclaw.core.messages import AssistantMessage, UserMessage
from Mojing.api.turn_streaming import _publish_hardware_dialogue_changed


def _restore_loop_snapshot(
    loop: Any,
    messages: list[Any],
    history_offset: int,
    consolidated_from: int,
) -> None:
    """Remove every in-memory mutation made by an interrupted turn."""
    loop.messages = list(messages)
    loop.history_offset = history_offset
    loop.consolidated_from = consolidated_from


async def _finalize_hardware_turn(
    c: Any,
    *,
    chunk_batcher: Any | None,
    session_key: str,
    tenant_key: str,
    messages_before: int,
    capabilities: Any,
    device_id: str = "",
    device_code: str = "",
    message_id: str = "",
    ingress_id: str = "",
    owner_user_id: str = "",
    binding_id: str = "",
) -> bool:
    """Persist a turn before telling realtime clients that the stream is final."""
    turn_saved = False
    try:
        turn_saved = bool(
            await asyncio.shield(
                c.sessions.save_turn(
                    session_key,
                    tenant_key,
                    messages_before,
                    owner_user_id=owner_user_id or None,
                    binding_id=binding_id or None,
                )
            )
        )
        if not turn_saved:
            logger.warning(
                "save_turn verification failed: tenant={} session={} messages_before={}",
                tenant_key,
                session_key,
                messages_before,
            )
    except Exception as e:
        logger.warning("save_turn 失败：{}", e)

    if chunk_batcher is not None:
        chunk_batcher.flush(final=True, persisted=turn_saved)
    if turn_saved and capabilities.device_enabled and capabilities.prompt_surface == "device":
        await _publish_hardware_dialogue_changed(
            c,
            user_id=tenant_key,
            session_id=session_key,
            device_id=device_id,
            device_code=device_code,
            message_id=message_id,
            ingress_id=ingress_id,
            owner_user_id=owner_user_id,
            binding_id=binding_id,
        )
    return turn_saved


async def _resolve_opener_text(
    opener_task: asyncio.Task | None,
    c: Any,
    opener_buffer: list[str],
    *,
    interrupt_event: asyncio.Event | None = None,
) -> tuple[str, str, str]:
    if opener_task is None:
        return "", "disabled", ""
    timeout_s = c.first_token_agent.timeout_s
    try:
        result = await _await_task_or_interrupt(
            opener_task,
            interrupt_event,
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        buffered_text = "".join(opener_buffer).strip()
        if not buffered_text:
            await _cancel_and_join(opener_task)
            logger.info("first_token opener timeout before first delta after {}s", timeout_s)
            return "", "timeout", f"timeout after {timeout_s}s"
        logger.info(
            "first_token opener started before timeout; waiting for completion after {}s",
            timeout_s,
        )
        try:
            result = await _await_task_or_interrupt(
                opener_task,
                interrupt_event,
                timeout=None,
            )
        except Exception as exc:
            logger.warning("first_token opener failed after partial output: {}", exc)
            return buffered_text, "failed_after_partial", str(exc)
        text = str(getattr(result, "text", "") or "").strip() if result is not None else buffered_text
        return text or buffered_text, "done_after_timeout", f"first delta arrived before {timeout_s}s"
    except Exception as exc:
        logger.warning("first_token opener failed: {}", exc)
        return "".join(opener_buffer).strip(), "failed", str(exc)
    text = str(getattr(result, "text", "") or "").strip() if result is not None else ""
    return text, "done" if text else "empty", ""


async def _await_task_or_interrupt(
    task: asyncio.Task,
    interrupt_event: asyncio.Event | None,
    *,
    timeout: float | None,
) -> Any:
    """Wait for one generation task without cancelling its parent turn."""
    if interrupt_event is None:
        if timeout is None:
            return await task
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    if interrupt_event.is_set():
        await _cancel_and_join(task)
        raise asyncio.CancelledError

    interrupt_waiter = asyncio.create_task(interrupt_event.wait())
    try:
        done, _ = await asyncio.wait(
            {task, interrupt_waiter},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if interrupt_waiter in done and interrupt_event.is_set():
            await _cancel_and_join(task)
            raise asyncio.CancelledError
        if task in done:
            return task.result()
        raise asyncio.TimeoutError
    finally:
        if not interrupt_waiter.done():
            interrupt_waiter.cancel()
        await asyncio.gather(interrupt_waiter, return_exceptions=True)


async def _cancel_and_join(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _insert_opener_message(loop: Any, messages_before: int, opener_text: str) -> None:
    """Persist the user-visible opener as part of the business transcript."""
    if not opener_text.strip():
        return
    if len(loop.messages) <= messages_before:
        return
    if not isinstance(loop.messages[messages_before], UserMessage):
        return
    insert_at = min(messages_before + 1, len(loop.messages))
    if insert_at < len(loop.messages):
        existing = loop.messages[insert_at]
        if isinstance(existing, AssistantMessage) and existing.content == opener_text:
            return
    loop.messages.insert(insert_at, AssistantMessage(opener_text))
