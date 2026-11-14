"""LangChain BaseChatModel adapter preserving VolcengineLLM explicit prefix caching.

Wraps `simpleclaw.llm.base.LLMProvider` (`VolcengineLLM`) so LangGraph nodes can
use standard LangChain messages and `bind_tools()` while retaining:
  - `previous_response_id` explicit prefix caching & session affinity headers
  - `tenacity` pre-first-token retry & fallback model degradation
  - Real-time token streaming for voice/SSE TTFT
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Iterator, Sequence

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import ToolCall, ToolCallChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from pydantic import ConfigDict

from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk as SimpleToolCallChunk
from simpleclaw.runtime.items import (
    RuntimeFunctionCallItem,
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
)
from simpleclaw.tools.base import Tool


def _lc_message_to_runtime_items(message: BaseMessage) -> list[RuntimeInputItem]:
    """Convert one LangChain BaseMessage into SimpleClaw RuntimeInputItem(s)."""
    if isinstance(message, SystemMessage):
        meta = dict(message.additional_kwargs or {})
        return [
            RuntimeMessageItem(
                role="system",
                content=str(message.content or ""),
                metadata=meta,
            )
        ]

    if isinstance(message, HumanMessage):
        content = message.content
        if isinstance(content, list):
            parts: list[dict[str, Any]] = []
            for item in content:
                if isinstance(item, dict):
                    parts.append(item)
                else:
                    parts.append({"type": "text", "text": str(item)})
            return [RuntimeMessageItem(role="user", content=parts)]
        return [RuntimeMessageItem(role="user", content=str(content or ""))]

    if isinstance(message, AIMessage):
        items: list[RuntimeInputItem] = []
        text = str(message.content or "")
        if text:
            items.append(RuntimeMessageItem(role="assistant", content=text))
        for tc in message.tool_calls or []:
            args = tc.get("args", {})
            args_str = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
            items.append(
                RuntimeFunctionCallItem(
                    call_id=str(tc.get("id") or ""),
                    name=str(tc.get("name") or ""),
                    arguments=args_str,
                )
            )
        if not items:
            items.append(RuntimeMessageItem(role="assistant", content=""))
        return items

    if isinstance(message, ToolMessage):
        return [
            RuntimeFunctionOutputItem(
                call_id=str(message.tool_call_id or ""),
                output=str(message.content or ""),
            )
        ]

    return [RuntimeMessageItem(role="user", content=str(message.content or ""))]


def langchain_messages_to_runtime_items(messages: Sequence[BaseMessage]) -> list[RuntimeInputItem]:
    """Convert a sequence of LangChain messages into RuntimeInputItems."""
    items: list[RuntimeInputItem] = []
    for msg in messages:
        items.extend(_lc_message_to_runtime_items(msg))
    return items


def _normalize_tool_schema(tool: Any) -> dict[str, Any]:
    """Normalize a SimpleClaw Tool or OpenAI tool dict into OpenAI function tool schema."""
    if isinstance(tool, Tool):
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
    if isinstance(tool, dict):
        if "type" in tool and ("function" in tool or "name" in tool):
            return tool
        if "name" in tool and "parameters" in tool:
            return {"type": "function", "function": tool}
    raise TypeError(f"Unsupported tool definition for VolcengineChatModel: {type(tool)!r}")


class VolcengineChatModel(BaseChatModel):
    """LangChain BaseChatModel backed by SimpleClaw's LLMProvider/VolcengineLLM."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    llm: LLMProvider
    max_tokens: int | None = None
    temperature: float | None = None
    bound_tools: list[dict[str, Any]] | None = None

    @property
    def _llm_type(self) -> str:
        return "mojing-volcengine"

    @property
    def last_usage(self) -> dict[str, int]:
        return dict(getattr(self.llm, "last_usage", {}) or {})

    @property
    def last_prefix_cache_metrics(self) -> dict[str, Any]:
        return dict(getattr(self.llm, "last_prefix_cache_metrics", {}) or {})

    def bind_tools(
        self,
        tools: Sequence[Any],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable:
        normalized = [_normalize_tool_schema(t) for t in tools]
        bound = self.model_copy(update={"bound_tools": normalized})
        if tool_choice is not None:
            return bound.bind(tool_choice=tool_choice, **kwargs)
        if kwargs:
            return bound.bind(**kwargs)
        return bound

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise NotImplementedError("VolcengineChatModel is async-only; use ainvoke() or astream().")

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        del stop
        runtime_items = langchain_messages_to_runtime_items(messages)
        tools = kwargs.get("tools") or self.bound_tools
        tool_choice = kwargs.get("tool_choice")
        max_tokens = kwargs.get("max_tokens", self.max_tokens)
        temperature = kwargs.get("temperature", self.temperature)

        async for chunk in self.llm.stream_with_retry(
            runtime_items,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            tool_choice=tool_choice,
        ):
            if isinstance(chunk, TextChunk):
                if run_manager is not None:
                    await run_manager.on_llm_new_token(chunk.token)
                yield ChatGenerationChunk(message=AIMessageChunk(content=chunk.token))
            elif isinstance(chunk, SimpleToolCallChunk):
                args_str = (
                    chunk.arguments
                    if isinstance(chunk.arguments, str)
                    else json.dumps(chunk.arguments, ensure_ascii=False)
                )
                tc_chunk = ToolCallChunk(
                    name=chunk.name,
                    args=args_str,
                    id=chunk.id,
                    index=0,
                )
                yield ChatGenerationChunk(
                    message=AIMessageChunk(content="", tool_call_chunks=[tc_chunk])
                )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        text_parts: list[str] = []
        tool_calls_by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []

        async for gen_chunk in self._astream(
            messages, stop=stop, run_manager=run_manager, **kwargs
        ):
            msg = gen_chunk.message
            if isinstance(msg.content, str) and msg.content:
                text_parts.append(msg.content)
            for tc in getattr(msg, "tool_call_chunks", None) or []:
                tc_id = str(tc.get("id") or f"call_{len(order)}")
                if tc_id not in tool_calls_by_id:
                    tool_calls_by_id[tc_id] = {
                        "id": tc_id,
                        "name": tc.get("name") or "",
                        "args_parts": [],
                    }
                    order.append(tc_id)
                if tc.get("name"):
                    tool_calls_by_id[tc_id]["name"] = tc["name"]
                if tc.get("args"):
                    tool_calls_by_id[tc_id]["args_parts"].append(str(tc["args"]))

        parsed_calls: list[ToolCall] = []
        for tc_id in order:
            raw = tool_calls_by_id[tc_id]
            raw_args = "".join(raw["args_parts"]).strip()
            try:
                args_dict = json.loads(raw_args) if raw_args else {}
                if not isinstance(args_dict, dict):
                    args_dict = {"value": args_dict}
            except Exception:
                args_dict = {"_raw": raw_args}
            parsed_calls.append(
                ToolCall(name=raw["name"], args=args_dict, id=tc_id)
            )

        ai_msg = AIMessage(
            content="".join(text_parts),
            tool_calls=parsed_calls,
            response_metadata={
                "usage": self.last_usage,
                "prefix_cache": self.last_prefix_cache_metrics,
            },
        )
        return ChatResult(generations=[ChatGeneration(message=ai_msg)])
