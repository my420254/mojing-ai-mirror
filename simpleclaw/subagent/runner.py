"""SubagentRunner — 子 Agent 的无状态执行器。

职责：
  接收预加载的消息历史 + ContextBuilder + ToolRegistry，
  运行一轮 ReactLoop，返回（更新后的消息历史，回复文本）。

不负责：
  - DB 持久化（由调用方 SubagentStore 负责）
  - 会话生命周期管理
  - 路由判断

设计原则：
  保持无状态。SubagentStore（Mojing 层）持有 LLM 并包装持久化逻辑；
  SubagentRunner 只做"一次 ReactLoop 执行"这一件事。
"""

from __future__ import annotations

from typing import Awaitable, Callable

from loguru import logger

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.core.messages import Message
from simpleclaw.llm.base import LLMProvider
from simpleclaw.tools.registry import ToolRegistry


class SubagentRunner:
    """执行单轮子 Agent 对话，不管理状态，不做持久化。"""

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run_turn(
        self,
        message: str,
        history: list[Message],
        context_builder: ContextBuilder,
        tool_registry: ToolRegistry,
        *,
        dynamic_sections: list[str] | None = None,
        reminder: str | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        consolidated_from: int = 0,
        tail_system_messages: list[str] | None = None,
    ) -> tuple[list[Message], str]:
        """执行一轮子 Agent 对话。

        Args:
            message:          本轮用户输入。
            history:          从 DB 预加载的 Message 对象列表（调用方反序列化）。
            context_builder:  子 Agent 专用的 ContextBuilder 实例。
            tool_registry:    子 Agent 专用的 ToolRegistry 实例。
            dynamic_sections: 每轮动态注入的字符串（如用户画像更新）。
            reminder:         话题追踪 reminder，冒泡插入到最后一条用户消息前。
            media:            本轮用户真实上传的图片 URL / data URI，会持久化到历史。
            model_media:      仅本轮模型可见的图片列表，可包含系统附加的历史复核图。
            on_token:         每个文本 token 的流式回调（可选，用于直连 SSE 推送）。
            consolidated_from: 工作窗口起始指针（来自 DB）。
            tail_system_messages:
                              冒泡到最后一条 user 前的本轮临时 system 消息。

        Returns:
            (updated_history, reply_text)
            updated_history 包含本轮新增的 UserMessage + AssistantMessage。
            调用方负责将新增部分持久化到 DB。
        """
        loop = ReactLoop(
            llm=self._llm,
            tool_registry=tool_registry,
            context_builder=context_builder,
        )
        loop.messages = list(history)
        loop.consolidated_from = consolidated_from

        reply_parts: list[str] = []

        try:
            async for event in loop.run(
                message,
                dynamic_sections=dynamic_sections,
                reminder=reminder,
                media=media,
                model_media=model_media,
                tail_system_messages=tail_system_messages,
            ):
                if isinstance(event, TextEvent):
                    reply_parts.append(event.token)
                    if on_token is not None:
                        await on_token(event.token)
                elif isinstance(event, ErrorEvent):
                    logger.warning("SubagentRunner error event: {}", event.message)
        except Exception as exc:
            logger.error("SubagentRunner unexpected error: {}", exc)

        return loop.messages, "".join(reply_parts)
