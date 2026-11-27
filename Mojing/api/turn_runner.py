"""Mojing 用户回合核心执行引擎入口。

本模块负责承载入口请求被受理后的真正运行时编排路径；HTTP 路由层仅做鉴权入队与格式封装，
实际的意图预路由与多步对话循环均由自研预路由器及 ''MojingSessionLoop''(''Mojing.agent.turn_orchestrator'')驱动。
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import Callable
from typing import Any

from loguru import logger

from Mojing.agent.shared.capabilities import capabilities_from_device_context
from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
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
    _finalize_hardware_turn,
    _restore_loop_snapshot,
)
from Mojing.api.turn_streaming import (
    _extract_card,
    _HardwareChunkBatcher,
    format_user_facing_error,
)
from Mojing.context.types import AttentionPacket, ContextSection
from Mojing.infra.langfuse_client import get_telemetry
from Mojing.infra.llm_obs import (
    close_turn,
    drain_turn,
    drain_turn_spans,
    observe_turn,
    open_turn,
    record_turn_span,
)
from Mojing.llm.messages import AssistantMessage, UserMessage
from Mojing.runtime.post_turn import build_recent_qa_context, enqueue_post_turn_tasks
from Mojing.runtime.side_effects import SideEffectBuffer
from Mojing.runtime.timing import elapsed_ms, mark_turn_start, reset_turn_start
from Mojing.runtime.turn_budget import (
    TurnTokenBudget,
    get_current_turn_budget,
    reset_current_turn_budget,
    set_current_turn_budget,
)
from Mojing.runtime.turn_facts import collect_turn_facts
from Mojing.safety.stream_gate import StreamSafetyGate
from Mojing.safety.untrusted import (
    leak_canary_instructions,
    new_leak_canary,
    redact_canary,
    scrub_assistant_canary,
)
from Mojing.storage.image_repo import normalize_image_ref
from Mojing.subagent.cabinet_hitl import (
    CABINET_HITL_APPROVE_OPTIONS,
    find_latest_pending_cabinet_hitl,
    is_cabinet_hitl_card_decision,
    parse_device_cabinet_hitl_decision,
    resolve_cabinet_hitl_action,
)

_PENDING_TELEMETRY_TASKS: set[asyncio.Task[Any]] = set()


def _schedule_telemetry_thread(fn: Callable[[], None]) -> None:
    """将阻塞的 Langfuse 同步 HTTP 上报/Flush 移出事件循环线程，避免拖慢用户 SSE 响应。"""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        fn()
        return

    task = running_loop.create_task(asyncio.to_thread(fn))
    _PENDING_TELEMETRY_TASKS.add(task)
    task.add_done_callback(_PENDING_TELEMETRY_TASKS.discard)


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


def _maybe_wrap_attention_debug(
    loop: Any, callback: Callable[[list[AttentionPacket]], None] | None
):
    builder = getattr(loop, "context_builder", None)
    builder = getattr(builder, "_builder", None) or builder
    if (
        callback is None
        or builder is None
        or not hasattr(builder, "_collect_attention_packets")
    ):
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
        max_turn_tokens = max(
            16384, int(os.getenv("MOJING_TURN_TOKEN_BUDGET", "24576"))
        )
        turn_budget = TurnTokenBudget(max_tokens=max_turn_tokens)
        budget_token = set_current_turn_budget(turn_budget)

    try:
        media = [
            normalize_image_ref(ref)
            for ref in (media or [])
            if normalize_image_ref(ref)
        ]
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError
        if (
            c.subagent_store is not None
            and c.subagent_store.find_subagent(session_key) is not None
        ):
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
        redis_client = getattr(c, "redis_client", None)
        dist_lock_key = f"mojing:session_lock:{session_key}"
        dist_lock_val = uuid.uuid4().hex
        dist_acquired = False
        if redis_client is None or not hasattr(redis_client, "set"):
            logger.warning(
                "session lock unavailable (redis unconfigured): session={}", session_key
            )
            await queue.put(on_error("会话并发锁不可用（Redis 未配置），请稍后再试。"))
            await queue.put(None)
            return
        for _ in range(60):
            if interrupt_event is not None and interrupt_event.is_set():
                raise asyncio.CancelledError
            try:
                ok = await redis_client.set(
                    dist_lock_key, dist_lock_val, nx=True, ex=90
                )
                if ok:
                    dist_acquired = True
                    break
            except Exception as exc:
                logger.warning(
                    "session lock unavailable (redis error): session={} err={}",
                    session_key,
                    exc,
                )
                await queue.put(
                    on_error("会话并发锁不可用（Redis 异常），请稍后再试。")
                )
                await queue.put(None)
                return
            await asyncio.sleep(0.25)
        if not dist_acquired:
            logger.warning("session lock busy timeout: session={}", session_key)
            await queue.put(on_error("当前会话正在处理上一条消息，请稍后再试。"))
            await queue.put(None)
            return
        try:
            async with session_lock:
                if interrupt_event is not None and interrupt_event.is_set():
                    raise asyncio.CancelledError
                await _run_main_turn(
                    c,
                    session_key,
                    tenant_key,
                    message,
                    queue,
                    on_text=on_text,
                    on_done=on_done,
                    on_error=on_error,
                    on_first_token_text=on_first_token_text,
                    on_first_token_status=on_first_token_status,
                    media=media,
                    message_id=message_id,
                    device_id=device_id,
                    device_code=device_code,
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
            if dist_acquired and redis_client is not None:
                try:
                    await redis_client.eval(
                        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                        1,
                        dist_lock_key,
                        dist_lock_val,
                    )
                except Exception as exc:
                    logger.warning(
                        "session dist lock release failed session={} err={}",
                        session_key,
                        exc,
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
    timing_token = mark_turn_start()
    obs_tokens = open_turn()
    try:
        await _run_main_turn_inner(
            c,
            session_key,
            tenant_key,
            message,
            queue,
            on_text=on_text,
            on_done=on_done,
            on_error=on_error,
            on_first_token_text=on_first_token_text,
            on_first_token_status=on_first_token_status,
            media=media,
            message_id=message_id,
            device_id=device_id,
            device_code=device_code,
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
        close_turn(obs_tokens)
        reset_turn_start(timing_token)
        if link_token is not None:
            reset(link_token)


async def _run_main_turn_inner(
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
    if request_link is not None:
        log_started()
    media = [
        normalize_image_ref(ref) for ref in (media or []) if normalize_image_ref(ref)
    ]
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
        raise asyncio.CancelledError

    messages_before = loop.absolute_message_count
    logger.info(
        "⏱ ttft session.ready session={} tenant={} +{}ms history_n={}",
        session_key,
        tenant_key,
        elapsed_ms(),
        len(loop.messages),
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

    restore_attention_debug = _maybe_wrap_attention_debug(
        loop, _observe_attention_packets
    )

    leak_canary = new_leak_canary()
    dynamic_context_sections = [
        ContextSection(
            content=leak_canary_instructions(leak_canary), source="leak_canary"
        )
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

    turn_trace_id = (
        request_link.trace_id if request_link is not None else ""
    ) or uuid.uuid4().hex
    if request_link is not None and not str(request_link.trace_id or "").strip():
        request_link.trace_id = turn_trace_id

    from Mojing.infra.ab_experiment import (
        evaluate_experiments,
        is_user_correction_message,
        resolve_prompt_label,
    )
    from Mojing.infra.llm_obs import (
        drain_turn_tool_stats,
        observe_ab_exposure,
        observe_ab_outcome,
        observe_ab_tool_event,
        observe_ab_ttft,
        observe_rag,
    )
    from Mojing.rag.skinvault_retriever import (
        SkinVaultRetriever,
        format_rag_context,
        should_pre_retrieve,
    )

    ab_variants = evaluate_experiments(tenant_key=tenant_key)
    user_corrected = is_user_correction_message(message)
    for exp_name, var_name in ab_variants.items():
        observe_ab_exposure(exp_name, var_name)
        if user_corrected:
            observe_ab_tool_event(exp_name, var_name, "user_correction")

    from Mojing.infra.pii_redactor import redact_for_observability

    telemetry = get_telemetry()
    langfuse_trace = telemetry.start_trace(
        trace_id=turn_trace_id,
        session_id=session_key,
        user_id=tenant_key,
        input_text=redact_for_observability(message),
        prompt_surface=capabilities.prompt_surface,
        metadata={"ab_variants": ab_variants},
    )
    turn_obs_meta: dict[str, Any] = {
        "selected_lane": None,
        "factuality_guardrail_passed": True,
        "router_escalated": False,
        "rag_pre_retrieve_chunks": 0,
        "rag_tool_hits": 0,
    }

    dynamic_context_sections = list(dynamic_context_sections)
    if (
        ab_variants.get("skinvault_rag_v1") == "treatment"
        and getattr(c, "db", None) is not None
        and should_pre_retrieve(message)
    ):
        t_rag = time.monotonic()
        t_rag_start_ns = time.time_ns()
        try:
            rag_chunks = await SkinVaultRetriever(c.db).search(message, top_k=3)
            turn_obs_meta["rag_pre_retrieve_chunks"] = len(rag_chunks)
            observe_rag(len(rag_chunks), time.monotonic() - t_rag)
            record_turn_span(
                name="retriever:skinvault_rag",
                as_type="retriever",
                start_time_ns=t_rag_start_ns,
                end_time_ns=time.time_ns(),
                input_data={"query": message[:300], "top_k": 3},
                output_data={"chunk_count": len(rag_chunks)},
                metadata={"ab_variant": ab_variants.get("skinvault_rag_v1")},
            )
            rag_text = format_rag_context(rag_chunks)
            if rag_text:
                dynamic_context_sections.append(rag_text)
        except Exception as exc:
            observe_rag(0, time.monotonic() - t_rag, error=True)
            record_turn_span(
                name="retriever:skinvault_rag",
                as_type="retriever",
                start_time_ns=t_rag_start_ns,
                end_time_ns=time.time_ns(),
                input_data={"query": message[:300], "top_k": 3},
                output_data={"chunk_count": 0, "error": str(exc)[:200]},
                metadata={"ab_variant": ab_variants.get("skinvault_rag_v1")},
                level="WARNING",
            )
            logger.warning("SkinVault RAG pre-retrieve skipped: {}", exc)

    def _finish(output: str, error: str | None, outcome: str) -> None:
        generations = list(drain_turn())
        turn_spans = list(drain_turn_spans())
        tool_stats = dict(drain_turn_tool_stats())
        selected_lane = turn_obs_meta.get("selected_lane")
        fact_passed = bool(turn_obs_meta.get("factuality_guardrail_passed", True))
        router_escalated = bool(turn_obs_meta.get("router_escalated", False))
        rag_hits = int(turn_obs_meta.get("rag_pre_retrieve_chunks") or 0) + int(
            turn_obs_meta.get("rag_tool_hits") or 0
        )
        tool_events_snapshot = list(tool_result_events)
        first_ttft_ms = next(
            (g.get("ttft_ms") for g in generations if g.get("ttft_ms") is not None),
            None,
        )
        prompt_name = "mojing.main_advisor"
        prompt_label = resolve_prompt_label(ab_variants)

        token_ledger = getattr(c, "token_ledger", None)
        if token_ledger is not None and generations:

            async def _persist_turn_tokens(gens: list[dict[str, Any]]) -> None:
                for gen in gens:
                    try:
                        await token_ledger.record(
                            tenant_key=tenant_key,
                            task_type="chat_turn",
                            task_id=str(turn_trace_id or ""),
                            model_name=str(gen.get("model") or ""),
                            prompt_tokens=int(gen.get("input_tokens") or 0),
                            completion_tokens=int(gen.get("output_tokens") or 0),
                        )
                    except Exception as exc:
                        logger.warning(
                            "token_ledger.record failed: tenant={} err={}",
                            tenant_key,
                            exc,
                        )

            try:
                asyncio.get_running_loop().create_task(
                    _persist_turn_tokens(list(generations))
                )
            except RuntimeError as exc:
                logger.warning("token_ledger.record skipped (no running loop): {}", exc)

        observe_turn(outcome)
        for exp_name, var_name in ab_variants.items():
            observe_ab_outcome(exp_name, var_name, outcome)
            if first_ttft_ms is not None:
                observe_ab_ttft(exp_name, var_name, float(first_ttft_ms) / 1000.0)
            observe_ab_tool_event(exp_name, var_name, "call", int(tool_stats.get("calls") or 0))
            observe_ab_tool_event(exp_name, var_name, "retry", int(tool_stats.get("retries") or 0))
            observe_ab_tool_event(exp_name, var_name, "failure", int(tool_stats.get("failures") or 0))

        effective_trace_id = str(turn_trace_id or getattr(langfuse_trace, "trace_id", None) or "")
        judge_sampling_reason = "skipped"
        det_scores: dict[str, Any] = {}
        record_backlink_fn = None
        if hasattr(telemetry, "score_turn"):
            from Mojing.infra.eval_rubrics import (
                compute_deterministic_turn_scores,
                record_session_turn_and_backlink_correction,
                schedule_async_rubric_judge,
                should_run_online_judge,
            )

            det_scores = compute_deterministic_turn_scores(
                selected_lane=selected_lane,
                first_ttft_ms=first_ttft_ms,
                generations=generations,
                tool_stats=tool_stats,
                factuality_guardrail_passed=fact_passed,
                error=error,
                user_corrected=user_corrected,
                router_escalated=router_escalated,
                rag_hits=rag_hits,
                security_guardrail_passed=True,
            )
            record_backlink_fn = record_session_turn_and_backlink_correction
            if outcome == "ok" and telemetry.is_enabled and output.strip():
                run_judge, judge_sampling_reason = should_run_online_judge(
                    trace_id=effective_trace_id,
                    user_message=message,
                    selected_lane=selected_lane,
                    user_corrected=user_corrected,
                    router_escalated=router_escalated,
                    tool_failures=int(tool_stats.get("failures") or 0),
                    tool_retries=int(tool_stats.get("retries") or 0),
                    factuality_guardrail_passed=fact_passed,
                    first_ttft_ms=first_ttft_ms,
                )
                if run_judge:
                    schedule_async_rubric_judge(
                        telemetry,
                        trace_id=effective_trace_id,
                        session_id=session_key,
                        user_message=message,
                        assistant_reply=output,
                        selected_lane=selected_lane,
                        tool_events=tool_events_snapshot,
                    )

        def _export_langfuse_sync() -> None:
            """在独立线程中同步上报本轮子跨度、生成记录与确定性评测分到 Langfuse。"""
            try:
                for sp in turn_spans:
                    if hasattr(telemetry, "trace_child_span"):
                        telemetry.trace_child_span(
                            langfuse_trace,
                            name=str(sp.get("name") or "span"),
                            as_type=str(sp.get("as_type") or "span"),
                            start_time_ns=sp.get("start_time_ns"),
                            end_time_ns=sp.get("end_time_ns"),
                            input_data=sp.get("input_data"),
                            output_data=sp.get("output_data"),
                            metadata=sp.get("metadata"),
                            level=sp.get("level"),
                            status_message=sp.get("status_message"),
                        )
                prompt_version = (
                    telemetry.resolve_managed_prompt_version(
                        prompt_name,
                        label=prompt_label,
                        fallback_version=1,
                    )
                    if hasattr(telemetry, "resolve_managed_prompt_version")
                    else 1
                )
                for gen in generations:
                    from Mojing.infra.pii_redactor import (
                        redact_for_observability,
                        sanitize_observability_value,
                    )

                    telemetry.trace_generation(
                        langfuse_trace,
                        name="llm",
                        model=str(gen.get("model") or ""),
                        prompt=sanitize_observability_value(gen.get("prompt_summary"))
                        or {"user_message": redact_for_observability(message)},
                        completion=sanitize_observability_value(
                            gen.get("completion_summary")
                        )
                        or redact_for_observability(output),
                        usage={
                            "input_tokens": int(gen.get("input_tokens") or 0),
                            "output_tokens": int(gen.get("output_tokens") or 0),
                            "cached_tokens": int(gen.get("cached_tokens") or 0),
                        },
                        start_time_ns=gen.get("start_time_ns"),
                        end_time_ns=gen.get("end_time_ns"),
                        completion_start_time=gen.get("completion_start_time"),
                        prompt_name=prompt_name,
                        prompt_version=prompt_version,
                        metadata={
                            "ttft_ms": gen.get("ttft_ms"),
                            "duration_ms": gen.get("duration_ms"),
                            "cache_ratio": gen.get("cache_ratio"),
                            "ab_variants": ab_variants,
                            "lane": selected_lane,
                            "prompt_name": prompt_name,
                            "prompt_version": prompt_version,
                            "prompt_label": prompt_label,
                        },
                    )
                if det_scores and hasattr(telemetry, "score_turn"):
                    telemetry.score_turn(langfuse_trace, scores=det_scores)
                if record_backlink_fn is not None:
                    record_backlink_fn(
                        telemetry,
                        session_id=session_key,
                        current_trace_id=effective_trace_id,
                        user_corrected=user_corrected,
                    )
                telemetry.finish_trace(
                    langfuse_trace,
                    output_text=redact_for_observability(output) if isinstance(output, str) else output,
                    error=error,
                    metadata={
                        "outcome": outcome,
                        "lane": selected_lane,
                        "ttft_ms": first_ttft_ms,
                        "tool_calls": int(tool_stats.get("calls") or 0),
                        "tool_failures": int(tool_stats.get("failures") or 0),
                        "router_escalated": router_escalated,
                        "judge_sampling_reason": judge_sampling_reason,
                        "prompt_name": prompt_name,
                        "prompt_version": prompt_version,
                        "prompt_label": prompt_label,
                        "context_budget": turn_obs_meta.get("context_budget"),
                    },
                )
                telemetry.flush()
            except Exception as exc:
                logger.warning("Async Langfuse telemetry export failed: {}", exc)

        _schedule_telemetry_thread(_export_langfuse_sync)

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
    interrupted = False

    try:
        safety_gate = StreamSafetyGate(leak_canary)

        async def _emit_raw(token: str) -> None:
            """直接发送通过安全门禁的增量文本并记录首字时间戳。"""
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
            await asyncio.sleep(0)

        async def _emit_checked(token: str) -> None:
            """经流式安全门禁（处方药/canary 拦截）推送分片。"""
            for piece in safety_gate.push(token):
                await _emit_raw(piece)

        async def _on_lane_token(token: str) -> None:
            """主/Lite/Pro 通道逐 token 回调，直接过 StreamSafetyGate。"""
            await _emit_checked(token)

        async def _flush_safety_gate() -> None:
            """冲刷流式安全门禁尾缓冲，确保末尾文本不丢失。"""
            safety_tail = safety_gate.finish()
            if safety_tail:
                await _emit_raw(safety_tail)

        def _mark_simple_done(reply_text: str) -> None:
            nonlocal main_completed, terminal_done_pending
            main_completed = True
            log_turn_done(reply_text)
            terminal_done_pending = True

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
            "on_lane_token": _on_lane_token,
            "emit_checked": _emit_checked,
            "flush_safety_gate": _flush_safety_gate,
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
            "prompt_surface": capabilities.prompt_surface,
            "device_id": device_id,
            "device_code": device_code,
            "origin_session_key": origin_session_key,
            "authorized_location": authorized_location,
            "side_effect_buffer": side_effect_buffer,
            "card_id": card_id,
            "option_id": option_id,
            "interrupt_event": interrupt_event,
            "telemetry": telemetry,
            "langfuse_trace": langfuse_trace,
            "finish_cb": _finish,
            "obs_meta": turn_obs_meta,
            "ab_variants": ab_variants,
            "log_turn_done": log_turn_done,
            "log_turn_failed": log_turn_failed,
        }
        direct_hitl_result: dict[str, Any] | None = None
        cabinet_service = getattr(c, "skincare_cabinet_repo", None) or getattr(
            c, "skincare_cabinet_service", None
        )
        if getattr(c, "db", None) is not None and cabinet_service is not None:
            if is_cabinet_hitl_card_decision(card_id, option_id):
                direct_hitl_result = await resolve_cabinet_hitl_action(
                    db=c.db,
                    cabinet_service=cabinet_service,
                    approval_id=card_id,
                    user_id=tenant_key,
                    approved=option_id in CABINET_HITL_APPROVE_OPTIONS,
                    decision_note=f"card:{option_id}",
                )
            elif capabilities.prompt_surface == "device" and not card_id:
                voice_decision = parse_device_cabinet_hitl_decision(message)
                if voice_decision is not None:
                    pending_ticket = await find_latest_pending_cabinet_hitl(
                        db=c.db, user_id=tenant_key
                    )
                    if pending_ticket is not None:
                        direct_hitl_result = await resolve_cabinet_hitl_action(
                            db=c.db,
                            cabinet_service=cabinet_service,
                            approval_id=pending_ticket["approval_id"],
                            user_id=tenant_key,
                            approved=voice_decision,
                            decision_note="device_voice",
                        )

        if direct_hitl_result is not None:
            turn_obs_meta["selected_lane"] = "cabinet_hitl_direct"
            hitl_reply = str(direct_hitl_result.get("reply_text") or "").strip()
            loop.messages.append(UserMessage(content=message))
            loop.messages.append(AssistantMessage(content=hitl_reply))
            if hitl_reply:
                await _emit_raw(hitl_reply)
            hitl_card = direct_hitl_result.get("card")
            if hitl_card and capabilities.prompt_surface != "device":
                await queue.put(on_card(hitl_card))
            _mark_simple_done(hitl_reply)
        else:
            await run_self_hosted_main_turn(
                message=message,
                tenant_key=tenant_key,
                session_key=session_key,
                turn_ctx=turn_ctx,
            )
        if not terminal_error_sent and main_completed:
            _finish("".join(reply_parts), None, "ok")
        elif terminal_error_sent:
            _finish("".join(reply_parts), "TURN_ERROR", "error")

    except asyncio.CancelledError:
        interrupted = True
        _finish("".join(reply_parts), "CANCELLED", "cancelled")
        log_turn_interrupted("".join(reply_parts))
        raise asyncio.CancelledError
    except Exception as exc:
        terminal_error_sent = True
        logger.exception("turn_runner Exception: {}", exc)
        log_turn_failed("TURN_ERROR")
        _finish("".join(reply_parts), str(exc), "error")
        await queue.put(on_error(format_user_facing_error(str(exc))))
    finally:
        if interrupt_event is not None and interrupt_event.is_set():
            if not interrupted:
                log_turn_interrupted("".join(reply_parts))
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
                loop.messages.append(AssistantMessage(content=main_reply))
            content_leaked = scrub_assistant_canary(loop.messages, leak_canary)
            main_reply, reply_leaked = redact_canary(main_reply, leak_canary)
            if content_leaked or reply_leaked:
                logger.warning(
                    "leak canary appeared in model output session={}", session_key
                )
                canary_tid = str(turn_trace_id or getattr(langfuse_trace, "trace_id", None) or "")
                if canary_tid and hasattr(telemetry, "score_trace_by_id"):
                    _schedule_telemetry_thread(
                        lambda: (
                            telemetry.score_trace_by_id(
                                canary_tid,
                                scores={
                                    "security_guardrail_pass": (
                                        0,
                                        "BOOLEAN",
                                        "leak canary appeared in assistant reply",
                                    ),
                                    "failure_taxonomy": (
                                        "safety_or_hitl_violation",
                                        "CATEGORICAL",
                                        "canary leakage intercepted",
                                    ),
                                },
                            ),
                            telemetry.flush(),
                        )[-1]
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

            visible_reply = main_reply
            if (
                turn_saved
                and main_reply.strip()
                and provider_completion_event_ids
                and getattr(c, "completion_event_repo", None) is not None
            ):
                for event_id in provider_completion_event_ids:
                    try:
                        await c.completion_event_repo.mark_consumed_by_provider(
                            event_id=event_id
                        )
                    except Exception as exc:
                        logger.warning(
                            "completion event provider consume failed: event_id={} err={}",
                            event_id,
                            exc,
                        )

            if visible_reply and c.runtime is not None:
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
                    main_assistant_reply=main_reply,
                    media=media,
                    recent_qa=recent_qa,
                    **turn_facts,
                )

            if terminal_done_pending and not terminal_error_sent:
                await queue.put(on_done())
            await queue.put(None)
