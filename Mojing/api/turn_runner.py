"""Mojing user turn execution.

This module owns the runtime execution path after an ingress has been accepted.
HTTP routes should submit work and format delivery only; they should not own
ReactLoop orchestration.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any, Callable

from loguru import logger

from simpleclaw.context import AttentionPacket, ContextSection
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
from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from Mojing.agent.memory.product_grounding import ProductSentenceGate, load_product_sources
from Mojing.agent.memory.product_recall import resolve_past_product_reply
from Mojing.agent.safety.stream_gate import StreamSafetyGate
from simpleclaw.core.messages import AssistantMessage, UserMessage
from simpleclaw.core.loop import _build_user_content
from simpleclaw.core.timing import elapsed_ms, mark_turn_start
from simpleclaw.runtime.side_effects import SideEffectBuffer

from Mojing.agent.shared.capabilities import capabilities_from_device_context
from Mojing.agent.router import RouteLane, classify_turn_intent
from Mojing.agent.main.first_token import (
    build_first_token_continuation_instruction,
    build_first_token_context_message,
    build_first_token_user_message,
    join_first_token_reply,
)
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
from Mojing.runtime.post_turn import build_recent_qa_context, enqueue_post_turn_tasks
from Mojing.runtime.turn_facts import collect_turn_facts
from Mojing.storage.image_repo import normalize_image_ref
from Mojing.delivery.cards import normalize_card
from Mojing.infra.langfuse_client import get_telemetry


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
                        _on_first_token_status
                        if on_first_token_status is not None
                        else None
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
    leak_canary = ""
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
    session_options = {"capabilities": capabilities}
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
    messages_before_local = len(loop.messages)
    logger.info(
        "⏱ ttft session.ready session={} tenant={} +{}ms history_n={}",
        session_key, tenant_key, elapsed_ms(), messages_before_local,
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
        ContextSection(
            content=leak_canary_instructions(leak_canary),
            source="leak_canary",
        )
    ]
    attention_packets = []
    card_id = str(card_id or "").strip()
    option_id = str(option_id or "").strip()
    if card_id and option_id:
        attention_packets.append(AttentionPacket(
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
        ))

    # 4-Lane 语义意图路由分类判定
    last_assistant_reply: str | None = None
    for msg in reversed(loop.messages):
        if isinstance(msg, AssistantMessage) and msg.content:
            last_assistant_reply = msg.content
            break

    lane = classify_turn_intent(
        message,
        media=media,
        last_assistant_reply=last_assistant_reply,
    )
    if card_id or option_id:
        lane = RouteLane.HARD

    logger.info(
        "🧭 route.decision session={} tenant={} lane={} +{}ms",
        session_key, tenant_key, lane.value, elapsed_ms(),
    )

    turn_trace_id = (request_link.trace_id if request_link is not None else "") or uuid.uuid4().hex
    if request_link is not None and not str(request_link.trace_id or "").strip():
        request_link.trace_id = turn_trace_id
    telemetry = get_telemetry()
    from Mojing.infra.llm_obs import drain_turn, observe_tool, observe_turn, open_turn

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
        tags=[lane.value],
    )
    telemetry.trace_router_span(langfuse_trace, lane=lane.value, duration_ms=elapsed_ms())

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
    )

    reply_parts: list[str] = []
    tool_result_events: list[dict] = []
    main_first_token_logged = False
    main_completed = False
    terminal_done_pending = False
    terminal_error_sent = False
    opener_text = ""
    main_separator_pending = False
    side_effect_buffer = SideEffectBuffer()
    interrupted = False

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

        async def _flush_safety_gate() -> None:
            tail = safety_gate.finish()
            if tail:
                await _emit_raw(tail)

        async def _on_lane_token(token: str) -> None:
            for piece in product_gate.push(token):
                await _emit_checked(piece)

        async def _flush_product_gate() -> None:
            tail = product_gate.finish()
            if tail:
                await _emit_checked(tail)
            await _flush_safety_gate()

        def _finish_simple_turn(reply_text: str, *, append_messages: bool = True) -> None:
            nonlocal main_completed, terminal_done_pending
            if append_messages:
                loop.messages.append(UserMessage(_build_user_content(message, media)))
                loop.messages.append(AssistantMessage(reply_text))
            main_completed = True
            log_turn_done(reply_text)
            terminal_done_pending = True
            telemetry.finish_trace(langfuse_trace, output_text=reply_text)

        is_loadtest_mock = message.startswith("[LOADTEST_MOCK_LLM]") or os.getenv("MOJING_LOADTEST_MOCK_LLM") == "1"
        recalled_reply = None
        if not is_loadtest_mock:
            recalled_reply = await resolve_past_product_reply(
                question=message,
                messages=loop.messages,
                db=getattr(c, "db", None),
                tenant_key=tenant_key,
            )

        # 0. 零 Token 成本压测回放通道 (LOADTEST_MOCK_LLM): 走全套网关/调度/PG账本/SSE流，仅跳过外部云端大模型计费调用
        if is_loadtest_mock:
            mock_tokens = [
                "已收到您的护肤咨询，",
                f"当前会话上下文消息数为 {len(loop.messages)}，",
                "正在结合您的肤质档案与护肤柜成分进行比对，",
                "建议晚间做好温和保湿修护。",
            ]
            for tok in mock_tokens:
                if interrupt_event is not None and interrupt_event.is_set():
                    raise asyncio.CancelledError
                await asyncio.sleep(0.004)
                await _on_lane_token(tok)
            await _flush_product_gate()
            _finish_simple_turn("".join(reply_parts))

        elif recalled_reply is not None:
            await _on_lane_token(recalled_reply)
            await _flush_product_gate()
            _finish_simple_turn("".join(reply_parts))

        # 1. 闲聊路 (CHAT): 寒暄/在吗/你好 -> Mini 模型直答，不带工具，无 1.7w token
        elif lane == RouteLane.CHAT and getattr(c, "first_token_agent", None) is not None:
            if on_first_token_status is not None:
                await queue.put(on_first_token_status(
                    "started",
                    model=c.first_token_agent.config.model,
                    timeout_ms=int(c.first_token_agent.timeout_s * 1000),
                ))

            chat_reply = await c.first_token_agent.generate_stream(
                tenant_key=tenant_key,
                session_key=session_key,
                user_message=message,
                history=loop.messages,
                consolidated_from=loop.consolidated_from,
                history_offset=loop.history_offset,
                prompt_surface=capabilities.prompt_surface,
                on_token=_on_lane_token,
            )
            await _flush_product_gate()
            final_text = "".join(reply_parts)
            if not final_text:
                final_text = "我在，请问有什么可以帮您？"
                await _on_lane_token(final_text)

            if on_first_token_status is not None:
                await queue.put(on_first_token_status("done", chars=len(final_text)))

            _finish_simple_turn(final_text)

        # 2. 简单·知识路 (KNOWLEDGE): 护肤问答 -> Lite 模型，短前缀，无工具
        elif lane == RouteLane.KNOWLEDGE and getattr(c, "simple_knowledge_runner", None) is not None:
            knowledge_reply, needs_esc = await c.simple_knowledge_runner.run(
                message,
                history=loop.messages,
                tenant_key=tenant_key,
                session_key=session_key,
                on_token=_on_lane_token,
                interrupt_event=interrupt_event,
            )
            if not needs_esc:
                await _flush_product_gate()
                final_text = "".join(reply_parts)
                if not final_text and knowledge_reply:
                    await _on_lane_token(knowledge_reply)
                    await _flush_product_gate()
                    final_text = "".join(reply_parts)
                _finish_simple_turn(final_text)
            else:
                logger.warning("🚦 knowledge lane escalated to hard lane")
                lane = RouteLane.HARD
                reply_parts.clear()

        # 3. 简单·动作路 (ACTION): 控灯/音量 -> Lite 模型，精简2工具，禁止拍照
        elif lane == RouteLane.ACTION and getattr(c, "simple_action_runner", None) is not None:
            action_reply, needs_esc = await c.simple_action_runner.run(
                message,
                source_loop=loop,
                tenant_key=tenant_key,
                session_key=session_key,
                on_text=_on_lane_token,
                interrupt_event=interrupt_event,
            )
            if not needs_esc:
                await _flush_product_gate()
                _finish_simple_turn("".join(reply_parts) or action_reply, append_messages=False)
            else:
                logger.warning("🚦 action lane escalated to hard lane")
                lane = RouteLane.HARD
                reply_parts.clear()

        # 4. 困难路 (HARD): 看照片/查柜/查天气/长流程 -> Pro 主模型，全量工具
        if not main_completed:
            # 落地规范：一轮只唤醒一个模型，困难路主 Agent 在 T=0 立刻启动，彻底移除对开场白的串行等待阻塞
            if on_first_token_status is not None:
                await queue.put(on_first_token_status("disabled"))

            async for event in loop.run(
                message,
                persist_user_input=True,
                dynamic_context_sections=dynamic_context_sections,
                media=media,
                attention_packets=attention_packets,
                context_metadata={
                    "tenant_key": tenant_key,
                    "session_key": session_key,
                    "message_id": message_id,
                    "device_id": device_id,
                    "device_code": device_code,
                    "device_enabled": capabilities.device_enabled,
                    "capture_photo_enabled": capabilities.capture_photo_enabled,
                    "prompt_surface": capabilities.prompt_surface,
                    "origin_session_key": origin_session_key,
                    "entrypoint": "chat",
                    "image_just_uploaded": bool(media),
                    "media": media or [],
                    "authorized_location": authorized_location,
                    "side_effect_buffer": side_effect_buffer,
                    "decision": (
                        {"card_id": card_id, "option_id": option_id}
                        if card_id and option_id
                        else None
                    ),
                },
                interrupt_event=interrupt_event,
            ):
                if isinstance(event, TextEvent):
                    for piece in product_gate.push(event.token):
                        await _emit_checked(piece)
                elif isinstance(event, ToolResultEvent):
                    product_gate.add_source(str(event.result or ""))
                    tool_result_events.append({
                        "tool_name": event.tool_name,
                        "result": event.result,
                        "source": "react_loop_event",
                    })
                    telemetry.trace_tool_call(
                        langfuse_trace,
                        tool_name=event.tool_name,
                        arguments=None,
                        result=event.result,
                    )
                    observe_tool(event.tool_name)
                    card_payload = _extract_card(event.result)
                    if card_payload is not None and on_card is not None:
                        await queue.put(on_card(card_payload))
                elif isinstance(event, DoneEvent):
                    await _flush_product_gate()
                    main_completed = True
                    telemetry_done = join_first_token_reply(opener_text, "".join(reply_parts))
                    log_turn_done(telemetry_done)
                    terminal_done_pending = True
                    _finish(telemetry_done, None, "ok")
                elif isinstance(event, ErrorEvent):
                    terminal_error_sent = True
                    logger.error("turn_runner ErrorEvent: {}", event.message)
                    log_turn_failed("TURN_ERROR")
                    _finish("".join(reply_parts), event.message, "error")
                    user_facing_error = event.message
                    if any(kw in user_facing_error for kw in ("InvalidParameter", "Error while downloading", "dial tcp", "dimensions are too small")):
                        user_facing_error = "抱歉，您上传的图片无法解析或尺寸过小，请尝试重新上传清晰的面部照片~"
                    elif any(kw in user_facing_error for kw in ("BadRequestError", "400")):
                        user_facing_error = "抱歉，当前对话服务遇到了问题，请稍后重试~"
                    await queue.put(on_error(user_facing_error))
    except asyncio.CancelledError:
        interrupted = True
        _finish("".join(reply_parts), "CANCELLED", "cancelled")
        log_turn_interrupted(join_first_token_reply(opener_text, "".join(reply_parts)))
        raise
    except Exception as exc:
        terminal_error_sent = True
        logger.exception("turn_runner Exception: {}", exc)
        log_turn_failed("TURN_ERROR")
        _finish("".join(reply_parts), str(exc), "error")
        user_facing_error = str(exc)
        if "InvalidParameter" in user_facing_error or "Error while downloading" in user_facing_error or "dial tcp" in user_facing_error:
            user_facing_error = "抱歉，您上传的图片无法解析或网络连接超时，请尝试重新上传清晰的面部照片~"
        elif "BadRequestError" in user_facing_error or "400" in user_facing_error:
            user_facing_error = "抱歉，当前对话服务遇到了问题，请稍后重试~"
        await queue.put(on_error(user_facing_error))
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
            if chunk_batcher is not None:
                chunk_batcher.abort()
            await side_effect_buffer.abort_all()
        else:
            if not main_completed and main_reply:
                loop.messages.append(AssistantMessage(main_reply))
            content_leaked = scrub_assistant_canary(loop.messages, leak_canary)
            main_reply, reply_leaked = redact_canary(main_reply, leak_canary)
            if content_leaked or reply_leaked:
                logger.warning(
                    "leak canary appeared in model output session={}",
                    session_key,
                )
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
                        logger.warning("completion event provider consume failed: event_id={} err={}", event_id, exc)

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


def _extract_card(result: Any) -> dict[str, Any] | None:
    """Extract a validated card from a structured tool result.

    Tool results remain model-visible JSON.  Only the validated ``card``
    member is projected as a separate SSE event for the mini-program.
    """
    if not isinstance(result, str):
        return None
    try:
        payload = json.loads(result)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("card"), dict):
        return None
    try:
        return normalize_card(payload["card"], required=True)
    except ValueError as exc:
        logger.warning("ignoring invalid tool result card: {}", exc)
        return None


async def _publish_hardware_dialogue_changed(c: Any, **fields: str) -> None:
    publisher = getattr(c, "hardware_dialogue_mq_publisher", None)
    if publisher is None:
        return
    try:
        await asyncio.to_thread(
            publisher.publish_changed,
            **fields,
            trace_id=fields.get("ingress_id") or fields.get("message_id") or "",
        )
    except Exception as exc:
        # The device turn is already durable. A notification failure must not
        # roll back the conversation or hide the successful hardware reply.
        logger.warning(
            "hardware dialogue Kafka notification failed: user={} session={} err={}",
            fields.get("user_id", ""),
            fields.get("session_id", ""),
            exc,
        )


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
    """Persist a turn before telling realtime clients that the stream is final.

    ``messages.chunk(final=true)`` makes the mini-program replace its temporary
    bubbles with authoritative history. Emitting it before ``save_turn`` opens
    a race where that history is still stale and the visible bubbles disappear.
    The changed event remains success-only because it promises durable data.
    """

    turn_saved = False
    try:
        turn_saved = bool(await asyncio.shield(
            c.sessions.save_turn(
                session_key,
                tenant_key,
                messages_before,
                owner_user_id=owner_user_id or None,
                binding_id=binding_id or None,
            )
        ))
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
        # A final event is always explicit about durability. New clients retain
        # temporary bubbles when persisted=false instead of replacing them with
        # stale history. The final chunk also carries any buffered tail text.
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


class _HardwareChunkBatcher:
    """Batch incremental device-turn text into hardware_dialogue.chunk events.

    The publisher is a non-blocking Kafka producer, so feeding happens inline
    in the async loop. A chunk is flushed when the buffer reaches max_chars or
    the interval elapses, whichever comes first; final=True ends the stream.
    """

    def __init__(
        self,
        publisher: Any,
        *,
        user_id: str,
        session_id: str,
        user_text: str = "",
        device_id: str = "",
        message_id: str = "",
        ingress_id: str = "",
        owner_user_id: str = "",
        binding_id: str = "",
        interval_s: float = 0.08,
        max_chars: int = 60,
    ) -> None:
        self._publisher = publisher
        self._fields = {
            "user_id": user_id,
            "session_id": session_id,
            "device_id": device_id,
            "message_id": message_id,
            "ingress_id": ingress_id,
            "trace_id": ingress_id or message_id or "",
            "owner_user_id": owner_user_id,
            "binding_id": binding_id,
        }
        self._user_text = str(user_text or "")
        self._buf: list[str] = []
        self._last_flush = time.monotonic()
        self._interval_s = interval_s
        self._max_chars = max_chars
        self._seq = 0
        self._started = False

    def feed(self, token: str) -> None:
        if not token:
            return
        self._buf.append(token)
        joined_len = sum(len(t) for t in self._buf)
        now = time.monotonic()
        if joined_len >= self._max_chars or (now - self._last_flush) >= self._interval_s:
            self.flush(final=False)

    def abort(self) -> None:
        """End an interrupted hardware stream without publishing its stale tail."""
        self._buf = []
        self.flush(final=True, persisted=False)

    def flush(self, *, final: bool, persisted: bool | None = None) -> None:
        text = "".join(self._buf)
        self._buf = []
        self._last_flush = time.monotonic()
        if not text and not final:
            return
        self._seq += 1
        fields = {
            **self._fields,
            "text": text,
            "final": final,
            "seq": self._seq,
        }
        if persisted is not None:
            fields["persisted"] = bool(persisted)
        if not self._started:
            fields["user_text"] = self._user_text
            self._started = True
        try:
            self._publisher.publish_chunk(**fields)
        except Exception as exc:
            logger.warning(
                "hardware dialogue chunk publish failed: session={} err={}",
                self._fields.get("session_id", ""),
                exc,
            )


def _maybe_wrap_prompt_debug(loop, callback):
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


def _maybe_wrap_attention_debug(loop, callback):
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


async def _resolve_opener_text(
    opener_task: asyncio.Task | None,
    c,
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
        logger.info("first_token opener started before timeout; waiting for completion after {}s", timeout_s)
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


def _insert_opener_message(loop, messages_before: int, opener_text: str) -> None:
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
