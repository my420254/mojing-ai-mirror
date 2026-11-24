"""Mojing 统一消息协议出口，直接复用标准 langchain_core.messages。

本模块不再重复造消息基类、流式增量合并与工具调用切片解析轮子，而是直接导出
langchain_core.messages 中的官方 BaseMessage、SystemMessage、HumanMessage、
AIMessage、AIMessageChunk、ToolMessage 与 ToolCall / ToolCallChunk 类型，
并保留 UserMessage、AssistantMessage 等语义别名，确保全仓与 LangGraph 生态无缝互通。
"""

from __future__ import annotations

from langchain_core.messages import (
    AIMessage as AssistantMessage,
    AIMessageChunk as AssistantMessageChunk,
    BaseMessage as Message,
    HumanMessage as UserMessage,
    SystemMessage,
    ToolCall as ToolCallDict,
    ToolCallChunk,
    ToolMessage as ToolResultMessage,
)

__all__ = [
    "AssistantMessage",
    "AssistantMessageChunk",
    "Message",
    "SystemMessage",
    "ToolCallChunk",
    "ToolCallDict",
    "ToolResultMessage",
    "UserMessage",
]
