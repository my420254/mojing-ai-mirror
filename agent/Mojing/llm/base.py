"""Mojing 大模型统一异步抽象层（自研极简 `LLMProvider`，零 `langchain_core` 重依赖）。"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict

from Mojing.llm.messages import AssistantMessage, AssistantMessageChunk, Message

TModel = TypeVar("TModel", bound=BaseModel)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _extract_json_payload(raw_text: str) -> Any:
    text = str(raw_text or "").strip()
    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


class LLMProvider(BaseModel, ABC):
    """Mojing 统一异步对话模型基类接口。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @abstractmethod
    async def ainvoke(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AssistantMessage:
        """执行单次非流式模型补全，返回完整助手消息（AssistantMessage）。"""

    @abstractmethod
    async def astream(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        """执行流式模型推理，逐帧产出增量助手消息块（AssistantMessageChunk）。"""

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BoundLLMProvider:
        return BoundLLMProvider(
            model=self, tools=list(tools), bound_kwargs=dict(kwargs)
        )

    def with_structured_output(
        self, schema: type[TModel], **kwargs: Any
    ) -> StructuredLLMProvider[TModel]:
        return StructuredLLMProvider(
            model=self, schema=schema, bound_kwargs=dict(kwargs)
        )


class BoundLLMProvider(LLMProvider):
    """已绑定预设工具集与默认调用参数的模型包装器。"""

    def __init__(
        self,
        *,
        model: LLMProvider,
        tools: list[Any],
        bound_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._model = model
        self._tools = list(tools)
        self._bound_kwargs = dict(bound_kwargs or {})

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)

    async def ainvoke(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AssistantMessage:
        merged_kwargs = {**self._bound_kwargs, **kwargs}
        effective_tools = list(tools) if tools is not None else self._tools
        return await self._model.ainvoke(
            messages, tools=effective_tools, **merged_kwargs
        )

    async def astream(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        merged_kwargs = {**self._bound_kwargs, **kwargs}
        effective_tools = list(tools) if tools is not None else self._tools
        async for chunk in self._model.astream(
            messages, tools=effective_tools, **merged_kwargs
        ):
            yield chunk


class StructuredLLMProvider(LLMProvider):
    """强制依据 Pydantic v2 模型校验结构化 JSON 输出的大模型包装器。"""

    def __init__(
        self,
        *,
        model: LLMProvider,
        schema: type[TModel],
        bound_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._model = model
        self._schema = schema
        self._bound_kwargs = dict(bound_kwargs or {})

    async def ainvoke(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged_kwargs = {**self._bound_kwargs, **kwargs}
        msg = await self._model.ainvoke(messages, tools=tools, **merged_kwargs)
        payload = _extract_json_payload(
            msg.text if isinstance(msg, Message) else str(getattr(msg, "content", msg))
        )
        return self._schema.model_validate(payload)

    async def astream(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        async for chunk in self._model.astream(messages, tools=tools, **kwargs):
            yield chunk


__all__ = [
    "BoundLLMProvider",
    "LLMProvider",
    "StructuredLLMProvider",
]
