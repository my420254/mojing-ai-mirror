"""SubagentStore — 持久化子 Agent 会话的入口。

职责：
  - 根据 session_key 前缀路由到对应的 SubagentBase 实现
  - 内存缓存消息历史(与 SessionStore 对齐，避免每轮 DB load)
  - 调用 SubagentRunner 执行单轮对话
  - 将新消息写回 SessionRepository

不负责：
  - LLM 实例管理(由构造参数传入)
  - 子 Agent 类型注册(由调用方在构造时传入 subagents 列表)
  - SSE 格式化(on_token 回调由调用方提供)

内存缓存策略(对齐 SessionStore)：
  - session_key → (messages, last_consolidated) 缓存在 _sessions
  - scene skill 激活状态单独缓存在 _active_scene_skills
  - TTL 淘汰：不活跃超过 session_ttl 秒后下次冷启动
  - 冷启动：从 DB 读完整历史；热路径：直接取内存

消息持久化复用 SessionRepository(agent_messages 表)，
通过不同的 session_key 前缀与主 Agent 隔离。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from Mojing.context.compressor import ContextCompressor
from Mojing.context.types import (
    ToolCall,
    normalize_tool_arguments,
)
from Mojing.delivery.cards import normalize_card
from Mojing.harness.hooks import TurnContext
from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    ToolResultMessage,
    UserMessage,
)
from Mojing.memory.ledger import MemoryLedgerRecord
from Mojing.memory.ledger_store import MemoryLedgerStore
from Mojing.runtime.memory_coalescer import TenantTaskCoalescer
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.storage.session_repo import SessionRepository
from Mojing.subagent.base import SubagentBase
from Mojing.subagent.runner import SubagentRunner
from Mojing.subagent.runtime import SubagentRunRequest, SubagentRunResult

if TYPE_CHECKING:
    from Mojing.memory.memory_extract import ExtractCallback
    from Mojing.runtime.services import RuntimeServices
    from Mojing.storage.session_store import SessionStore


class SubagentStore:
    """子 Agent 会话的持久化执行入口。"""

    def __init__(
        self,
        llm: LLMProvider,
        subagents: list[SubagentBase],
        session_repo: SessionRepository,
        session_store: SessionStore,
        postprocess_runtime: RuntimeServices | None = None,
        compressor: ContextCompressor | None = None,
        memory_extractors: dict[str, ExtractCallback] | None = None,
        memory_ledger_store: MemoryLedgerStore | None = None,
        subagent_runtime_repo: Any | None = None,
        dream_wakeup: Any | None = None,
        publish_fn: Callable[[str, str, dict[str, Any]], Awaitable[int]] | None = None,
        session_ttl: int = 1800,
        card_delivery: Any | None = None,
        session_guard: Any | None = None,
        tool_cache: Any | None = None,
    ) -> None:
        self._runner = SubagentRunner(llm)
        self._subagents: list[SubagentBase] = subagents
        self._repo = session_repo
        self._session_store = session_store
        self._postprocess_runtime = postprocess_runtime
        self._compressor = compressor
        self._memory_extractors = memory_extractors or {}
        self._memory_ledger_store = memory_ledger_store
        self._subagent_runtime_repo = subagent_runtime_repo
        self._dream_wakeup = dream_wakeup
        self._publish_fn = publish_fn
        self._session_ttl = session_ttl
        self._card_delivery = card_delivery
        self._session_guard = session_guard
        self._tool_cache = tool_cache
        # session_key → (消息列表, 上次记忆巩固游标)
        self._sessions: dict[str, tuple[list, int]] = {}
        self._active_scene_skills: dict[str, list[str]] = {}
        self._last_active: dict[str, float] = {}
        self._active_loops: dict[str, Any] = {}
        self._active_interrupt_events: dict[str, asyncio.Event] = {}
        self._hook_coalescers: dict[str, TenantTaskCoalescer[tuple[Any, TurnContext]]] = {}

    def _submit_fallback_hook(self, kind: str, tenant_key: str, hook_obj: Any, ctx: TurnContext) -> None:
        coalescer = self._hook_coalescers.get(kind)
        if coalescer is None:

            async def _run_hook(_tenant: str, item: tuple[Any, TurnContext]) -> None:
                h_obj, h_ctx = item
                await h_obj.on_turn_end(h_ctx)

            coalescer = TenantTaskCoalescer(_run_hook)
            self._hook_coalescers[kind] = coalescer
        coalescer.submit(tenant_key, (hook_obj, ctx))

    def clear_tenant_sessions(self, tenant_key: str) -> int:
        """账号注销时清除指定租户在内存中的全部子智能体会话缓存与活跃执行态。"""
        clean = str(tenant_key or "").strip()
        if not clean:
            return 0
        suffix = f":{clean}"
        matched = {
            sk
            for sk in (
                set(self._sessions)
                | set(self._active_scene_skills)
                | set(self._last_active)
                | set(self._active_loops)
                | set(self._active_interrupt_events)
            )
            if sk == clean or sk.endswith(suffix)
        }
        for sk in matched:
            self.interrupt(sk)
            self._sessions.pop(sk, None)
            self._active_scene_skills.pop(sk, None)
            self._last_active.pop(sk, None)
            self._active_loops.pop(sk, None)
            self._active_interrupt_events.pop(sk, None)
        return len(matched)

    def interrupt(self, session_key: str) -> bool:
        """在当前进程内安全中断指定子智能体正在执行中的对话轮次。"""
        interrupted = False
        evt = self._active_interrupt_events.get(session_key)
        if evt is not None:
            evt.set()
            interrupted = True
        loop = self._active_loops.get(session_key)
        if loop is not None and hasattr(loop, "interrupt"):
            loop.interrupt()
            interrupted = True
        return interrupted

    @property
    def active_sessions(self) -> list[str]:
        return list(self._sessions.keys())

    def _project_tool_cards(self, messages, *, tenant_key, origin_session_key) -> None:
        # 后台异步运行的子智能体并没有绑定主会话 SSE 实时连接；
        # 应通过已注册的 Go Backend 投递通道回推业务结果，切勿把卡片写入
        # 小程序前端从不轮询的内部子智能体私有会话中造成丢失。
        delivery = self._card_delivery
        if delivery is None or not origin_session_key:
            return
        cards = {}
        for message in messages:
            if not isinstance(message, ToolResultMessage):
                continue
            try:
                payload = json.loads(message.content)
                card = (
                    normalize_card(payload.get("card"))
                    if isinstance(payload, dict)
                    else None
                )
            except (ValueError, TypeError):
                continue
            if card:
                cards[card["card_id"]] = card
        for card_id, card in cards.items():
            digest = hashlib.sha256(
                json.dumps(card, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()[:20]
            delivery.schedule_activation_reply(
                tenant_key=tenant_key,
                internal_session_key=origin_session_key,
                content=card.get("body") or card["title"],
                source_id=card_id,
                trace_id="",
                dedupe_key=f"function_card:{card_id}:{digest}",
                card=card,
            )

    def _evict(self, session_key: str) -> None:
        self._sessions.pop(session_key, None)
        self._active_scene_skills.pop(session_key, None)
        self._last_active.pop(session_key, None)

    def find_subagent(self, session_key: str) -> SubagentBase | None:
        """根据 session_key 找到对应的子 Agent 类型，无匹配返回 None。"""
        for agent in self._subagents:
            if agent.matches(session_key):
                return agent
        return None

    async def _begin_subagent_run(
        self,
        *,
        subagent: SubagentBase,
        tenant_key: str,
        session_key: str,
        message: str,
        media: list[str] | None,
        message_id: str | None,
        report_id: str | None,
        origin_session_key: str | None,
        handoff_contract: dict[str, object] | None,
        ingress_id: str | None,
        request: SubagentRunRequest | None,
        runtime_task_id: str | None,
    ) -> str | None:
        if self._subagent_runtime_repo is None:
            return None

        req = request or SubagentRunRequest(
            tenant_key=tenant_key,
            session_key=session_key,
            subagent_name=subagent.name,
            objective=_compact_objective(message),
            run_mode="chat",
            owner_type="session_ingress" if ingress_id else "manual",
            owner_id=str(ingress_id or message_id or "").strip() or None,
            input_refs={
                "ingress_id": str(ingress_id or ""),
                "message_id": str(message_id or ""),
                "origin_session_key": str(origin_session_key or ""),
            },
            payload={
                "message": message,
                "media_count": len(media or []),
                "report_id": str(report_id or ""),
                "handoff_contract": handoff_contract or {},
            },
        )
        admitted = req.admitted() if req.status == "candidate" else req
        try:
            await self._subagent_runtime_repo.create_run(
                admitted,
                runtime_task_id=runtime_task_id,
            )
            await self._subagent_runtime_repo.mark_run_status(
                admitted.run_id,
                "running",
                summary=f"{subagent.name} run started",
            )
        except Exception as exc:
            logger.warning(
                "subagent runtime create failed: subagent={} tenant={} session={} err={}",
                subagent.name,
                tenant_key,
                session_key,
                exc,
            )
            return None
        return admitted.run_id

    async def _complete_subagent_run(
        self,
        run_id: str | None,
        *,
        subagent_name: str,
        reply_text: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not run_id or self._subagent_runtime_repo is None:
            return
        try:
            await self._subagent_runtime_repo.complete_run(
                SubagentRunResult.completed(
                    run_id,
                    summary=f"{subagent_name} run completed",
                    reply_text=reply_text,
                    metadata=metadata or {},
                )
            )
        except Exception as exc:
            logger.warning(
                "subagent runtime complete failed: subagent={} run_id={} err={}",
                subagent_name,
                run_id,
                exc,
            )

    async def _fail_subagent_run(
        self,
        run_id: str | None,
        *,
        error: str,
        subagent_name: str,
    ) -> None:
        if not run_id or self._subagent_runtime_repo is None:
            return
        try:
            await self._subagent_runtime_repo.complete_run(
                SubagentRunResult.failed(
                    run_id,
                    error,
                    summary=f"{subagent_name} run failed",
                )
            )
        except Exception as exc:
            logger.warning(
                "subagent runtime fail failed: subagent={} run_id={} err={}",
                subagent_name,
                run_id,
                exc,
            )

    async def run_turn(
        self,
        session_key: str,
        tenant_key: str,
        message: str,
        *,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        media: list[str] | None = None,
        message_id: str | None = None,
        report_id: str | None = None,
        origin_session_key: str | None = None,
        handoff_contract: dict[str, object] | None = None,
        first_token_agent: Any | None = None,
        on_first_token: Callable[[str], Awaitable[None]] | None = None,
        on_first_token_status: Callable[..., Awaitable[None]] | None = None,
        on_prompt_messages: Callable[[list[Any]], None] | None = None,
        on_attention_packets: Callable[[list[Any]], None] | None = None,
        ingress_id: str | None = None,
        subagent_run_request: SubagentRunRequest | None = None,
        runtime_task_id: str | None = None,
        session_guard: Any | None = None,
        interrupt_event: asyncio.Event | None = None,
    ) -> str:
        """执行单个子智能体回合，并按配置选择性落盘子智能体运行时状态事实。"""
        subagent = self.find_subagent(session_key)
        if subagent is None:
            raise ValueError(f"No subagent registered for session_key={session_key!r}")

        run_id = await self._begin_subagent_run(
            subagent=subagent,
            tenant_key=tenant_key,
            session_key=session_key,
            message=message,
            media=media,
            message_id=message_id,
            report_id=report_id,
            origin_session_key=origin_session_key,
            handoff_contract=handoff_contract,
            ingress_id=ingress_id,
            request=subagent_run_request,
            runtime_task_id=runtime_task_id,
        )
        try:
            reply = await self._run_turn_impl(
                session_key=session_key,
                tenant_key=tenant_key,
                message=message,
                on_token=on_token,
                media=media,
                message_id=message_id,
                report_id=report_id,
                origin_session_key=origin_session_key,
                handoff_contract=handoff_contract,
                first_token_agent=first_token_agent,
                on_first_token=on_first_token,
                on_first_token_status=on_first_token_status,
                on_prompt_messages=on_prompt_messages,
                on_attention_packets=on_attention_packets,
                session_guard=session_guard,
                interrupt_event=interrupt_event,
            )
        except BaseException as exc:
            await self._fail_subagent_run(
                run_id,
                error=str(exc) or exc.__class__.__name__,
                subagent_name=subagent.name,
            )
            raise

        await self._complete_subagent_run(
            run_id,
            subagent_name=subagent.name,
            reply_text=reply,
            metadata={
                "message_id": str(message_id or ""),
                "ingress_id": str(ingress_id or ""),
                "origin_session_key": str(origin_session_key or ""),
            },
        )
        await self._try_dream_wakeup(
            tenant_key=tenant_key,
            session_key=session_key,
            source=subagent.memory_source(),
        )
        return reply

    async def _try_dream_wakeup(
        self, *, tenant_key: str, session_key: str, source: str
    ) -> None:
        if self._dream_wakeup is None:
            return
        try:
            await self._dream_wakeup.try_schedule_for_session(
                tenant_key=tenant_key,
                session_key=session_key,
                source=source,
                reason="subagent turn completed",
            )
        except Exception as exc:
            logger.warning(
                "subagent dream wakeup failed: tenant={} session={} source={} err={}",
                tenant_key,
                session_key,
                source,
                exc,
            )

    async def _run_turn_impl(
        self,
        session_key: str,
        tenant_key: str,
        message: str,
        *,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        media: list[str] | None = None,
        message_id: str | None = None,
        report_id: str | None = None,
        origin_session_key: str | None = None,
        handoff_contract: dict[str, object] | None = None,
        first_token_agent: Any | None = None,
        on_first_token: Callable[[str], Awaitable[None]] | None = None,
        on_first_token_status: Callable[..., Awaitable[None]] | None = None,
        on_prompt_messages: Callable[[list[Any]], None] | None = None,
        on_attention_packets: Callable[[list[Any]], None] | None = None,
        session_guard: Any | None = None,
        interrupt_event: asyncio.Event | None = None,
    ) -> str:
        """执行单轮子 Agent 对话，持久化新消息，返回完整回复文本。

        Args:
            session_key:  子 Agent 会话标识(如 "skin_diary:{tenant_key}")
            tenant_key:   租户标识
            message:      本轮用户消息
            on_token:     流式 token 回调(可选，用于 SSE 实时推送)
            report_id:    可选的深度报告 ID；仅深度报告子 Agent 会消费，
                          其他子 Agent 忽略。缺省时子 Agent 走 latest fallback。
            first_token_agent:
                          可选的旁路 first_token_llm；仅直连 /agent/ingress 传入，
                          后台 subagent_dispatch 不启用。
            on_prompt_messages:
                          可选调试观察回调。每次子 Agent 调用主模型前，
                          收到最终 RuntimeInputItem 列表；生产路径通常不传。
            on_attention_packets:
                          可选调试观察回调。每次子 Agent 实际注入
                          attention packets 时触发；生产路径通常不传。

        Returns:
            完整回复文本(同时已写入 DB)
        """
        subagent = self.find_subagent(session_key)
        if subagent is None:
            raise ValueError(f"No subagent registered for session_key={session_key!r}")

        dispatch_ctx: TurnContext | None = None
        visible_reply = ""
        guard = session_guard if session_guard is not None else self._session_guard
        turn_interrupt_event = (
            interrupt_event if interrupt_event is not None else asyncio.Event()
        )
        session_lock = self._session_store.get_lock(session_key)
        async with session_lock:
            if turn_interrupt_event.is_set():
                raise asyncio.CancelledError(
                    "Subagent turn interrupted before lock acquisition"
                )
            lock_token = ""
            if guard is not None:
                acquired, lock_token = await guard.acquire_session_lock(session_key)
                if not acquired:
                    if lock_token == "redis_lock_unavailable":
                        raise RuntimeError(
                            "分布式会话锁服务不可用，拒绝处理以防集群双写"
                        )
                    raise RuntimeError("当前会话正在处理上一轮消息，请稍候")
                await guard.clear_abort(session_key)
            abort_watcher_task: asyncio.Task | None = None
            try:
                if guard is not None:
                    watch_keys = [session_key]
                    if origin_session_key and origin_session_key not in watch_keys:
                        watch_keys.append(origin_session_key)

                    async def _watch_abort() -> None:
                        try:
                            while not turn_interrupt_event.is_set():
                                await asyncio.sleep(0.25)
                                for wk in watch_keys:
                                    if await guard.is_aborted(wk):
                                        logger.warning(
                                            "subagent_store: detected cluster abort signal for key={} (session={})",
                                            wk,
                                            session_key,
                                        )
                                        turn_interrupt_event.set()
                                        self.interrupt(session_key)
                                        return
                                if guard.is_fencing_lost(session_key):
                                    logger.critical(
                                        "subagent_store: lock lease lost during turn for session={}! Halting immediately!",
                                        session_key,
                                    )
                                    turn_interrupt_event.set()
                                    self.interrupt(session_key)
                                    return
                        except asyncio.CancelledError:
                            pass

                    abort_watcher_task = asyncio.create_task(
                        _watch_abort(), name=f"subagent_abort_watch_{session_key}"
                    )

                # 内存缓存命中检查(对齐 SessionStore)
                now = time.monotonic()
                if (
                    session_key in self._sessions
                    and now - self._last_active.get(session_key, 0) > self._session_ttl
                ):
                    self._evict(session_key)

                if session_key in self._sessions:
                    cached_history, last_consolidated = self._sessions[session_key]
                    history = list(cached_history)
                    logger.info(
                        "subagent session.ready: cache_hit session={} history_n={} active_skills={}",
                        session_key,
                        len(history),
                        self._active_scene_skills.get(session_key) or [],
                    )
                else:
                    stored, last_consolidated = await self._repo.load_messages(
                        tenant_key, session_key
                    )
                    loaded_history = _deserialize_messages(stored)
                    history_offset = min(
                        max(int(last_consolidated or 0), 0), len(loaded_history)
                    )
                    history = loaded_history[history_offset:]
                    last_consolidated = history_offset
                    logger.info(
                        "subagent session.cold: db_loaded session={} history_n={}",
                        session_key,
                        len(history),
                    )

                history, last_consolidated = await self._maybe_compress(
                    subagent=subagent,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    history=history,
                    last_consolidated=last_consolidated,
                )
                messages_before = last_consolidated + len(history)
                messages_before_local = len(history)

                # actual_media 是用户本轮真实上传；model_media 允许子 Agent 在明确
                # 复核历史图时附带最近图片，但不污染 cold_path 的“本轮上传”信号。
                actual_media = list(media or [])
                model_media = await subagent.prepare_turn_media(
                    tenant_key,
                    message=message,
                    media=actual_media,
                )
                # 构建本轮上下文
                context_builder = await subagent.make_context_builder(tenant_key)
                for skill_name in self._active_scene_skills.get(session_key) or []:
                    try:
                        context_builder.activate_skill(skill_name)
                    except Exception as exc:
                        logger.warning(
                            "subagent active scene restore failed: subagent={} tenant={} session={} skill={} err={}",
                            subagent.name,
                            tenant_key,
                            session_key,
                            skill_name,
                            exc,
                        )
                dynamic_context_sections = (
                    await subagent.fetch_dynamic_context_sections(
                        tenant_key,
                        message=message,
                        media=actual_media,
                        report_id=report_id,
                    )
                )
                attention_packets = await subagent.fetch_attention_packets(
                    tenant_key,
                    message=message,
                    media=actual_media,
                    report_id=report_id,
                )
                tool_registry = subagent.make_tool_registry(tenant_key)
                if self._postprocess_runtime is not None:
                    tool_registry.set_runtime_services(self._postprocess_runtime)
                if (
                    self._tool_cache is not None
                    and hasattr(tool_registry, "_execution_runtime")
                    and tool_registry._execution_runtime is not None
                ):
                    tool_registry._execution_runtime._tool_cache = self._tool_cache

                # 为工具注入租户上下文(支持 set_context() 协议)
                for tool in tool_registry.tools:
                    tool._tenant_key = tenant_key
                    tool._session_key = session_key
                    tool._origin_session_key = origin_session_key
                    tool._query = message
                    tool._media = actual_media
                    tool._message_id = message_id
                    tool._report_id = report_id
                    if hasattr(tool, "set_context"):
                        tool.set_context(
                            tenant_key=tenant_key,
                            session_key=session_key,
                            origin_session_key=origin_session_key,
                            query=message,
                            media=actual_media,
                            message_id=message_id,
                            context_builder=context_builder,
                            handoff_contract=handoff_contract,
                        )

                async def _on_token(token: str) -> None:
                    if turn_interrupt_event.is_set():
                        raise asyncio.CancelledError(
                            "Subagent streaming aborted via interrupt_event"
                        )
                    if guard is not None:
                        if await guard.is_aborted(session_key) or (
                            origin_session_key
                            and await guard.is_aborted(origin_session_key)
                        ):
                            turn_interrupt_event.set()
                            self.interrupt(session_key)
                            raise asyncio.CancelledError(
                                "Subagent streaming aborted via cluster abort signal"
                            )
                        if guard.is_fencing_lost(session_key):
                            turn_interrupt_event.set()
                            self.interrupt(session_key)
                            raise asyncio.CancelledError(
                                "Subagent session lock lease lost (fencing violation)"
                            )
                    visible_token = token
                    if on_token is not None:
                        await on_token(visible_token)
                    # 来自 /agent/ingress 的前台调用已通过 on_token 实时流式推送；
                    # 后台调用方亦可通过自定义回调接收进度分片事件。
                    if on_token is None and self._publish_fn is not None:
                        await self._publish_fn(
                            tenant_key,
                            session_key,
                            {
                                "type": "chunk",
                                "source": "subagent",
                                "subagent": subagent.name,
                                "data": {"text": visible_token},
                            },
                        )

                self._active_interrupt_events[session_key] = turn_interrupt_event

                def _register_loop(loop_obj: Any) -> None:
                    self._active_loops[session_key] = loop_obj

                # 执行单轮 ReactLoop
                updated_history, reply = await self._runner.run_turn(
                    message=message,
                    history=history,
                    context_builder=context_builder,
                    tool_registry=tool_registry,
                    dynamic_context_sections=dynamic_context_sections,
                    media=actual_media,
                    model_media=model_media,
                    persist_user_input=True,
                    on_token=_on_token,
                    consolidated_from=0,
                    history_offset=last_consolidated,
                    attention_packets=attention_packets,
                    context_metadata={
                        "tenant_key": tenant_key,
                        "session_key": session_key,
                        "message_id": message_id,
                        "report_id": report_id,
                        "origin_session_key": origin_session_key,
                        "handoff_contract": handoff_contract or {},
                        "subagent": subagent.name,
                        "image_just_uploaded": bool(actual_media),
                        "media": actual_media,
                    },
                    on_prompt_messages=on_prompt_messages,
                    on_attention_packets=on_attention_packets,
                    interrupt_event=turn_interrupt_event,
                    on_loop_created=_register_loop,
                )

                if guard is not None and guard.is_fencing_lost(session_key):
                    logger.critical(
                        "FENCING BREACH: lock lease lost during subagent turn execution for session={}! REFUSING to write turn to DB!",
                        session_key,
                    )
                    raise RuntimeError(
                        "Fencing violation: lock lease lost before subagent append_messages"
                    )
                if turn_interrupt_event.is_set() or (
                    guard is not None
                    and (
                        await guard.is_aborted(session_key)
                        or (
                            origin_session_key
                            and await guard.is_aborted(origin_session_key)
                        )
                    )
                ):
                    logger.warning(
                        "subagent_store: turn aborted before DB persistence for session={}; skipping append_messages",
                        session_key,
                    )
                    raise asyncio.CancelledError(
                        "Subagent turn aborted before persistence"
                    )

                visible_reply = reply

                # 持久化：只要 ReactLoop 追加了新消息就落库(哪怕只有 user message / 失败轮)。
                # ReactLoop.run() 会在入口立即追加 UserMessage，所以 new_msgs 在成功轮、
                # 空回复轮、异常轮都可能非空。
                all_serialized = _serialize_messages(updated_history)
                new_message_objects = updated_history[messages_before_local:]
                self._project_tool_cards(
                    new_message_objects,
                    tenant_key=tenant_key,
                    origin_session_key=origin_session_key,
                )
                postprocess_hints = _extract_postprocess_hints(new_message_objects)
                new_msgs = all_serialized[messages_before_local:]
                if new_msgs:
                    try:
                        await self._repo.append_messages(
                            tenant_key,
                            session_key,
                            new_msgs,
                            start_seq=messages_before,
                            last_consolidated=last_consolidated,
                        )
                    except Exception as exc:
                        logger.warning("SubagentStore.append_messages failed: {}", exc)

                # 回写内存缓存(DB 落库后再更新，保证一致性)
                self._sessions[session_key] = (updated_history, last_consolidated)
                active_skill_names = list(
                    getattr(context_builder, "active_skill_names", []) or []
                )
                if active_skill_names:
                    self._active_scene_skills[session_key] = active_skill_names
                else:
                    self._active_scene_skills.pop(session_key, None)
                self._last_active[session_key] = time.monotonic()

                # Dispatch：只有 assistant 可见回复才触发 post-turn 副作用。
                # first_token opener 已经展示给用户时，也应作为本轮 assistant_reply 的前缀。
                if visible_reply:
                    dispatch_ctx = TurnContext(
                        tenant_key=tenant_key,
                        session_key=session_key,
                        user_message=message,
                        assistant_reply=visible_reply,
                        media=actual_media,
                        main_assistant_reply=reply,
                        postprocess_hints=postprocess_hints,
                    )
                    try:
                        await subagent.on_turn_completed(dispatch_ctx)
                    except Exception as exc:
                        logger.warning(
                            "subagent on_turn_completed failed: subagent={} tenant={} session={} err={}",
                            subagent.name,
                            tenant_key,
                            session_key,
                            exc,
                        )
            finally:
                if abort_watcher_task is not None and not abort_watcher_task.done():
                    abort_watcher_task.cancel()
                self._active_loops.pop(session_key, None)
                self._active_interrupt_events.pop(session_key, None)
                if guard is not None and lock_token:
                    await guard.release_session_lock(session_key, lock_token)

        if dispatch_ctx is not None:
            # 三档优先级(从最优到 fallback)：
            #   1. effects.dispatch() 自定义副作用 —— 当前未注入，预留扩展点
            #   2. runtime task queue —— 生产路径走这一档：post-turn 任务进
            #      agent_runtime_tasks，失败可重试、admin 可见
            #   3. asyncio.create_task fire-and-forget —— 兜底降级，仅在未注入
            #      runtime 时走(生产环境必然注入，不会走)；保留给本地调试或
            #      未来新子 Agent 迁移期的过渡形态
            effects = subagent.make_post_turn_effects()
            if effects is not None:
                for item in await effects.dispatch(dispatch_ctx):
                    if item.ok:
                        logger.info(
                            "subagent post-turn queued: subagent={} type={} stream={} "
                            "tenant={} session={} queue_id={}",
                            subagent.name,
                            item.task_type,
                            item.stream,
                            tenant_key,
                            session_key,
                            item.queue_id,
                        )
                    else:
                        logger.warning(
                            "subagent post-turn dispatch failed: subagent={} type={} "
                            "stream={} tenant={} session={} err={}",
                            subagent.name,
                            item.task_type,
                            item.stream,
                            tenant_key,
                            session_key,
                            item.error,
                        )
            elif self._postprocess_runtime is not None:
                await self._enqueue_post_turn_tasks(subagent, dispatch_ctx)
            else:
                postprocess_hook = subagent.make_postprocess_hook()
                if postprocess_hook is not None:
                    self._submit_fallback_hook("postprocess", tenant_key, postprocess_hook, dispatch_ctx)

                cold_path_hook = subagent.make_cold_path_hook()
                if cold_path_hook is not None:
                    self._submit_fallback_hook("cold_path", tenant_key, cold_path_hook, dispatch_ctx)

        if on_token is None and self._publish_fn is not None:
            await self._publish_fn(
                tenant_key,
                session_key,
                {
                    "type": "done",
                    "source": "subagent",
                    "subagent": subagent.name,
                    "data": {"current_state": subagent.name},
                },
            )

        return visible_reply

    async def _maybe_compress(
        self,
        *,
        subagent: SubagentBase,
        tenant_key: str,
        session_key: str,
        history: list,
        last_consolidated: int,
    ) -> tuple[list, int]:
        """对子 Agent 历史做与主 Agent 对齐的 pre-turn compression。"""
        if self._compressor is None:
            return history, last_consolidated

        result = await self._compressor.compress_window(history)
        if not result.changed:
            return history, last_consolidated

        dropped_messages = result.dropped
        old_ptr = last_consolidated
        new_ptr = last_consolidated + result.dropped_count

        try:
            await self._repo.update_consolidated(tenant_key, session_key, new_ptr)
        except Exception as exc:
            logger.warning("SubagentStore.update_consolidated failed: {}", exc)
            return history, last_consolidated

        extractor = self._memory_extractors.get(subagent.memory_source())
        if extractor is not None and dropped_messages:
            ledger = await self._create_memory_ledger(
                tenant_key=tenant_key,
                session_key=session_key,
                source=subagent.memory_source(),
                dropped_messages=dropped_messages,
                last_consolidated_from=old_ptr,
                last_consolidated_to=new_ptr,
                tokens_before=result.tokens_before,
                tokens_after=result.tokens_after,
            )
            try:
                await extractor(
                    tenant_key,
                    dropped_messages,
                    session_key=session_key,
                    ledger_id=ledger.ledger_id if ledger else None,
                    last_consolidated_from=old_ptr,
                    last_consolidated_to=new_ptr,
                    message_seq_start=old_ptr,
                    message_seq_end=max(old_ptr, new_ptr - 1),
                    trigger_type="context_compression",
                    tokens_before=result.tokens_before,
                    tokens_after=result.tokens_after,
                )
            except Exception as exc:
                logger.warning("SubagentStore.memory_extract enqueue failed: {}", exc)

        logger.info(
            "subagent maybe_compress: subagent={} tenant={} session={} dropped={} new_ptr={}",
            subagent.name,
            tenant_key,
            session_key,
            result.dropped_count,
            new_ptr,
        )
        return result.current, new_ptr

    async def _create_memory_ledger(
        self,
        *,
        tenant_key: str,
        session_key: str,
        source: str,
        dropped_messages: list,
        last_consolidated_from: int,
        last_consolidated_to: int,
        tokens_before: int,
        tokens_after: int,
    ) -> MemoryLedgerRecord | None:
        if self._memory_ledger_store is None or not dropped_messages:
            return None
        source_chunk = _serialize_messages(dropped_messages)
        try:
            return await self._memory_ledger_store.create_ledger(
                MemoryLedgerRecord(
                    tenant_key=tenant_key,
                    session_key=session_key,
                    source=source,
                    trigger_type="context_compression",
                    last_consolidated_from=last_consolidated_from,
                    last_consolidated_to=last_consolidated_to,
                    message_seq_start=last_consolidated_from,
                    message_seq_end=max(
                        last_consolidated_from, last_consolidated_to - 1
                    ),
                    dropped_count=len(dropped_messages),
                    tokens_before=tokens_before,
                    tokens_after=tokens_after,
                    source_chunk=source_chunk,
                    source_chunk_hash=_source_chunk_hash(source_chunk),
                )
            )
        except Exception as exc:
            logger.warning(
                "subagent memory ledger create failed tenant={} session={} source={} err={}",
                tenant_key,
                session_key,
                source,
                exc,
            )
            return None

    async def _enqueue_post_turn_tasks(
        self, subagent: SubagentBase, ctx: TurnContext
    ) -> None:
        """把子 Agent 的 post-turn 副作用入队到 runtime。"""
        assert self._postprocess_runtime is not None

        payload = {
            "tenant_key": ctx.tenant_key,
            "session_key": ctx.session_key,
            "user_message": ctx.user_message,
            "assistant_reply": ctx.assistant_reply,
            "media": list(ctx.media or []),
            "first_token_reply": ctx.first_token_reply,
            "main_assistant_reply": ctx.main_assistant_reply or ctx.assistant_reply,
            "postprocess_hints": list(ctx.postprocess_hints or []),
        }
        tasks: list[TaskEnvelope] = []
        if subagent.make_postprocess_hook() is not None:
            tasks.append(
                TaskEnvelope(
                    task_type=f"{subagent.name}_postprocess",
                    payload=payload,
                    stream=MojingTaskStream.POSTPROCESS,
                    tenant_key=ctx.tenant_key,
                    session_key=ctx.session_key,
                    scope_key=f"postprocess:{ctx.tenant_key}:USER.md",
                    service_role="mojing:subagent-post-turn",
                )
            )
        # 子 Agent 的输出是执行事实，不再独立写全局 obligation ledger。
        # 全局待办由主会话 cold path 统一维护，避免子会话把“正在生成中”
        # 这类通知文本再次解释成新的待办。
        if not tasks:
            return

        results = await asyncio.gather(
            *[self._postprocess_runtime.submit_task(task) for task in tasks],
            return_exceptions=True,
        )
        for task, result in zip(tasks, results):
            if isinstance(result, Exception):
                logger.warning(
                    "subagent post-turn enqueue failed: subagent={} type={} tenant={} session={} err={}",
                    subagent.name,
                    task.task_type,
                    ctx.tenant_key,
                    ctx.session_key,
                    result,
                )
            else:
                logger.info(
                    "subagent post-turn queued: subagent={} type={} tenant={} session={} queue_id={}",
                    subagent.name,
                    task.task_type,
                    ctx.tenant_key,
                    ctx.session_key,
                    result,
                )


# ------------------------------------------------------------------
# 消息序列化辅助(与 SessionStore 保持一致)
# ------------------------------------------------------------------


def _serialize_messages(messages: list) -> list[dict]:
    result = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            result.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            if msg.tool_calls:
                serialized_tcs = []
                for tc in msg.tool_calls:
                    if isinstance(tc, dict):
                        tc_id = tc.get("id") or ""
                        tc_name = (
                            tc.get("name")
                            or (tc.get("function") or {}).get("name")
                            or ""
                        )
                        tc_args = (
                            tc.get("arguments")
                            if "arguments" in tc
                            else tc.get("args", {})
                        )
                    else:
                        tc_id = getattr(tc, "id", "")
                        tc_name = getattr(tc, "name", "")
                        tc_args = getattr(tc, "arguments", {})
                    serialized_tcs.append(
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {"name": tc_name, "arguments": tc_args},
                        }
                    )
                result.append(
                    {
                        "role": "assistant",
                        "content": msg.content,
                        "tool_calls": serialized_tcs,
                    }
                )
            else:
                result.append({"role": "assistant", "content": msg.content})
        elif isinstance(msg, ToolResultMessage):
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": getattr(msg, "call_id", None)
                    or getattr(msg, "tool_call_id", "")
                    or "",
                    "content": msg.content,
                }
            )
    return result


def _source_chunk_hash(messages: list[dict]) -> str:
    raw = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _compact_objective(message: str, *, limit: int = 240) -> str:
    text = " ".join(str(message or "").split()).strip()
    if not text:
        return "subagent turn"
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def _extract_postprocess_hints(messages: list) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, ToolResultMessage):
            continue
        try:
            payload = json.loads(msg.content or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        hint = payload.get("postprocess_hint") if isinstance(payload, dict) else None
        if isinstance(hint, dict):
            hints.append(hint)
    return hints


def _deserialize_messages(openai_msgs: list[dict]) -> list:
    result = []
    for msg in openai_msgs:
        role = msg.get("role", "")
        if role == "user":
            result.append(UserMessage(content=msg.get("content") or ""))
        elif role == "assistant":
            tool_calls = []
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                norm_args = normalize_tool_arguments(
                    tc.get("args") if "args" in tc else fn.get("arguments")
                )
                if not isinstance(norm_args, dict):
                    norm_args = {}
                tool_calls.append(
                    {
                        "id": str(tc.get("id") or ""),
                        "name": str(tc.get("name") or fn.get("name") or ""),
                        "args": norm_args,
                    }
                )
            result.append(
                AssistantMessage(
                    content=msg.get("content") or "",
                    tool_calls=tool_calls,
                )
            )
        elif role == "tool":
            result.append(
                ToolResultMessage(
                    tool_call_id=msg.get("tool_call_id") or "",
                    content=msg.get("content") or "",
                )
            )
    return result
