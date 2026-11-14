"""LangGraph 8-node conversation orchestration & PostgresSaver checkpointing.

Replaces the ad-hoc lane branching in `turn_runner.py` with a compiled
LangGraph `StateGraph`:
  - 8 logical nodes: `router`, `recall`, `chat`, `knowledge`, `action`,
    `action_tools`, `pro`, `pro_tools`.
  - Conditional escalation edges (`knowledge -> pro`, `action -> pro`) and
    tool-call cycles (`action <-> action_tools`, `pro <-> pro_tools`).
  - `AsyncPostgresSaver` backed by existing Postgres (with `InMemorySaver`
    fallback when no DSN is available) keyed by `thread_id = session_key`.
  - Pre-turn checkpoint snapshot & rollback on outside-graph 3-state barge-in.
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from loguru import logger

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.core.messages import AssistantMessage, UserMessage

from Mojing.agent.main.first_token import join_first_token_reply
from Mojing.agent.memory.product_recall import resolve_past_product_reply
from Mojing.agent.router import RouteLane, classify_turn_intent
from Mojing.infra.llm_obs import observe_tool


class ConversationGraphState(TypedDict, total=False):
    """Serializable LangGraph state persisted in PostgresSaver."""

    messages: Annotated[list[BaseMessage], add_messages]
    lane: str
    message: str
    tenant_key: str
    session_key: str
    reply: str
    escalated_from: str
    completed: bool
    pending_tool_calls: list[dict[str, Any]]
    action_iterations: int
    pro_iteration: int


def _resolve_pg_dsn(explicit_dsn: str | None = None) -> str:
    if explicit_dsn and explicit_dsn.strip():
        return explicit_dsn.strip()
    for env_key in ("DATABASE_URL", "POSTGRES_DSN", "MOJING_DATABASE_URL"):
        val = (os.getenv(env_key) or "").strip()
        if val:
            return val
    return ""


async def create_checkpointer(db_dsn: str | None = None) -> tuple[BaseCheckpointSaver, Any]:
    """Create an AsyncPostgresSaver if Postgres DSN is configured, else InMemorySaver.

    Returns `(checkpointer, pool_or_none)` so callers can close the pool on shutdown.
    """
    dsn = _resolve_pg_dsn(db_dsn)
    if not dsn:
        return InMemorySaver(), None
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            conninfo=dsn,
            min_size=1,
            max_size=10,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await pool.open()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        logger.info("LangGraph AsyncPostgresSaver initialized")
        return saver, pool
    except Exception as exc:
        logger.warning("AsyncPostgresSaver unavailable, falling back to InMemorySaver: {}", exc)
        return InMemorySaver(), None


async def snapshot_pre_turn_checkpoint(
    checkpointer: BaseCheckpointSaver | None,
    thread_id: str,
) -> CheckpointTuple | None:
    """Read the latest checkpoint tuple before a turn begins."""
    if checkpointer is None or not thread_id:
        return None
    try:
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        return await checkpointer.aget_tuple(config)
    except Exception as exc:
        logger.debug("pre-turn checkpoint snapshot skipped: {}", exc)
        return None


async def rollback_to_checkpoint(
    checkpointer: BaseCheckpointSaver | None,
    thread_id: str,
    snapshot: CheckpointTuple | None,
) -> None:
    """Roll back the LangGraph thread to its pre-turn checkpoint on true barge-in."""
    if checkpointer is None or not thread_id:
        return
    try:
        if isinstance(checkpointer, InMemorySaver):
            if snapshot is None:
                checkpointer.storage.pop(thread_id, None)
                return
            cp_id = snapshot.checkpoint["id"]
            ns_map = checkpointer.storage.get(thread_id, {})
            for ns in list(ns_map.keys()):
                by_id = ns_map[ns]
                for existing_id in list(by_id.keys()):
                    if existing_id > cp_id:
                        by_id.pop(existing_id, None)
            return

        if snapshot is not None:
            # Re-put the pre-turn checkpoint as the latest tip so subsequent
            # turns branch cleanly from pre-turn state.
            await checkpointer.aput(
                snapshot.config,
                snapshot.checkpoint,
                snapshot.metadata or {},
                {},
            )
        else:
            await checkpointer.adelete_thread(thread_id)
    except Exception as exc:
        logger.warning("LangGraph checkpoint rollback failed thread={}: {}", thread_id, exc)


def _ctx(config: RunnableConfig | dict[str, Any]) -> dict[str, Any]:
    return dict((config or {}).get("configurable", {}).get("turn_ctx") or {})


def _build_user_content(message: str, media: list[str] | None) -> str | list[dict]:
    if not media:
        return message
    parts: list[dict] = []
    if message:
        parts.append({"type": "text", "text": message})
    for ref in media:
        parts.append({"type": "image_url", "image_url": {"url": ref}})
    return parts


async def _node_router(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    c = ctx["container"]
    loop = ctx["loop"]
    message = state.get("message") or ""
    media = ctx.get("media") or []
    tenant_key = state.get("tenant_key") or ""
    session_key = state.get("session_key") or ""
    is_loadtest_mock = bool(ctx.get("is_loadtest_mock"))

    if is_loadtest_mock:
        return {"lane": "recall", "messages": [HumanMessage(content=message)]}

    recalled = await resolve_past_product_reply(
        question=message,
        messages=loop.messages,
        db=getattr(c, "db", None),
        tenant_key=tenant_key,
    )
    if recalled is not None:
        ctx["recalled_reply"] = recalled
        return {"lane": "recall", "messages": [HumanMessage(content=message)]}

    lane = ctx.get("forced_lane")
    if lane is None:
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
    if ctx.get("card_id") or ctx.get("option_id"):
        lane = RouteLane.HARD

    lane_str = lane.value if isinstance(lane, RouteLane) else str(lane)
    if lane_str == RouteLane.CHAT.value and getattr(c, "first_token_agent", None) is None:
        lane_str = RouteLane.HARD.value
    elif lane_str == RouteLane.KNOWLEDGE.value and getattr(c, "simple_knowledge_runner", None) is None:
        lane_str = RouteLane.HARD.value
    elif lane_str == RouteLane.ACTION.value and getattr(c, "simple_action_runner", None) is None:
        lane_str = RouteLane.HARD.value

    logger.info("🧭 graph.router session={} tenant={} lane={}", session_key, tenant_key, lane_str)
    return {"lane": lane_str, "messages": [HumanMessage(content=message)]}


async def _node_recall(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    loop = ctx["loop"]
    message = state.get("message") or ""
    media = ctx.get("media")
    interrupt_event = ctx.get("interrupt_event")
    on_lane_token = ctx["on_lane_token"]
    flush_product_gate = ctx["flush_product_gate"]
    reply_parts: list[str] = ctx["reply_parts"]

    if ctx.get("is_loadtest_mock"):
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
            await on_lane_token(tok)
        await flush_product_gate()
    else:
        recalled_reply = str(ctx.get("recalled_reply") or "")
        await on_lane_token(recalled_reply)
        await flush_product_gate()

    reply_text = "".join(reply_parts)
    loop.messages.append(UserMessage(_build_user_content(message, media)))
    loop.messages.append(AssistantMessage(reply_text))
    ctx["mark_simple_done"](reply_text)
    return {
        "reply": reply_text,
        "completed": True,
        "messages": [AIMessage(content=reply_text)],
    }


async def _node_chat(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    c = ctx["container"]
    loop = ctx["loop"]
    message = state.get("message") or ""
    media = ctx.get("media")
    capabilities = ctx["capabilities"]
    on_first_token_status = ctx.get("on_first_token_status")
    queue = ctx["queue"]
    on_lane_token = ctx["on_lane_token"]
    flush_product_gate = ctx["flush_product_gate"]
    reply_parts: list[str] = ctx["reply_parts"]

    if on_first_token_status is not None:
        await queue.put(
            on_first_token_status(
                "started",
                model=c.first_token_agent.config.model,
                timeout_ms=int(c.first_token_agent.timeout_s * 1000),
            )
        )

    await c.first_token_agent.generate_stream(
        tenant_key=state.get("tenant_key") or "",
        session_key=state.get("session_key") or "",
        user_message=message,
        history=loop.messages,
        consolidated_from=loop.consolidated_from,
        history_offset=loop.history_offset,
        prompt_surface=capabilities.prompt_surface,
        on_token=on_lane_token,
    )
    await flush_product_gate()
    final_text = "".join(reply_parts)
    if not final_text:
        final_text = "我在，请问有什么可以帮您？"
        await on_lane_token(final_text)

    if on_first_token_status is not None:
        await queue.put(on_first_token_status("done", chars=len(final_text)))

    loop.messages.append(UserMessage(_build_user_content(message, media)))
    loop.messages.append(AssistantMessage(final_text))
    ctx["mark_simple_done"](final_text)
    return {
        "reply": final_text,
        "completed": True,
        "messages": [AIMessage(content=final_text)],
    }


async def _node_knowledge(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    c = ctx["container"]
    loop = ctx["loop"]
    message = state.get("message") or ""
    media = ctx.get("media")
    on_lane_token = ctx["on_lane_token"]
    flush_product_gate = ctx["flush_product_gate"]
    reply_parts: list[str] = ctx["reply_parts"]

    knowledge_reply, needs_esc = await c.simple_knowledge_runner.run(
        message,
        history=loop.messages,
        tenant_key=state.get("tenant_key") or "",
        session_key=state.get("session_key") or "",
        on_token=on_lane_token,
        interrupt_event=ctx.get("interrupt_event"),
    )
    if needs_esc:
        logger.warning("🚦 knowledge lane escalated to pro node")
        reply_parts.clear()
        return {"lane": RouteLane.HARD.value, "escalated_from": "knowledge", "completed": False}

    await flush_product_gate()
    final_text = "".join(reply_parts)
    if not final_text and knowledge_reply:
        await on_lane_token(knowledge_reply)
        await flush_product_gate()
        final_text = "".join(reply_parts)

    loop.messages.append(UserMessage(_build_user_content(message, media)))
    loop.messages.append(AssistantMessage(final_text))
    ctx["mark_simple_done"](final_text)
    return {
        "reply": final_text,
        "completed": True,
        "messages": [AIMessage(content=final_text)],
    }


async def _node_action(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    c = ctx["container"]
    loop = ctx["loop"]
    message = state.get("message") or ""
    on_lane_token = ctx["on_lane_token"]
    flush_product_gate = ctx["flush_product_gate"]
    reply_parts: list[str] = ctx["reply_parts"]

    action_reply, needs_esc = await c.simple_action_runner.run(
        message,
        source_loop=loop,
        tenant_key=state.get("tenant_key") or "",
        session_key=state.get("session_key") or "",
        on_text=on_lane_token,
        interrupt_event=ctx.get("interrupt_event"),
    )
    if needs_esc:
        logger.warning("🚦 action lane escalated to pro node")
        reply_parts.clear()
        return {"lane": RouteLane.HARD.value, "escalated_from": "action", "completed": False}

    await flush_product_gate()
    final_text = "".join(reply_parts) or action_reply
    ctx["mark_simple_done"](final_text)
    return {
        "reply": final_text,
        "completed": True,
        "messages": [AIMessage(content=final_text)],
    }


async def _node_action_tools(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    """Execute action-lane tool calls if emitted into graph state."""
    return await _execute_pending_tools(state, config)


async def _handle_pro_event(event: Any, ctx: dict[str, Any]) -> None:
    on_card = ctx.get("on_card")
    queue = ctx["queue"]
    product_gate = ctx["product_gate"]
    emit_checked = ctx["emit_checked"]
    flush_product_gate = ctx["flush_product_gate"]
    reply_parts: list[str] = ctx["reply_parts"]
    tool_result_events: list[dict] = ctx["tool_result_events"]
    telemetry = ctx["telemetry"]
    langfuse_trace = ctx["langfuse_trace"]
    finish_cb = ctx["finish_cb"]

    if isinstance(event, TextEvent):
        for piece in product_gate.push(event.token):
            await emit_checked(piece)
    elif isinstance(event, ToolResultEvent):
        product_gate.add_source(str(event.result or ""))
        tool_result_events.append(
            {
                "tool_name": event.tool_name,
                "result": event.result,
                "source": "react_loop_event",
            }
        )
        telemetry.trace_tool_call(
            langfuse_trace,
            tool_name=event.tool_name,
            arguments=None,
            result=event.result,
        )
        observe_tool(event.tool_name)
        card_payload = ctx["extract_card"](event.result)
        if card_payload is not None and on_card is not None:
            await queue.put(on_card(card_payload))
    elif isinstance(event, DoneEvent):
        await flush_product_gate()
        ctx["set_main_completed"](True)
        telemetry_done = join_first_token_reply(
            ctx.get("opener_text") or "", "".join(reply_parts)
        )
        ctx["log_turn_done"](telemetry_done)
        ctx["set_terminal_done_pending"](True)
        finish_cb(telemetry_done, None, "ok")
    elif isinstance(event, ErrorEvent):
        ctx["set_terminal_error_sent"](True)
        logger.error("turn_runner ErrorEvent: {}", event.message)
        ctx["log_turn_failed"]("TURN_ERROR")
        finish_cb("".join(reply_parts), event.message, "error")
        user_facing_error = ctx["format_error"](event.message)
        await queue.put(ctx["on_error"](user_facing_error))


async def _node_pro(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    loop = ctx["loop"]
    message = state.get("message") or ""
    media = ctx.get("media")
    capabilities = ctx["capabilities"]
    on_first_token_status = ctx.get("on_first_token_status")
    queue = ctx["queue"]
    reply_parts: list[str] = ctx["reply_parts"]
    pro_iteration = int(state.get("pro_iteration") or 0)

    context_metadata = {
        "tenant_key": state.get("tenant_key") or "",
        "session_key": state.get("session_key") or "",
        "message_id": ctx.get("message_id"),
        "device_id": ctx.get("device_id"),
        "device_code": ctx.get("device_code"),
        "device_enabled": capabilities.device_enabled,
        "capture_photo_enabled": capabilities.capture_photo_enabled,
        "prompt_surface": capabilities.prompt_surface,
        "origin_session_key": ctx.get("origin_session_key"),
        "entrypoint": "chat",
        "image_just_uploaded": bool(media),
        "media": media or [],
        "authorized_location": ctx.get("authorized_location"),
        "side_effect_buffer": ctx.get("side_effect_buffer"),
        "decision": (
            {"card_id": ctx.get("card_id"), "option_id": ctx.get("option_id")}
            if ctx.get("card_id") and ctx.get("option_id")
            else None
        ),
    }

    if pro_iteration == 0 and on_first_token_status is not None:
        await queue.put(on_first_token_status("disabled"))

    # Mocked/custom loop.run fallback for unit tests that patch `loop.run`.
    if not (isinstance(loop, ReactLoop) and type(loop).run is ReactLoop.run):
        async for event in loop.run(
            message,
            persist_user_input=True,
            dynamic_context_sections=ctx["dynamic_context_sections"],
            media=media,
            attention_packets=ctx["attention_packets"],
            context_metadata=context_metadata,
            interrupt_event=ctx.get("interrupt_event"),
        ):
            await _handle_pro_event(event, ctx)

        final_text = "".join(reply_parts)
        return {
            "reply": final_text,
            "completed": True,
            "pending_tool_calls": [],
            "messages": [AIMessage(content=final_text)],
        }

    # Genuine LangGraph-driven ReAct loop: each pro <-> pro_tools cycle is a graph edge.
    if pro_iteration == 0:
        loop.begin_turn(
            message,
            persist_user_input=True,
            dynamic_context_sections=ctx["dynamic_context_sections"],
            media=media,
            attention_packets=ctx["attention_packets"],
            context_metadata=context_metadata,
        )
        ctx["seen_tool_fingerprints"] = {}

    if pro_iteration >= loop.max_iterations:
        await _handle_pro_event(
            ErrorEvent(message=f"ReactLoop exceeded max_iterations={loop.max_iterations}"),
            ctx,
        )
        final_text = "".join(reply_parts)
        return {
            "reply": final_text,
            "completed": True,
            "pending_tool_calls": [],
            "messages": [AIMessage(content=final_text)],
        }

    seen_fps: dict[str, int] = ctx.setdefault("seen_tool_fingerprints", {})
    terminated = False
    try:
        async for event in loop.run_llm_step(
            pro_iteration,
            seen_fps,
            interrupt_event=ctx.get("interrupt_event"),
        ):
            await _handle_pro_event(event, ctx)
            if isinstance(event, (DoneEvent, ErrorEvent)):
                terminated = True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        await _handle_pro_event(ErrorEvent(message=str(exc)), ctx)
        terminated = True

    if not terminated and getattr(loop, "_pending_step", None) is not None:
        coupled = loop._pending_step[0]
        return {
            "pending_tool_calls": [
                {"id": call.id, "name": call.name, "args": dict(call.arguments or {})}
                for call in coupled
            ],
            "pro_iteration": pro_iteration + 1,
            "completed": False,
        }

    final_text = "".join(reply_parts)
    return {
        "reply": final_text,
        "completed": True,
        "pending_tool_calls": [],
        "messages": [AIMessage(content=final_text)],
    }


async def _node_pro_tools(state: ConversationGraphState, config: RunnableConfig) -> dict[str, Any]:
    """Execute pro-lane tool calls inside LangGraph pro <-> pro_tools cycle."""
    ctx = _ctx(config)
    loop = ctx["loop"]
    if isinstance(loop, ReactLoop) and getattr(loop, "_pending_step", None) is not None:
        tool_messages: list[ToolMessage] = []
        async for event in loop.run_tools_step(interrupt_event=ctx.get("interrupt_event")):
            await _handle_pro_event(event, ctx)
            if isinstance(event, ToolResultEvent):
                tool_messages.append(
                    ToolMessage(
                        content=str(event.result or ""),
                        tool_call_id="",
                        name=event.tool_name,
                    )
                )
        return {
            "pending_tool_calls": [],
            "messages": tool_messages,
        }
    return await _execute_pending_tools(state, config)


async def _execute_pending_tools(
    state: ConversationGraphState, config: RunnableConfig
) -> dict[str, Any]:
    ctx = _ctx(config)
    loop = ctx["loop"]
    pending = list(state.get("pending_tool_calls") or [])
    if not pending:
        return {"pending_tool_calls": []}

    tool_messages: list[ToolMessage] = []
    registry = getattr(loop, "tool_registry", None)
    for call in pending:
        name = str(call.get("name") or "")
        call_id = str(call.get("id") or "")
        args = dict(call.get("args") or {})
        tool = registry.get(name) if registry is not None else None
        if tool is None:
            content = f"Error: unknown tool {name}"
        else:
            res = await tool.execute(**args)
            content = str(getattr(res, "content", res))
        tool_messages.append(ToolMessage(content=content, tool_call_id=call_id, name=name))
    return {
        "pending_tool_calls": [],
        "messages": tool_messages,
        "action_iterations": int(state.get("action_iterations") or 0) + 1,
    }


def _route_after_router(
    state: ConversationGraphState,
) -> Literal["recall", "chat", "knowledge", "action", "pro"]:
    lane = state.get("lane") or RouteLane.HARD.value
    if lane == "recall":
        return "recall"
    if lane == RouteLane.CHAT.value:
        return "chat"
    if lane == RouteLane.KNOWLEDGE.value:
        return "knowledge"
    if lane == RouteLane.ACTION.value:
        return "action"
    return "pro"


def _route_after_knowledge(state: ConversationGraphState) -> Literal["pro", "__end__"]:
    if not state.get("completed") and state.get("lane") == RouteLane.HARD.value:
        return "pro"
    return "__end__"


def _route_after_action(
    state: ConversationGraphState,
) -> Literal["action_tools", "pro", "__end__"]:
    if state.get("pending_tool_calls"):
        return "action_tools"
    if not state.get("completed") and state.get("lane") == RouteLane.HARD.value:
        return "pro"
    return "__end__"


def _route_after_pro(state: ConversationGraphState) -> Literal["pro_tools", "__end__"]:
    if state.get("pending_tool_calls"):
        return "pro_tools"
    return "__end__"


def build_conversation_graph(*, checkpointer: BaseCheckpointSaver | None = None):
    """Compile the 8-node Mojing conversation LangGraph."""
    builder = StateGraph(ConversationGraphState)

    builder.add_node("router", _node_router)
    builder.add_node("recall", _node_recall)
    builder.add_node("chat", _node_chat)
    builder.add_node("knowledge", _node_knowledge)
    builder.add_node("action", _node_action)
    builder.add_node("action_tools", _node_action_tools)
    builder.add_node("pro", _node_pro)
    builder.add_node("pro_tools", _node_pro_tools)

    builder.add_edge(START, "router")
    builder.add_conditional_edges(
        "router",
        _route_after_router,
        {
            "recall": "recall",
            "chat": "chat",
            "knowledge": "knowledge",
            "action": "action",
            "pro": "pro",
        },
    )
    builder.add_edge("recall", END)
    builder.add_edge("chat", END)
    builder.add_conditional_edges(
        "knowledge",
        _route_after_knowledge,
        {"pro": "pro", "__end__": END},
    )
    builder.add_conditional_edges(
        "action",
        _route_after_action,
        {"action_tools": "action_tools", "pro": "pro", "__end__": END},
    )
    builder.add_edge("action_tools", "action")
    builder.add_conditional_edges(
        "pro",
        _route_after_pro,
        {"pro_tools": "pro_tools", "__end__": END},
    )
    builder.add_edge("pro_tools", "pro")

    return builder.compile(checkpointer=checkpointer)
