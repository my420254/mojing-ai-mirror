"""Mojing user turn execution.

This module owns the runtime execution path after an ingress has been accepted.
HTTP routes submit work and format delivery only; conversation orchestration
runs on the compiled LangGraph 8-node graph (`Mojing.agent.conversation_graph`).
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any, Callable

from langgraph.errors import NodeCancelledError
from loguru import logger

from simpleclaw.context import AttentionPacket, ContextSection
from simpleclaw.core.messages import AssistantMessage
from simpleclaw.core.timing import elapsed_ms, mark_turn_start
from simpleclaw.runtime.side_effects import SideEffectBuffer
from simpleclaw.runtime.turn_budget import (
    TurnTokenBudget,
    get_current_turn_budget,
    reset_current_turn_budget,
    set_current_turn_budget,
)
from simpleclaw.safety.untrusted import (
    leak_canary_instructions,
    new_leak_canary,
    redact_canary,
    scrub_assistant_canary,
)

from Mojing.agent.conversation_graph import (
    build_conversation_graph,
    create_checkpointer,
    rollback_to_checkpoint,
    snapshot_pre_turn_checkpoint,
)
from Mojing.agent.main.first_token import join_first_token_reply
from Mojing.agent.memory.product_grounding import ProductSentenceGate, load_product_sources
from Mojing.agent.safety.stream_gate import StreamSafetyGate
from Mojing.agent.shared.capabilities import capabilities_from_device_context
from Mojing.api.request_link import (
    RequestLink,
    bind,
    log_main_first_token,
    log_started,
    log_turn_done,
    log_turn_failed,
    log_turn_interrupted,
    reset,
)
from Mojing.api.turn_persistence import (
    _await_task_or_interrupt,
    _cancel_and_join,
    _finalize_hardware_turn,
    _insert_opener_message,
    _resolve_opener_text,
    _restore_loop_snapshot,
)
from Mojing.api.turn_streaming import (
    _HardwareChunkBatcher,
    _extract_card,
    _publish_hardware_dialogue_changed,
    format_user_facing_error,
)
from Mojing.infra.langfuse_client import get_telemetry
from Mojing.infra.llm_obs import drain_turn, observe_turn, open_turn
from Mojing.runtime.post_turn import build_recent_qa_context, enqueue_post_turn_tasks
from Mojing.runtime.turn_facts import collect_turn_facts
from Mojing.storage.image_repo import normalize_image_ref

_DEFAULT_CHECKPOINTER = None
_DEFAULT_GRAPH = None


async def _get_graph_and_checkpointer(c: Any):
    global _DEFAULT_CHECKPOINTER, _DEFAULT_GRAPH
    checkpointer = getattr(c, "langgraph_checkpointer", None)
    if checkpointer is not None:
        graph = getattr(c, "langgraph_conversation_graph", None)
        if graph is None:
            graph = build_conversation_graph(checkpointer=checkpointer)
            c.langgraph_conversation_graph = graph
        return graph, checkpointer
    if _DEFAULT_CHECKPOINTER is None:
        _DEFAULT_CHECKPOINTER, _ = await create_checkpointer()
    if _DEFAULT_GRAPH is None:
        _DEFAULT_GRAPH = build_conversation_graph(checkpointer=_DEFAULT_CHECKPOINTER)
    return _DEFAULT_GRAPH, _DEFAULT_CHECKPOINTER


def _maybe_wrap_prompt_debug(loop: Any, callback: Callable[[list[Any]], None] | None):
    if callback is None:
        return lambda: None
    original = loop._get_messages_async

    async def _debug_get_messages_async():
        messages = await original()
        callback(messages)
        return messages

    loop._get_messages_async = _debug_get_messages_async

    def restore() -> None:
        loop._get_messages_async = original

    return restore


def _maybe_wrap_attention_debug(loop: Any, callback: Callable[[list[AttentionPacket]], None] | None):
    builder = getattr(loop, "context_builder", None)
    if callback is None or builder is None or not hasattr(builder, "_collect_attention_packets"):
        return lambda: None
    original = builder._collect_attention_packets

    async def _debug_collect_attention_packets(ctx, *, attention_packets):
        packets = await original(ctx, attention_packets=attention_packets)
        callback(packets)
        return packets

    builder._collect_attention_packets = _debug_collect_attention_packets

    def restore() -> None:
        builder._collect_attention_packets = original

    return restore


async def _run_turn(
    c,
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text,
    on_done,
    on_error,
    on_first_token_text=None,
    on_first_token_status=None,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
    prompt_surface: str = "app",
    capture_photo_enabled: bool = True,
    report_id: str | None = None,
    origin_session_key: str | None = None,
    ingress_id: str | None = None,
    owner_user_id: str | None = None,
    binding_id: str | None = None,
    authorized_location: dict[str, Any] | None = None,
    on_prompt_messages: Callable[[list[Any]], None] | None = None,
    on_attention_packets: Callable[[list[AttentionPacket]], None] | None = None,
    request_link: RequestLink | None = None,
    on_card: Callable[[dict[str, Any]], str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    interrupt_event: asyncio.Event | None = None,
) -> None:
    turn_budget = get_current_turn_budget()
    budget_token = None
    if turn_budget is None:
        max_turn_tokens = max(16384, int(os.getenv("MOJING_TURN_TOKEN_BUDGET", "131072")))
        turn_budget = TurnTokenBudget(max_tokens=max_turn_tokens)
        budget_token = set_current_turn_budget(turn_budget)

    try:
        media = [normalize_image_ref(ref) for ref in (media or []) if normalize_image_ref(ref)]
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError
        if c.subagent_store is not None and c.subagent_store.find_subagent(session_key) is not None:
            allowed, reason = turn_budget.check_subtask_dispatch("subagent_runner")
            if not allowed:
                await queue.put(on_error(reason))
                await queue.put(None)
                return
            try:
                safety_gate = StreamSafetyGate("")

                async def _on_token(token: str) -> None:
                    for piece in safety_gate.push(token):
                        await queue.put(on_text(piece))

                async def _on_first_token(token: str) -> None:
                    formatter = on_first_token_text or on_text
                    for piece in safety_gate.push(token):
                        await queue.put(formatter(piece))

                async def _on_first_token_status(status: str, **extra) -> None:
                    if on_first_token_status is not None:
                        await queue.put(on_first_token_status(status, **extra))

                first_token_agent = (
                    getattr(c, "first_token_agent", None)
                    if on_first_token_text is not None or on_first_token_status is not None
                    else None
                )

                await c.subagent_store.run_turn(
                    session_key=session_key,
                    tenant_key=tenant_key,
                    message=message,
                    on_token=_on_token,
                    media=media,
                    message_id=message_id,
                    report_id=report_id,
                    origin_session_key=origin_session_key,
                    ingress_id=ingress_id,
                    first_token_agent=first_token_agent,
                    on_first_token=_on_first_token if first_token_agent is not None else None,
                    on_first_token_status=(
                        _on_first_token_status if on_first_token_status is not None else None
                    ),
                )
                tail = safety_gate.finish()
                if tail:
                    await queue.put(on_text(tail))
                await queue.put(on_done())
            except Exception as exc:
                logger.error("SubagentStore.run_turn failed: {}", exc)
                await queue.put(on_error(str(exc)))
            finally:
                await queue.put(None)
            return

        session_lock = c.sessions.get_lock(session_key)
        async with session_lock:
            if interrupt_event is not None and interrupt_event.is_set():
                raise asyncio.CancelledError
            await _run_main_turn(
                c, session_key, tenant_key, message, queue,
                on_text=on_text, on_done=on_done, on_error=on_error,
                on_first_token_text=on_first_token_text,
                on_first_token_status=on_first_token_status,
                media=media, message_id=message_id,
                device_id=device_id, device_code=device_code,
                prompt_surface=prompt_surface,
                capture_photo_enabled=capture_photo_enabled,
                origin_session_key=origin_session_key,
                ingress_id=ingress_id,
                owner_user_id=owner_user_id,
                binding_id=binding_id,
                authorized_location=authorized_location,
                on_prompt_messages=on_prompt_messages,
                on_attention_packets=on_attention_packets,
                request_link=request_link,
                on_card=on_card,
                card_id=card_id,
                option_id=option_id,
                interrupt_event=interrupt_event,
            )
    finally:
        if budget_token is not None:
            reset_current_turn_budget(budget_token)


async def _run_main_turn(
    c,
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text,
    on_done,
    on_error,
    on_first_token_text=None,
    on_first_token_status=None,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
    prompt_surface: str = "app",
    capture_photo_enabled: bool = True,
    origin_session_key: str | None = None,
    ingress_id: str | None = None,
    owner_user_id: str | None = None,
    binding_id: str | None = None,
    authorized_location: dict[str, Any] | None = None,
    on_prompt_messages: Callable[[list[Any]], None] | None = None,
    on_attention_packets: Callable[[list[AttentionPacket]], None] | None = None,
    request_link: RequestLink | None = None,
    on_card: Callable[[dict[str, Any]], str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    interrupt_event: asyncio.Event | None = None,
) -> None:
    link_token = bind(request_link) if request_link is not None else None
    mark_turn_start()
    if request_link is not None:
        log_started()
    media = [normalize_image_ref(ref) for ref in (media or []) if normalize_image_ref(ref)]
    turn_started_ms = int(time.time() * 1000)

    capabilities = capabilities_from_device_context(
        device_id=device_id,
        device_code=device_code,
        prompt_surface=prompt_surface,
        capture_photo_enabled=capture_photo_enabled,
    )
    device_id_text = str(device_id or "").strip()
    device_scoped_history = bool(
        capabilities.device_enabled
        and capabilities.prompt_surface == "device"
        and device_id_text
        and session_key == f"main:{device_id_text}"
    )
    chunk_batcher: _HardwareChunkBatcher | None = None
    if capabilities.device_enabled and capabilities.prompt_surface == "device":
        _chunk_publisher = getattr(c, "hardware_dialogue_mq_publisher", None)
        if _chunk_publisher is not None:
            chunk_batcher = _HardwareChunkBatcher(
                _chunk_publisher,
                user_id=tenant_key,
                session_id=session_key,
                user_text=message,
                device_id=str(device_id or ""),
                message_id=str(message_id or ""),
                ingress_id=str(ingress_id or ""),
                owner_user_id=str(owner_user_id or ""),
                binding_id=str(binding_id or ""),
            )

    session_options: dict[str, Any] = {"capabilities": capabilities}
    if device_scoped_history:
        session_options["device_scoped_history"] = True
    loop = await c.sessions.get_or_create(session_key, tenant_key, **session_options)
    if not device_scoped_history:
        await c.sessions.maybe_compress(session_key, tenant_key)

    messages_snapshot = list(loop.messages)
    history_offset_snapshot = loop.history_offset
    consolidated_from_snapshot = loop.consolidated_from
    if interrupt_event is not None and interrupt_event.is_set():
        log_turn_interrupted("")
        if link_token is not None:
            reset(link_token)
        raise asyncio.CancelledError

    messages_before = loop.absolute_message_count
    logger.info(
        "⏱ ttft session.ready session={} tenant={} +{}ms history_n={}",
        session_key, tenant_key, elapsed_ms(), len(loop.messages),
    )

    restore_prompt_debug = _maybe_wrap_prompt_debug(loop, on_prompt_messages)
    provider_completion_event_ids: list[str] = []

    def _observe_attention_packets(packets: list[AttentionPacket]) -> None:
        if on_attention_packets is not None:
            on_attention_packets(packets)
        for packet in packets:
            source = str(getattr(packet, "source", "") or "")
            if not source.endswith("_state"):
                continue
            metadata = getattr(packet, "metadata", None) or {}
            event_id = str(metadata.get("event_id") or "").strip()
            if event_id and event_id not in provider_completion_event_ids:
                provider_completion_event_ids.append(event_id)

    restore_attention_debug = _maybe_wrap_attention_debug(loop, _observe_attention_packets)

    leak_canary = new_leak_canary()
    dynamic_context_sections = [
        ContextSection(content=leak_canary_instructions(leak_canary), source="leak_canary")
    ]
    attention_packets: list[AttentionPacket] = []
    card_id = str(card_id or "").strip()
    option_id = str(option_id or "").strip()
    if card_id and option_id:
        attention_packets.append(
            AttentionPacket(
                content=(
                    f"用户已确认功能卡选项：card_id={card_id}，option_id={option_id}。"
                    "这是已经确认的界面操作，按该选项继续执行，不要再次询问同一决策。"
                    "如果该选项对应可用的业务工具，必须调用工具完成真实写入后再回复结果；"
                    "不要只复述选项、只显示发送气泡或声称已完成。"
                ),
                source="decision_confirmation",
                priority=900,
                lifetime="one_turn",
                role="system",
                placement="tail",
                metadata={"card_id": card_id, "option_id": option_id},
            )
        )

    turn_trace_id = (request_link.trace_id if request_link is not None else "") or uuid.uuid4().hex
    if request_link is not None and not str(request_link.trace_id or "").strip():
        request_link.trace_id = turn_trace_id

    telemetry = get_telemetry()
    open_turn()

    def _finish(output: str, error: str | None, outcome: str) -> None:
        for gen in drain_turn():
            telemetry.trace_generation(
                langfuse_trace,
                name="llm",
                model=str(gen.get("model") or ""),
                prompt="",
                completion="",
                usage={
                    "input": int(gen.get("input_tokens") or 0),
                    "output": int(gen.get("output_tokens") or 0),
                    "cache_read_input_tokens": int(gen.get("cached_tokens") or 0),
                },
                metadata={
                    "ttft_ms": gen.get("ttft_ms"),
                    "cache_ratio": gen.get("cache_ratio"),
                },
            )
        observe_turn(outcome)
        telemetry.finish_trace(langfuse_trace, output_text=output, error=error)

    langfuse_trace = telemetry.start_trace(
        trace_id=turn_trace_id,
        session_id=session_key,
        user_id=tenant_key,
        input_text=message,
        prompt_surface=capabilities.prompt_surface,
    )

    side_effect_buffer = SideEffectBuffer()
    c.sessions.set_turn_context(
        session_key,
        tenant_key=tenant_key,
        query=message,
        media=media,
        message_id=message_id,
        trace_id=turn_trace_id,
        device_id=device_id,
        device_code=device_code,
        origin_session_key=origin_session_key,
        capture_photo_enabled=capabilities.capture_photo_enabled,
        owner_user_id=owner_user_id,
        binding_id=binding_id,
        side_effect_buffer=side_effect_buffer,
    )

    reply_parts: list[str] = []
    tool_result_events: list[dict] = []
    main_first_token_logged = False
    main_completed = False
    terminal_done_pending = False
    terminal_error_sent = False
    opener_text = ""
    interrupted = False
    is_loadtest_mock = (
        message.startswith("[LOADTEST_MOCK_LLM]")
        or os.getenv("MOJING_LOADTEST_MOCK_LLM") == "1"
    )

    graph, checkpointer = await _get_graph_and_checkpointer(c)
    pre_turn_checkpoint = await snapshot_pre_turn_checkpoint(checkpointer, session_key)

    try:
        product_sources = await load_product_sources(
            question=message,
            messages=loop.messages,
            db=getattr(c, "db", None),
            tenant_key=tenant_key,
        )
        product_gate = ProductSentenceGate(product_sources)
        safety_gate = StreamSafetyGate(leak_canary)

        async def _emit_raw(token: str) -> None:
            nonlocal main_first_token_logged
            if not token:
                return
            if not main_first_token_logged:
                log_main_first_token()
                main_first_token_logged = True
            reply_parts.append(token)
            if chunk_batcher is not None:
                chunk_batcher.feed(token)
            await queue.put(on_text(token))

        async def _emit_checked(token: str) -> None:
            for piece in safety_gate.push(token):
                await _emit_raw(piece)

        async def _on_lane_token(token: str) -> None:
            for piece in product_gate.push(token):
                await _emit_checked(piece)

        async def _flush_product_gate() -> None:
            tail = product_gate.finish()
            if tail:
                await _emit_checked(tail)
            safety_tail = safety_gate.finish()
            if safety_tail:
                await _emit_raw(safety_tail)

        def _mark_simple_done(reply_text: str) -> None:
            nonlocal main_completed, terminal_done_pending
            main_completed = True
            log_turn_done(reply_text)
            terminal_done_pending = True
            telemetry.finish_trace(langfuse_trace, output_text=reply_text)

        def _set_main_completed(val: bool) -> None:
            nonlocal main_completed
            main_completed = val

        def _set_terminal_done_pending(val: bool) -> None:
            nonlocal terminal_done_pending
            terminal_done_pending = val

        def _set_terminal_error_sent(val: bool) -> None:
            nonlocal terminal_error_sent
            terminal_error_sent = val

        turn_ctx = {
            "container": c,
            "loop": loop,
            "media": media,
            "capabilities": capabilities,
            "queue": queue,
            "reply_parts": reply_parts,
            "tool_result_events": tool_result_events,
            "product_gate": product_gate,
            "on_lane_token": _on_lane_token,
            "emit_checked": _emit_checked,
            "flush_product_gate": _flush_product_gate,
            "mark_simple_done": _mark_simple_done,
            "set_main_completed": _set_main_completed,
            "set_terminal_done_pending": _set_terminal_done_pending,
            "set_terminal_error_sent": _set_terminal_error_sent,
            "on_first_token_status": on_first_token_status,
            "on_card": on_card,
            "on_error": on_error,
            "extract_card": _extract_card,
            "format_error": format_user_facing_error,
            "dynamic_context_sections": dynamic_context_sections,
            "attention_packets": attention_packets,
            "message_id": message_id,
            "device_id": device_id,
            "device_code": device_code,
            "origin_session_key": origin_session_key,
            "authorized_location": authorized_location,
            "side_effect_buffer": side_effect_buffer,
            "card_id": card_id,
            "option_id": option_id,
            "interrupt_event": interrupt_event,
            "is_loadtest_mock": is_loadtest_mock,
            "telemetry": telemetry,
            "langfuse_trace": langfuse_trace,
            "finish_cb": _finish,
            "opener_text": opener_text,
            "log_turn_done": log_turn_done,
            "log_turn_failed": log_turn_failed,
        }

        graph_config = {
            "configurable": {
                "thread_id": session_key,
                "turn_ctx": turn_ctx,
            }
        }
        initial_state = {
            "message": message,
            "tenant_key": tenant_key,
            "session_key": session_key,
            "completed": False,
        }
        await graph.ainvoke(initial_state, config=graph_config)

    except (asyncio.CancelledError, NodeCancelledError):
        interrupted = True
        _finish("".join(reply_parts), "CANCELLED", "cancelled")
        log_turn_interrupted(join_first_token_reply(opener_text, "".join(reply_parts)))
        raise asyncio.CancelledError
    except Exception as exc:
        terminal_error_sent = True
        logger.exception("turn_runner Exception: {}", exc)
        log_turn_failed("TURN_ERROR")
        _finish("".join(reply_parts), str(exc), "error")
        await queue.put(on_error(format_user_facing_error(str(exc))))
    finally:
        telemetry.flush()
        if interrupt_event is not None and interrupt_event.is_set():
            if not interrupted:
                log_turn_interrupted(join_first_token_reply(opener_text, "".join(reply_parts)))
            interrupted = True
        restore_attention_debug()
        restore_prompt_debug()
        main_reply = "".join(reply_parts)
        if interrupted:
            _restore_loop_snapshot(
                loop,
                messages_snapshot,
                history_offset_snapshot,
                consolidated_from_snapshot,
            )
            await rollback_to_checkpoint(checkpointer, session_key, pre_turn_checkpoint)
            if chunk_batcher is not None:
                chunk_batcher.abort()
            await side_effect_buffer.abort_all()
        else:
            if not main_completed and main_reply:
                loop.messages.append(AssistantMessage(main_reply))
            content_leaked = scrub_assistant_canary(loop.messages, leak_canary)
            main_reply, reply_leaked = redact_canary(main_reply, leak_canary)
            if content_leaked or reply_leaked:
                logger.warning("leak canary appeared in model output session={}", session_key)
            turn_saved = await _finalize_hardware_turn(
                c,
                chunk_batcher=chunk_batcher,
                session_key=session_key,
                tenant_key=tenant_key,
                messages_before=messages_before,
                capabilities=capabilities,
                device_id=str(device_id or ""),
                device_code=str(device_code or ""),
                message_id=str(message_id or ""),
                ingress_id=str(ingress_id or ""),
                owner_user_id=str(owner_user_id or ""),
                binding_id=str(binding_id or ""),
            )
            await side_effect_buffer.commit_all()

            visible_reply = join_first_token_reply(opener_text, main_reply)
            if (
                turn_saved
                and main_reply.strip()
                and provider_completion_event_ids
                and getattr(c, "completion_event_repo", None) is not None
            ):
                for event_id in provider_completion_event_ids:
                    try:
                        await c.completion_event_repo.mark_consumed_by_provider(event_id=event_id)
                    except Exception as exc:
                        logger.warning(
                            "completion event provider consume failed: event_id={} err={}",
                            event_id,
                            exc,
                        )

            if visible_reply and c.runtime is not None and not is_loadtest_mock:
                recent_messages = loop.messages_since_absolute(messages_before)
                prior_messages_end = loop.local_index_for_absolute(messages_before)
                recent_qa = build_recent_qa_context(loop.messages[:prior_messages_end])
                turn_facts = await collect_turn_facts(
                    c,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    since_ms=turn_started_ms,
                    messages=recent_messages,
                    tool_result_events=tool_result_events,
                )
                await enqueue_post_turn_tasks(
                    c,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    user_message=message,
                    assistant_reply=visible_reply,
                    first_token_reply=opener_text,
                    main_assistant_reply=main_reply,
                    media=media,
                    recent_qa=recent_qa,
                    **turn_facts,
                )

            if terminal_done_pending and not terminal_error_sent:
                await queue.put(on_done())
            await queue.put(None)
        if link_token is not None:
            reset(link_token)
            link_token = None
