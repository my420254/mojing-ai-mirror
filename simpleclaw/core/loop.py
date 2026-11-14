"""ReactLoop — Agent 的核心执行引擎。

ReAct 模式
----------
  1. 使用当前消息历史调用 LLM
  2. 将文本 token 实时流式传输给调用方(前端)
  3. 收集 LLM 响应中的工具调用
  4. 执行与循环耦合的工具(needs_followup=True),将结果注入历史记录
  5. 将与循环解耦的工具(needs_followup=False)以后台任务方式触发 — 不注入结果
  6. 如果存在耦合工具调用 → 回到步骤 1
  7. 如果没有耦合工具调用 → yield DoneEvent 并停止

循环本身不关心所使用的 LLM 是什么,也不关心任何工具的内部实现。
它只通过 Messages、Chunks 和 Events 进行通信。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from simpleclaw.context.compressor import ContextCompressionEvent
from simpleclaw.core.events import (
    DoneEvent,
    ErrorEvent,
    Event,
    TextEvent,
    ToolResultEvent,
)
from simpleclaw.core.messages import (
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk
from simpleclaw.runtime.items import (
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
    assistant_message_to_runtime_items,
    chat_content_to_runtime,
)
from simpleclaw.safety.untrusted import (
    MAX_TOOL_OUTPUT_CHARS_FOR_LLM,
    fence_untrusted,
    truncate_tool_output_for_llm,
)
from simpleclaw.tools.base import compute_tool_call_fingerprint
from simpleclaw.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from simpleclaw.context.builder import ContextBuilder
    from simpleclaw.context.compressor import ContextCompressor
    from simpleclaw.context.providers import AttentionPacket, ContextSection

_DEFAULT_MAX_ITERATIONS = 20
ContextCompressionCallback = Callable[[ContextCompressionEvent], Awaitable[None] | None]


async def _stream_until_interrupted(
    stream: AsyncIterator[Any],
    interrupt_event: asyncio.Event | None,
) -> AsyncIterator[Any]:
    """Yield one LLM stream until a cooperative turn interrupt arrives."""
    if interrupt_event is None:
        async for chunk in stream:
            yield chunk
        return

    iterator = stream.__aiter__()
    exhausted = False
    interrupt_task = asyncio.create_task(interrupt_event.wait())
    try:
        while True:
            if interrupt_event.is_set():
                raise asyncio.CancelledError
            next_task = asyncio.ensure_future(iterator.__anext__())
            try:
                done, _ = await asyncio.wait(
                    {next_task, interrupt_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if interrupt_task in done and interrupt_event.is_set():
                    raise asyncio.CancelledError
                try:
                    chunk = next_task.result()
                except StopAsyncIteration:
                    exhausted = True
                    return
                yield chunk
            finally:
                if not next_task.done():
                    next_task.cancel()
                    await asyncio.gather(next_task, return_exceptions=True)
    finally:
        if not interrupt_task.done():
            interrupt_task.cancel()
        await asyncio.gather(interrupt_task, return_exceptions=True)
        if not exhausted:
            close = getattr(iterator, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception as exc:
                    logger.debug("LLM stream close failed after interrupt: {}", exc)


class ReactLoop:
    """核心 ReAct 执行循环。"""

    def __init__(
        self,
        llm: LLMProvider,
        tool_registry: ToolRegistry,
        *,
        max_iterations: int = _DEFAULT_MAX_ITERATIONS,
        system_prompt: str | None = None,
        context_builder: ContextBuilder | None = None,
        compressor: ContextCompressor | None = None,
        on_context_compressed: ContextCompressionCallback | None = None,
    ) -> None:
        self.llm = llm
        self.tool_registry = tool_registry
        self.max_iterations = max_iterations
        self.system_prompt = system_prompt
        self.context_builder = context_builder
        self.compressor = compressor
        self.on_context_compressed = on_context_compressed
        self.messages: list = []  # list[Message],宽松类型以避免循环导入

        # history_offset 是 messages[0] 对应的全局消息序号。
        # messages 只保留当前热态窗口；被裁剪掉的前缀由 history_offset 记录。
        self.history_offset: int = 0
        # consolidated_from 作为旧调用方兼容字段保留。若外部仍设置它,
        # ReactLoop 会在下一次模型调用前把该前缀真实裁剪到 history_offset。
        self.consolidated_from: int = 0
        # 每轮在 run() 中设置的状态 — 单线程异步下安全

        # 1. 本轮记忆检索词 / 意图路由词：
        #    不传时默认等于 user_input。专门传给 EvidenceAttentionProvider 和 Memory 模块,
        #    用来判断用户是否要查历史照片/历史档案,以及从长期记忆账本里捞出相关的用户画像。
        self._current_query: str = ""

        # 2. 本轮用户输入的原始文本(用户这轮说的原话)。
        self._current_user_input: str = ""

        # 3. 仅本轮大模型可见的临时图片(如：复核时临时调出 7 天前的历史老照片做对比,不重复入库)。
        self._current_model_media: list[str] | None = None

        # 4. 本轮动态拼装的背景片段(如：从长期记忆 Memory 捞出来的用户肤质档案、当前时间状态)。
        self._current_dynamic_context_sections: list[ContextSection] | None = None

        # 5. 本轮高优先级注意力包(如：“用户要查历史图片,先调 retrieve_evidence”、“用户点了确认卡片,必须调工具写入”)。
        self._current_attention_packets: list[AttentionPacket] | None = None

        # 6. 本轮业务元数据(tenant_key 租户、session_key 会话、device_id 硬件号等透传标识)。
        self._current_context_metadata: dict | None = None
        self._background_tasks: set[asyncio.Task[Any]] = set()

    async def wait_background_tasks(self, timeout: float = 2.0) -> None:
        """等待并清理仍在进行中的后台解耦任务。"""
        pending = [t for t in self._background_tasks if not t.done()]
        if not pending:
            return
        done, not_done = await asyncio.wait(pending, timeout=max(0.0, timeout))
        if not_done:
            for t in not_done:
                t.cancel()
            await asyncio.gather(*not_done, return_exceptions=True)
        for t in done:
            try:
                t.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("background task failed: {}", exc)

    # ------------------------------------------------------------------
    # 公共接口
    # ------------------------------------------------------------------

    async def run(
        self,
        user_input: str,
        *,
        query: str | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        persist_user_input: bool = True,
        dynamic_context_sections: list[ContextSection] | None = None,
        attention_packets: list[AttentionPacket] | None = None,
        context_metadata: dict | None = None,
        interrupt_event: asyncio.Event | None = None,
    ) -> AsyncIterator[Event]:
        """执行一轮用户对话,持续 yield 事件直到 DoneEvent 或 ErrorEvent。

        Args:
            user_input:       本轮用户输入的消息。
            query:            本轮检索 query；不传时默认等于 user_input。
            media:            本轮用户真实上传的图片 URL / data URI,会持久化到消息历史。
            model_media:      仅本轮模型可见的图片列表；用于系统附加历史复核图。
                              若为 None,则默认等于 media。该字段不会写入持久化历史。
            persist_user_input: 是否把 user_input 追加到可持久化历史中。
            dynamic_context_sections:
                              本轮结构化动态上下文,供 ContextBuilder 渲染。
            attention_packets:      本轮结构化注意力包,供 ContextBuilder 渲染。
            context_metadata:       provider 可读的元数据,框架不解释业务含义。
            interrupt_event:        被置位时中止正在进行的 LLM 流,并按工具阶段/类型释放旧 turn：
                                    未提交的后台任务不再提交；已提交的后台任务和已发出的写命令
                                    在后台继续,旧 turn 不再等待；普通只读查询取消或放弃等待。
        """
        self.begin_turn(
            user_input,
            query=query,
            media=media,
            model_media=model_media,
            persist_user_input=persist_user_input,
            dynamic_context_sections=dynamic_context_sections,
            attention_packets=attention_packets,
            context_metadata=context_metadata,
        )
        try:
            async for event in self._react(interrupt_event=interrupt_event):
                yield event
        except Exception as exc:
            yield ErrorEvent(message=str(exc))

    def begin_turn(
        self,
        user_input: str,
        *,
        query: str | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        persist_user_input: bool = True,
        dynamic_context_sections: list[ContextSection] | None = None,
        attention_packets: list[AttentionPacket] | None = None,
        context_metadata: dict | None = None,
    ) -> None:
        """Prepare per-turn ephemeral state before running ReAct steps."""
        if persist_user_input:
            self.messages.append(UserMessage(_build_user_content(user_input, media)))
        self._current_user_input = user_input
        self._current_query = query if query is not None else user_input
        self._current_model_media = (
            list(model_media) if model_media is not None else None
        )
        self._current_dynamic_context_sections = list(dynamic_context_sections or [])
        self._current_attention_packets = list(attention_packets or [])
        self._current_context_metadata = dict(context_metadata or {})
        self._pending_step: tuple[list[ToolCall], list[ToolCall], list[tuple[ToolCall, Any]]] | None = None

    @property
    def absolute_message_count(self) -> int:
        """
        【获取当前会话的历史总消息数(绝对全局序列号)】

        原理：
        已移出内存/归档的消息数量(history_offset) + 当前仍在内存窗口中的热消息数量(len(self.messages))。
        返回的值代表整场会话从头到尾一共产生了多少条消息,也是下一条新消息写入时的“全局绝对序号”。
        """
        return self.history_offset + len(self.messages)

    def local_index_for_absolute(self, absolute_index: int) -> int:
        """
        【将“全局绝对索引”转换为当前内存窗口中的“本地切片索引”】

        参数:
            absolute_index: 全局视角下的消息序号(从整场会话最开始计起,例如第 150 条)。

        换算逻辑:
            本地索引 = 全局索引 - 偏移量(history_offset)。
            例如：前 100 条已经被剪切移走了(offset=100),那么全局第 105 条消息在当前内存列表里的位置就是 105 - 100 = 5。

        防御性处理:
            1. int(absolute_index or 0): 如果传入 None 或空值,保底转成 0,防止报 TypeError。
            2. max(0, ...): 如果要查询的消息早就被归档剪掉了(例如全局序号是 50,但 offset 已经是 100,相减得到 -50),
               通过 max(0, -50) 兜底截断为 0,避免 Python 切片时负数索引被识别为“倒数第 N 条”而导致取错数据。
        """
        return max(0, int(absolute_index or 0) - self.history_offset)

    def messages_since_absolute(self, absolute_index: int) -> list:
        """
        【获取从某个全局索引开始之后的所有内存消息】

        使用场景:
            当其他模块(如记忆提取、事件记录器)询问“从上次处理到的第 N 条消息起,后面新增了哪些消息”时使用。

        执行逻辑:
            1. 先把全局 absolute_index 换算成内存列表的 local_index；
            2. 使用切片 self.messages[local_index:] 截取并返回当前内存中该位置及之后的所有消息。
        """
        return self.messages[self.local_index_for_absolute(absolute_index) :]

    def normalize_message_window(self) -> None:
        """
        【规范化当前内存热消息窗口】

        作用:
            如果会话中存在旧版本遗留的上下文合并指针(consolidated_from,通常用于消息压缩、多轮合并摘要等),
            调用底层的私有方法 _normalize_message_window(),重新对齐当前内存窗口的边界与偏移量状态。
        """
        self._normalize_message_window()

    # ------------------------------------------------------------------
    # 内部 ReAct 循环
    # ------------------------------------------------------------------

    async def _get_messages_async(self) -> list[RuntimeInputItem]:
        """构建发送给 LLM 的消息列表(纯函数,无副作用)。

        只发送当前热态消息窗口。
        """
        self._normalize_message_window()
        active = self.messages
        if self.context_builder is not None:
            result = await self.context_builder.build_runtime_items(
                active,
                dynamic_context_sections=self._current_dynamic_context_sections,
                attention_packets=self._current_attention_packets,
                metadata=self._current_context_metadata,
                query=self._current_query,
            )
        else:
            result = self._build_runtime_items_from(active)

        # `model_media` is an ephemeral override for the current model call only.
        # It lets a caller attach a historical review image without serializing
        # that image into the durable UserMessage stored in self.messages.
        if self._current_model_media is not None:
            content = _build_user_content(
                self._current_user_input,
                self._current_model_media,
            )
            _sync_runtime_model_media(result, content)
        return result

    async def run_llm_step(
        self,
        iteration: int,
        seen_tool_fingerprints: dict[str, int],
        *,
        interrupt_event: asyncio.Event | None = None,
    ) -> AsyncIterator[Event]:
        """Execute a single LLM generation step; stages pending coupled tools on `self._pending_step`."""
        self._pending_step = None
        text_buffer = ""
        tool_calls: list[ToolCall] = []

        await self._compress_before_llm_call(iteration)
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError
        llm_stream = self.llm.stream_with_retry(
            await self._get_messages_async(),
            tools=self.tool_registry.schemas() or None,
        )
        async for chunk in _stream_until_interrupted(llm_stream, interrupt_event):
            if isinstance(chunk, TextChunk):
                yield TextEvent(chunk.token)  # 实时流出 → 前端看到
                text_buffer += chunk.token
            elif isinstance(chunk, ToolCallChunk):
                tool_calls.append(
                    ToolCall(
                        id=chunk.id,
                        name=chunk.name,
                        arguments=chunk.arguments,
                    )
                )
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        # 保存本次迭代的 assistant 消息。
        self.messages.append(AssistantMessage(text_buffer, tool_calls))

        # 没有工具调用 → LLM 已完成,结束。
        if not tool_calls:
            yield DoneEvent()
            return

        # 按循环耦合性拆分工具调用。
        coupled = [c for c in tool_calls if self.tool_registry.needs_followup(c)]
        decoupled = [
            c for c in tool_calls if not self.tool_registry.needs_followup(c)
        ]

        # 解耦工具：触发后不等待,不阻塞主循环。打断后不再新提交。
        for call in decoupled:
            if interrupt_event is not None and interrupt_event.is_set():
                break
            bg_task = asyncio.create_task(
                self._fire_decoupled(call, interrupt_event=interrupt_event),
                name=f"decoupled-tool:{call.name}",
            )
            self._background_tasks.add(bg_task)
            bg_task.add_done_callback(self._background_tasks.discard)

        if interrupt_event is not None and interrupt_event.is_set():
            for call in coupled:
                self.messages.append(
                    ToolResultMessage(
                        call_id=call.id,
                        content='{"ok": false, "cancelled": true, "error": "Turn interrupted before tool completion"}',
                    )
                )
            raise asyncio.CancelledError

        if not coupled:
            yield DoneEvent()
            return

        # 按工具指纹识别重复调用与循环死锁
        to_execute: list[ToolCall] = []
        duplicate_results: list[tuple[ToolCall, Any]] = []
        repeated_deadlock_count = 0

        for call in coupled:
            fp = compute_tool_call_fingerprint(call.name, call.arguments)
            prior_count = seen_tool_fingerprints.get(fp, 0)
            if prior_count == 0:
                seen_tool_fingerprints[fp] = 1
                to_execute.append(call)
            elif prior_count == 1:
                seen_tool_fingerprints[fp] = 2
                warning_payload = {
                    "ok": False,
                    "repeated_call": True,
                    "action": "noop",
                    "error": (
                        f"重复调用、状态没变: 工具 '{call.name}' 在当前轮次已使用相同参数执行过，"
                        "执行结果与状态未发生任何变化。请勿重复调用相同工具，请分析已有结果并调整参数或直接回答用户。"
                    ),
                }
                from simpleclaw.tools.base import ToolResult
                synth_res = ToolResult(
                    content=json.dumps(warning_payload, ensure_ascii=False),
                    ok=False,
                )
                duplicate_results.append((call, synth_res))
            else:
                seen_tool_fingerprints[fp] = prior_count + 1
                repeated_deadlock_count += 1

        if repeated_deadlock_count > 0 and len(to_execute) == 0:
            logger.warning(
                "ReactLoop detected tool repeated deadlock: seen_fingerprints={}",
                seen_tool_fingerprints,
            )
            for call in coupled:
                self.messages.append(
                    ToolResultMessage(
                        call_id=call.id,
                        content=json.dumps(
                            {
                                "ok": False,
                                "repeated_call": True,
                                "deadlock": True,
                                "error": (
                                    f"重复调用、状态没变: 工具 '{call.name}' 已多次使用相同参数，"
                                    "循环已熔断。请直接根据已有结果回答，不要再调用该工具。"
                                ),
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
            yield ErrorEvent(
                message="ReactLoop 检测到重复调用工具且状态未发生变化，已主动熔断以防止死循环"
            )
            return

        self._pending_step = (coupled, to_execute, duplicate_results)

    async def run_tools_step(
        self,
        *,
        interrupt_event: asyncio.Event | None = None,
    ) -> AsyncIterator[Event]:
        """Execute coupled tools staged on `self._pending_step` and append ToolResultMessages."""
        pending = self._pending_step
        self._pending_step = None
        if not pending:
            return
        coupled, to_execute, duplicate_results = pending
        completed_call_ids: set[str] = set()
        try:
            executed_results = (
                await self._await_coupled_tools(to_execute, interrupt_event)
                if to_execute
                else []
            )
            if interrupt_event is not None and interrupt_event.is_set():
                raise asyncio.CancelledError
            all_paired = list(zip(to_execute, executed_results)) + duplicate_results
            for call, result in all_paired:
                yield ToolResultEvent(tool_name=call.name, result=result.content)
                if result.persist_to_history:
                    self.messages.append(
                        ToolResultMessage(
                            call_id=call.id,
                            content=result.content,
                            media=list(result.media),
                        )
                    )
                completed_call_ids.add(call.id)
        except BaseException:
            for call in coupled:
                if call.id not in completed_call_ids:
                    self.messages.append(
                        ToolResultMessage(
                            call_id=call.id,
                            content='{"ok": false, "cancelled": true, "error": "Turn interrupted before tool completion"}',
                        )
                    )
            raise

    async def _react(
        self,
        *,
        interrupt_event: asyncio.Event | None = None,
    ) -> AsyncIterator[Event]:
        seen_tool_fingerprints: dict[str, int] = {}

        for iteration in range(self.max_iterations):
            terminated = False
            async for event in self.run_llm_step(
                iteration,
                seen_tool_fingerprints,
                interrupt_event=interrupt_event,
            ):
                yield event
                if isinstance(event, (DoneEvent, ErrorEvent)):
                    terminated = True
            if terminated:
                return
            if self._pending_step is not None:
                async for event in self.run_tools_step(interrupt_event=interrupt_event):
                    yield event
            # 回到循环顶部 → 下次 LLM 调用时工具结果已在历史中。

        yield ErrorEvent(
            message=f"ReactLoop exceeded max_iterations={self.max_iterations}"
        )

    async def _await_coupled_tools(
        self,
        coupled: list[ToolCall],
        interrupt_event: asyncio.Event | None,
    ) -> list[Any]:
        """Run coupled tools, releasing the old turn as soon as interrupt arrives."""
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        tasks = [
            asyncio.create_task(
                self.tool_registry.execute(call, interrupt_event=interrupt_event),
                name=f"coupled-tool:{call.name}",
            )
            for call in coupled
        ]
        if interrupt_event is None:
            return list(await asyncio.gather(*tasks))

        pending_tools = set(tasks)
        interrupt_waiter = asyncio.create_task(interrupt_event.wait())
        try:
            while pending_tools:
                done, _ = await asyncio.wait(
                    pending_tools | {interrupt_waiter},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if interrupt_waiter in done and interrupt_event.is_set():
                    self._release_inflight_tools(coupled, tasks)
                    raise asyncio.CancelledError
                pending_tools = {task for task in pending_tools if task not in done}
            return [task.result() for task in tasks]
        finally:
            if not interrupt_waiter.done():
                interrupt_waiter.cancel()
            await asyncio.gather(interrupt_waiter, return_exceptions=True)

    def _release_inflight_tools(
        self,
        coupled: list[ToolCall],
        tasks: list[asyncio.Task],
    ) -> None:
        """Cancel reads; detach writes and durable work so the old turn can exit."""
        for call, task in zip(coupled, tasks):
            if task.done():
                continue
            policy = self.tool_registry.interrupt_policy(call)
            if policy == "cancel":
                task.cancel()
            logger.info(
                "tool interrupt released turn: tool={} policy={}",
                call.name,
                policy,
            )
            _observe_background_tool(task, call)

    async def _compress_before_llm_call(self, iteration: int) -> None:
        """Physically prune the hot message window before each LLM call."""
        self._normalize_message_window()
        if self.compressor is None:
            return

        result = await self.compressor.compress_window(self.messages)
        if not result.changed:
            return

        offset_before = self.history_offset
        self.messages = result.current
        self.history_offset += result.dropped_count
        self.consolidated_from = 0

        event = ContextCompressionEvent(
            result=result,
            history_offset_before=offset_before,
            history_offset_after=self.history_offset,
            iteration=iteration,
        )
        if self.on_context_compressed is not None:
            try:
                await _maybe_await(self.on_context_compressed(event))
            except Exception as exc:
                logger.warning("context compression callback failed: {}", exc)

    def _normalize_message_window(self) -> None:
        """Apply legacy consolidated_from by pruning the hidden local prefix."""
        if self.consolidated_from <= 0:
            return
        cut = min(self.consolidated_from, len(self.messages))
        if cut > 0:
            self.messages = self.messages[cut:]
            self.history_offset += cut
        self.consolidated_from = 0

    async def _fire_decoupled(
        self,
        call: ToolCall,
        interrupt_event: asyncio.Event | None = None,
    ) -> None:
        """Run a fire-and-forget tool and make failures observable."""
        try:
            result = await self.tool_registry.execute(
                call, interrupt_event=interrupt_event
            )
        except Exception as exc:
            logger.exception("decoupled tool failed: tool={} err={}", call.name, exc)
            return
        if not result.ok:
            logger.warning(
                "decoupled tool returned not ok: tool={} result={}",
                call.name,
                result.content,
            )

    def _build_runtime_items_from(self, messages: list) -> list[RuntimeInputItem]:
        """将内部 Message 对象切片转换为 SimpleClaw runtime items。"""
        result: list[RuntimeInputItem] = []

        if self.system_prompt:
            result.append(RuntimeMessageItem(role="system", content=self.system_prompt))

        for index, msg in enumerate(messages):
            if isinstance(msg, UserMessage):
                result.append(
                    RuntimeMessageItem(
                        role="user",
                        content=chat_content_to_runtime(msg.content),
                        metadata={"chat_content_ref": msg.content}
                        if isinstance(msg.content, list)
                        else {},
                    )
                )

            elif isinstance(msg, AssistantMessage):
                result.extend(
                    assistant_message_to_runtime_items(
                        msg,
                        message_id=f"history:assistant:{index}",
                    )
                )

            elif isinstance(msg, ToolResultMessage):
                truncated = truncate_tool_output_for_llm(msg.content)
                result.append(
                    RuntimeFunctionOutputItem(
                        call_id=msg.call_id,
                        output=fence_untrusted("tool_result", truncated),
                        media=list(msg.media),
                    )
                )

        return result


def _build_user_content(text: str, media: list[str] | None) -> str | list[dict]:
    """构造 OpenAI 风格的多模态 user content。"""
    refs = [
        ref.strip() for ref in (media or []) if isinstance(ref, str) and ref.strip()
    ]
    if not refs:
        return text

    parts: list[dict] = []
    stripped = text.strip()
    parts.append(
        {
            "type": "text",
            "text": stripped or "用户上传了一张图片,请结合当前上下文处理这张图片。",
        }
    )
    for ref in refs:
        parts.append({"type": "image_url", "image_url": {"url": ref}})
    return parts


def _sync_runtime_model_media(
    items: list[RuntimeInputItem], content: str | list[dict]
) -> None:
    for item in reversed(items):
        if (
            isinstance(item, RuntimeMessageItem)
            and item.role == "user"
            and item.metadata.get("source") != "attention_packet"
        ):
            item.content = chat_content_to_runtime(content)
            item.metadata["chat_content_ref"] = content
            return


async def _maybe_await(value: Any) -> None:
    if inspect.isawaitable(value):
        await value


def _observe_background_tool(task: asyncio.Task, call: ToolCall) -> None:
    """Keep detached/cancelled tool tasks from disappearing silently."""

    def _on_done(done_task: asyncio.Task) -> None:
        try:
            if done_task.cancelled():
                logger.info("tool cancelled after interrupt: tool={}", call.name)
                return
            exc = done_task.exception()
            if exc is not None:
                logger.warning(
                    "tool failed after interrupt: tool={} err={}", call.name, exc
                )
                return
            result = done_task.result()
            logger.info(
                "tool finished after interrupt: tool={} ok={}",
                call.name,
                getattr(result, "ok", True),
            )
        except Exception as exc:
            logger.debug(
                "tool interrupt observer failed: tool={} err={}", call.name, exc
            )

    task.add_done_callback(_on_done)
