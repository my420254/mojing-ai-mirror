"""Mojing 大模型统一异步抽象层，直接复用标准 langchain_core BaseChatModel。

本模块不再重复维护自研 LLMProvider、BoundLLMProvider 与 StructuredLLMProvider，
而是直接将官方 langchain_core.language_models.chat_models.BaseChatModel 作为统一基类导出，
让 VolcengineChatModel 等模型适配器原生融入 LangChain 与 LangGraph 生态。
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

LLMProvider = BaseChatModel

__all__ = [
    "BaseChatModel",
    "LLMProvider",
]
