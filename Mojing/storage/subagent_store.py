"""SubagentStore — 持久化子 Agent 会话的入口。

职责：
  - 根据 session_key 前缀路由到对应的 SubagentBase 实现
  - 从 SessionRepository（nb_session_messages）加载历史记录
  - 调用 SubagentRunner 执行单轮对话
  - 将新消息写回 SessionRepository

不负责：
  - LLM 实例管理（由构造参数传入）
  - 子 Agent 类型注册（由调用方在构造时传入 subagents 列表）
  - SSE 格式化（on_token 回调由调用方提供）

每次 run_turn() 调用都会：
  1. 重新从 DB 加载最新历史（不内存缓存）
  2. 必要时同步推进 last_consolidated（压缩工作窗口）
  3. 调用 subagent.make_context_builder() 构建上下文（含最新分析数据）
  4. 通过 SubagentRunner 执行 ReactLoop
  5. 将本轮新消息追加到 DB

消息持久化复用 SessionRepository（nb_session_messages 表），
通过不同的 session_key 前缀与主 Agent 隔离。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from loguru import logger

from simpleclaw.context.compressor import ContextCompressor
from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.harness.hooks import TurnContext
from simpleclaw.llm.base import LLMProvider
from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.subagent.base import SubagentBase
from simpleclaw.subagent.runner import SubagentRunner

from Mojing.runtime.streams import MojingTaskStream
from Mojing.storage.session_repo import SessionRepository

if TYPE_CHECKING:
    from simpleclaw.runtime.services import RuntimeServices
    from Mojing.agent.memory_extract import ExtractCallback
    from Mojing.storage.session_store import SessionStore


class SubagentStore:
    """子 Agent 会话的持久化执行入口。"""

    def __init__(
        self,
        llm: LLMProvider,
        subagents: list[SubagentBase],
        session_repo: SessionRepository,
        session_store: "SessionStore",
        postprocess_runtime: "RuntimeServices | None" = None,
        compressor: ContextCompressor | None = None,
        memory_extractors: dict[str, "ExtractCallback"] | None = None,
        publish_fn: Callable[[str, str, dict[str, Any]], Awaitable[int]] | None = None,
    ) -> None:
        self._runner = SubagentRunner(llm)
        self._subagents: list[SubagentBase] = subagents
        self._repo = session_repo
        self._session_store = session_store
        self._postprocess_runtime = postprocess_runtime
        self._compressor = compressor
        self._memory_extractors = memory_extractors or {}
        self._publish_fn = publish_fn

    def find_subagent(self, session_key: str) -> SubagentBase | None:
        """根据 session_key 找到对应的子 Agent 类型，无匹配返回 None。"""
        for agent in self._subagents:
            if agent.matches(session_key):
                return agent
        return None

    async def run_turn(
        self,
        session_key: str,
        tenant_key: str,
        message: str,
        *,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        media: list[str] | None = None,
        message_id: str | None = None,
    ) -> str:
        """执行单轮子 Agent 对话，持久化新消息，返回完整回复文本。

        Args:
            session_key:  子 Agent 会话标识（如 "skin_diary:{tenant_key}"）
            tenant_key:   租户标识
            message:      本轮用户消息
            on_token:     流式 token 回调（可选，用于 SSE 实时推送）

        Returns:
            完整回复文本（同时已写入 DB）
        """
        subagent = self.find_subagent(session_key)
        if subagent is None:
            raise ValueError(f"No subagent registered for session_key={session_key!r}")

        dispatch_ctx: TurnContext | None = None
        session_lock = self._session_store.get_lock(session_key)
        async with session_lock:
            # 从 DB 加载消息历史
            stored, last_consolidated = await self._repo.load_messages(tenant_key, session_key)
            history = _deserialize_messages(stored)
            last_consolidated = await self._maybe_compress(
                subagent=subagent,
                tenant_key=tenant_key,
                session_key=session_key,
                history=history,
                last_consolidated=last_consolidated,
            )
            messages_before = len(history)

            # 构建本轮上下文。actual_media 是用户本轮真实上传；model_media 允许
            # 子 Agent 在明确复核历史图时附带最近图片，但不应污染 cold_path 的
            # “本轮上传”系统信号。
            actual_media = list(media or [])
            model_media = await subagent.prepare_turn_media(
                tenant_key,
                message=message,
                media=actual_media,
            )
            context_builder = await subagent.make_context_builder(tenant_key)
            dynamic_sections = await subagent.fetch_turn_dynamic_sections(
                tenant_key,
                message=message,
                media=actual_media,
            )
            reminder = await subagent.fetch_reminder(tenant_key)
            tool_registry = subagent.make_tool_registry(tenant_key)

            # 为工具注入租户上下文（支持 set_context() 协议）
            for tool in tool_registry._tools.values():
                if hasattr(tool, "set_context"):
                    tool.set_context(
                        tenant_key=tenant_key,
                        session_key=session_key,
                        query=message,
                        media=actual_media,
                        message_id=message_id,
                    )

            async def _on_token(token: str) -> None:
                if on_token is not None:
                    await on_token(token)
                # Direct /agent/chat calls already stream tokens through on_token.
                # EventHub is only for background subagent_dispatch output.
                if on_token is None and self._publish_fn is not None:
                    await self._publish_fn(
                        tenant_key,
                        session_key,
                        {
                            "type": "chunk",
                            "source": "subagent",
                            "subagent": subagent.name,
                            "data": {"text": token},
                        },
                    )

            # 执行单轮 ReactLoop
            updated_history, reply = await self._runner.run_turn(
                message=message,
                history=history,
                context_builder=context_builder,
                tool_registry=tool_registry,
                dynamic_sections=dynamic_sections,
                reminder=reminder,
                media=actual_media,
                model_media=model_media,
                on_token=_on_token,
                consolidated_from=last_consolidated,
            )

            # 持久化：只要 ReactLoop 追加了新消息就落库（哪怕只有 user message / 失败轮）。
            # ReactLoop.run() 会在入口立即追加 UserMessage，所以 new_msgs 在成功轮、
            # 空回复轮、异常轮都可能非空。
            all_serialized = _serialize_messages(updated_history)
            new_message_objects = updated_history[messages_before:]
            postprocess_hints = _extract_postprocess_hints(new_message_objects)
            new_msgs = all_serialized[messages_before:]
            if new_msgs:
                try:
                    await self._repo.append_messages(
                        tenant_key, session_key, new_msgs,
                        start_seq=messages_before,
                        last_consolidated=last_consolidated,
                    )
                except Exception as exc:
                    logger.warning("SubagentStore.append_messages failed: {}", exc)

            # Dispatch：只有 assistant 实质回复才触发 post-turn 副作用。
            # 与主 Agent 的 `if reply_parts:` 严格对齐 — `new_msgs` 非空只说明进过 loop，
            # 不足以判定本轮是否真的有产出。空回复 / 异常轮不应污染 USER.md 或 topic 状态。
            if reply:
                dispatch_ctx = TurnContext(
                    tenant_key=tenant_key,
                    session_key=session_key,
                    user_message=message,
                    assistant_reply=reply,
                    media=actual_media,
                    postprocess_hints=postprocess_hints,
                )
                try:
                    await subagent.on_turn_completed(dispatch_ctx)
                except Exception as exc:
                    logger.warning(
                        "subagent on_turn_completed failed: subagent={} tenant={} session={} err={}",
                        subagent.name, tenant_key, session_key, exc,
                    )

        if dispatch_ctx is not None:
            # 三档优先级（从最优到 fallback）：
            #   1. effects.dispatch() 自定义副作用 —— 当前未注入，预留扩展点
            #   2. runtime task queue —— 生产路径走这一档：post-turn 任务进
            #      nb_runtime_tasks，失败可重试、admin 可见
            #   3. asyncio.create_task fire-and-forget —— 兜底降级，仅在未注入
            #      runtime 时走（生产环境必然注入，不会走）；保留给本地调试或
            #      未来新子 Agent 迁移期的过渡形态
            effects = subagent.make_post_turn_effects()
            if effects is not None:
                for item in await effects.dispatch(dispatch_ctx):
                    if item.ok:
                        logger.info(
                            "subagent post-turn queued: subagent={} type={} stream={} "
                            "tenant={} session={} queue_id={}",
                            subagent.name, item.task_type, item.stream,
                            tenant_key, session_key, item.queue_id,
                        )
                    else:
                        logger.warning(
                            "subagent post-turn dispatch failed: subagent={} type={} "
                            "stream={} tenant={} session={} err={}",
                            subagent.name, item.task_type, item.stream,
                            tenant_key, session_key, item.error,
                        )
            elif self._postprocess_runtime is not None:
                await self._enqueue_post_turn_tasks(subagent, dispatch_ctx)
            else:
                postprocess_hook = subagent.make_postprocess_hook()
                if postprocess_hook is not None:
                    asyncio.create_task(postprocess_hook.on_turn_end(dispatch_ctx))

                cold_path_hook = subagent.make_cold_path_hook()
                if cold_path_hook is not None:
                    asyncio.create_task(cold_path_hook.on_turn_end(dispatch_ctx))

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

        return reply

    async def _maybe_compress(
        self,
        *,
        subagent: SubagentBase,
        tenant_key: str,
        session_key: str,
        history: list,
        last_consolidated: int,
    ) -> int:
        """对子 Agent 历史做与主 Agent 对齐的 pre-turn compression。"""
        if self._compressor is None:
            return last_consolidated

        active = history[last_consolidated:]
        compressed = await self._compressor.maybe_compress(active)
        if compressed is active:
            return last_consolidated

        dropped_count = len(active) - len(compressed)
        dropped_messages = active[:dropped_count]
        new_ptr = last_consolidated + dropped_count

        try:
            await self._repo.update_consolidated(tenant_key, session_key, new_ptr)
        except Exception as exc:
            logger.warning("SubagentStore.update_consolidated failed: {}", exc)
            return last_consolidated

        extractor = self._memory_extractors.get(subagent.memory_source())
        if extractor is not None and dropped_messages:
            try:
                await extractor(tenant_key, dropped_messages)
            except Exception as exc:
                logger.warning("SubagentStore.memory_extract enqueue failed: {}", exc)

        logger.info(
            "subagent maybe_compress: subagent={} tenant={} session={} dropped={} new_ptr={}",
            subagent.name, tenant_key, session_key, dropped_count, new_ptr,
        )
        return new_ptr

    async def _enqueue_post_turn_tasks(self, subagent: SubagentBase, ctx: TurnContext) -> None:
        """把子 Agent 的 post-turn 副作用入队到 runtime。"""
        assert self._postprocess_runtime is not None

        payload = {
            "tenant_key": ctx.tenant_key,
            "session_key": ctx.session_key,
            "user_message": ctx.user_message,
            "assistant_reply": ctx.assistant_reply,
            "media": list(ctx.media or []),
            "postprocess_hints": list(ctx.postprocess_hints or []),
        }
        tasks: list[TaskEnvelope] = []
        if subagent.make_postprocess_hook() is not None:
            tasks.append(TaskEnvelope(
                task_type=f"{subagent.name}_postprocess",
                payload=payload,
                stream=MojingTaskStream.POSTPROCESS,
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                scope_key=f"postprocess:{ctx.tenant_key}:USER.md",
                service_role="mojing:subagent-post-turn",
            ))
        if subagent.make_cold_path_hook() is not None:
            tasks.append(TaskEnvelope(
                task_type=f"{subagent.name}_structured_memory",
                payload=payload,
                stream=MojingTaskStream.TOPIC_TRACKING,
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                scope_key=f"topic_tracking:{ctx.session_key}",
                service_role="mojing:subagent-post-turn",
            ))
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
                    subagent.name, task.task_type, ctx.tenant_key, ctx.session_key, result,
                )
            else:
                logger.info(
                    "subagent post-turn queued: subagent={} type={} tenant={} session={} queue_id={}",
                    subagent.name, task.task_type, ctx.tenant_key, ctx.session_key, result,
                )


# ------------------------------------------------------------------
# 消息序列化辅助（与 SessionStore 保持一致）
# ------------------------------------------------------------------

def _serialize_messages(messages: list) -> list[dict]:
    result = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            result.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            if msg.tool_calls:
                result.append({
                    "role": "assistant",
                    "content": msg.content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in msg.tool_calls
                    ],
                })
            else:
                result.append({"role": "assistant", "content": msg.content})
        elif isinstance(msg, ToolResultMessage):
            result.append({
                "role": "tool",
                "tool_call_id": msg.call_id,
                "content": msg.content,
            })
    return result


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
                tool_calls.append(ToolCall(
                    id=tc.get("id") or "",
                    name=fn.get("name") or "",
                    arguments=fn.get("arguments") or {},
                ))
            result.append(AssistantMessage(
                content=msg.get("content") or "",
                tool_calls=tool_calls,
            ))
        elif role == "tool":
            result.append(ToolResultMessage(
                call_id=msg.get("tool_call_id") or "",
                content=msg.get("content") or "",
            ))
    return result
