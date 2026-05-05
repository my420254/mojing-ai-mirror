"""ReactLoop — Agent 的核心执行引擎。

ReAct 模式
----------
  1. 使用当前消息历史调用 LLM
  2. 将文本 token 实时流式传输给调用方（前端）
  3. 收集 LLM 响应中的工具调用
  4. 执行与循环耦合的工具（needs_followup=True），将结果注入历史记录
  5. 将与循环解耦的工具（needs_followup=False）以后台任务方式触发 — 不注入结果
  6. 如果存在耦合工具调用 → 回到步骤 1
  7. 如果没有耦合工具调用 → yield DoneEvent 并停止

循环本身不关心所使用的 LLM 是什么，也不关心任何工具的内部实现。
它只通过 Messages、Chunks 和 Events 进行通信。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, AsyncIterator

from loguru import logger

from simpleclaw.core.events import DoneEvent, ErrorEvent, Event, TextEvent, ToolResultEvent
from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk
from simpleclaw.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from simpleclaw.context.builder import ContextBuilder
    from simpleclaw.context.compressor import ContextCompressor

_DEFAULT_MAX_ITERATIONS = 20


class ReactLoop:
    """核心 ReAct 执行循环。"""

    def __init__(
        self,
        llm: LLMProvider,
        tool_registry: ToolRegistry,
        *,
        max_iterations: int = _DEFAULT_MAX_ITERATIONS,
        system_prompt: str | None = None,
        context_builder: "ContextBuilder | None" = None,
        compressor: "ContextCompressor | None" = None,
    ) -> None:
        self.llm = llm
        self.tool_registry = tool_registry
        self.max_iterations = max_iterations
        self.system_prompt = system_prompt
        self.context_builder = context_builder
        self.compressor = compressor
        self.messages: list = []   # list[Message]，宽松类型以避免循环导入
        # consolidated_from 是 LLM 工作窗口的起始索引。
        # messages[:consolidated_from] 中的消息已提取到长期记忆中，
        # 对模型不可见。只有 messages[consolidated_from:] 会被发送给 LLM。
        self.consolidated_from: int = 0
        # 每轮在 run() 中设置的状态 — 单线程异步下安全
        self._current_query: str = ""
        self._current_user_input: str = ""
        self._current_dynamic_sections: list[str] | None = None
        self._current_reminder: str | None = None
        self._current_append_reminder_at_end: bool = False
        self._current_tail_system_messages: list[str] | None = None
        self._current_model_media: list[str] | None = None

    # ------------------------------------------------------------------
    # 公共接口
    # ------------------------------------------------------------------

    async def run(
        self,
        user_input: str,
        *,
        dynamic_sections: list[str] | None = None,
        reminder: str | None = None,
        query: str | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        persist_user_input: bool = True,
        append_reminder_at_end: bool = False,
        tail_system_messages: list[str] | None = None,
    ) -> AsyncIterator[Event]:
        """执行一轮用户对话，持续 yield 事件直到 DoneEvent 或 ErrorEvent。

        Args:
            user_input:       本轮用户输入的消息。
            dynamic_sections: 每租户的字符串（如 USER.md、自拍时距），注入系统提示。
                              未设置 context_builder 时忽略。
            reminder:         话题追踪 / 情绪提示，默认冒泡插入到最后一条用户消息前。
            query:            本轮检索 query；不传时默认等于 user_input。
            media:            本轮用户真实上传的图片 URL / data URI，会持久化到消息历史。
            model_media:      仅本轮模型可见的图片列表；用于系统附加历史复核图。
                              若为 None，则默认等于 media。该字段不会写入持久化历史。
            persist_user_input: 是否把 user_input 追加到可持久化历史中。
            append_reminder_at_end: 是否把 reminder 追加到历史尾部。
            tail_system_messages:   本轮临时系统消息，只参与本次推理，不写入历史。
        """
        if persist_user_input:
            self.messages.append(UserMessage(_build_user_content(user_input, media)))
        self._current_user_input = user_input
        self._current_query = query if query is not None else user_input
        self._current_dynamic_sections = dynamic_sections
        self._current_reminder = reminder
        self._current_append_reminder_at_end = append_reminder_at_end
        self._current_tail_system_messages = list(tail_system_messages or [])
        self._current_model_media = list(model_media) if model_media is not None else None
        try:
            async for event in self._react():
                yield event
        except Exception as exc:
            yield ErrorEvent(message=str(exc))

    # ------------------------------------------------------------------
    # 内部 ReAct 循环
    # ------------------------------------------------------------------

    async def _get_messages_async(self) -> list[dict]:
        """构建发送给 LLM 的消息列表（纯函数，无副作用）。

        只发送 messages[consolidated_from:] — 即当前工作窗口。
        """
        active = self.messages[self.consolidated_from:]
        if self.context_builder is not None:
            result = await self.context_builder.build(
                active,
                dynamic_sections=self._current_dynamic_sections,
                reminder=self._current_reminder,
                append_reminder_at_end=self._current_append_reminder_at_end,
                tail_system_messages=self._current_tail_system_messages,
                query=self._current_query,
            )
        else:
            result = self._build_messages_from(active)

        # `model_media` is an ephemeral override for the current model call only.
        # It lets a caller attach a historical review image without serializing
        # that image into the durable UserMessage stored in self.messages.
        if self._current_model_media is not None:
            for msg in reversed(result):
                if msg.get("role") == "user":
                    msg["content"] = _build_user_content(
                        self._current_user_input,
                        self._current_model_media,
                    )
                    break
        return result

    async def _react(self) -> AsyncIterator[Event]:
        # 在本轮第一次调用 LLM 之前，对工作窗口执行一次压缩检查。
        if self.compressor is not None:
            active = self.messages[self.consolidated_from:]
            compressed = await self.compressor.maybe_compress(active)
            if compressed is not active:
                dropped_count = len(active) - len(compressed)
                self.consolidated_from += dropped_count

        for iteration in range(self.max_iterations):
            text_buffer = ""
            tool_calls: list[ToolCall] = []

            async for chunk in self.llm.stream_with_retry(
                await self._get_messages_async(),
                tools=self.tool_registry.schemas() or None,
            ):
                if isinstance(chunk, TextChunk):
                    yield TextEvent(chunk.token)      # 实时流出 → 前端看到
                    text_buffer += chunk.token
                elif isinstance(chunk, ToolCallChunk):
                    tool_calls.append(ToolCall(
                        id=chunk.id,
                        name=chunk.name,
                        arguments=chunk.arguments,
                    ))
            # --------------------------------------------------------------

            # 保存本次迭代的 assistant 消息。
            self.messages.append(AssistantMessage(text_buffer, tool_calls))

            # 没有工具调用 → LLM 已完成，结束。
            if not tool_calls:
                yield DoneEvent()
                return

            # 按循环耦合性拆分工具调用。
            coupled = [c for c in tool_calls if self.tool_registry.needs_followup(c)]
            decoupled = [c for c in tool_calls if not self.tool_registry.needs_followup(c)]

            # 解耦工具：触发后不等待，不阻塞主循环。
            for call in decoupled:
                asyncio.create_task(
                    self._fire_decoupled(call),
                    name=f"decoupled-tool:{call.name}",
                )

            if not coupled:
                self.messages[-1] = AssistantMessage(text_buffer, [])
                yield DoneEvent()
                return

            # 并行执行耦合工具，等待全部结果返回。
            results = await asyncio.gather(*[
                self.tool_registry.execute(call) for call in coupled
            ])
            for call, result in zip(coupled, results):
                yield ToolResultEvent(tool_name=call.name, result=result.content)
                self.messages.append(ToolResultMessage(
                    call_id=call.id,
                    content=result.content,
                ))

            # 回到循环顶部 → 下次 LLM 调用时工具结果已在历史中。

        yield ErrorEvent(message=f"ReactLoop exceeded max_iterations={self.max_iterations}")

    async def _fire_decoupled(self, call: ToolCall) -> None:
        """Run a fire-and-forget tool and make failures observable."""
        try:
            result = await self.tool_registry.execute(call)
        except Exception as exc:
            logger.exception("decoupled tool failed: tool={} err={}", call.name, exc)
            return
        if not result.ok:
            logger.warning(
                "decoupled tool returned not ok: tool={} result={}",
                call.name,
                result.content,
            )

    # ------------------------------------------------------------------
    # 消息组装
    # ------------------------------------------------------------------

    def _build_messages_from(self, messages: list) -> list[dict]:
        """将内部 Message 对象切片转换为 OpenAI dict 格式。"""
        result: list[dict] = []

        if self.system_prompt:
            result.append({"role": "system", "content": self.system_prompt})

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
                                "function": {
                                    "name": tc.name,
                                    "arguments": tc.arguments,
                                },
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


def _build_user_content(text: str, media: list[str] | None) -> str | list[dict]:
    """构造 OpenAI 风格的多模态 user content。"""
    refs = [ref.strip() for ref in (media or []) if isinstance(ref, str) and ref.strip()]
    if not refs:
        return text

    parts: list[dict] = []
    stripped = text.strip()
    parts.append({
        "type": "text",
        "text": stripped or "用户上传了一张图片，请结合当前上下文处理这张图片。",
    })
    for ref in refs:
        parts.append({"type": "image_url", "image_url": {"url": ref}})
    return parts
