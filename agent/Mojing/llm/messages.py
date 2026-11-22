"""Mojing Agent 自研核心消息协议（零 `langchain_core` 依赖，面向编排/记忆/模型适配全链路）。"""

from __future__ import annotations

import json
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ToolCallDict(TypedDict, total=False):
    id: str
    name: str
    args: dict[str, Any]
    type: Literal["tool_call"]


class ToolCallChunk(TypedDict, total=False):
    id: str | None
    name: str | None
    args: str | None
    index: int | None
    type: Literal["tool_call_chunk"]


def _merge_content(left: Any, right: Any) -> Any:
    if isinstance(left, str) and isinstance(right, str):
        return left + right
    if not left:
        return right
    if not right:
        return left
    left_list = (
        list(left) if isinstance(left, list) else [{"type": "text", "text": str(left)}]
    )
    right_list = (
        list(right)
        if isinstance(right, list)
        else [{"type": "text", "text": str(right)}]
    )
    return left_list + right_list


def _merge_dicts(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    for key, value in right.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


class Message(BaseModel):
    """贯穿编排循环、上下文构造、PG 持久化与模型适配器的统一基础消息契约。"""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    content: str | list[Any] = ""
    role: str = ""
    type: str = "base"
    name: str | None = None
    id: str | None = None
    additional_kwargs: dict[str, Any] = Field(default_factory=dict)
    response_metadata: dict[str, Any] = Field(default_factory=dict)

    def __init__(self, content: str | list[Any] = "", **kwargs: Any) -> None:
        super().__init__(content=content, **kwargs)

    @property
    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        if isinstance(self.content, list):
            parts: list[str] = []
            for item in self.content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") in {
                    "text",
                    "input_text",
                }:
                    parts.append(str(item.get("text") or ""))
            return "".join(parts)
        return str(self.content or "")


class SystemMessage(Message):
    role: str = "system"
    type: str = "system"


class UserMessage(Message):
    role: str = "user"
    type: str = "human"


class AssistantMessage(Message):
    role: str = "assistant"
    type: str = "ai"
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    invalid_tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage_metadata: dict[str, Any] | None = None


class AssistantMessageChunk(AssistantMessage):
    type: str = "AssistantMessageChunk"
    tool_call_chunks: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sync_tool_calls_from_chunks(self) -> AssistantMessageChunk:
        if self.tool_call_chunks and not self.tool_calls:
            self.tool_calls = _chunks_to_tool_calls(self.tool_call_chunks)
        return self

    def __add__(self, other: Any) -> AssistantMessageChunk:
        if not isinstance(other, AssistantMessageChunk):
            return self
        merged_usage = None
        if self.usage_metadata or other.usage_metadata:
            merged_usage = _merge_dicts(
                self.usage_metadata or {}, other.usage_metadata or {}
            )
        merged_chunks = [*self.tool_call_chunks, *other.tool_call_chunks]
        merged_calls = (
            _chunks_to_tool_calls(merged_chunks)
            if merged_chunks
            else [*self.tool_calls, *other.tool_calls]
        )
        return AssistantMessageChunk(
            content=_merge_content(self.content, other.content),
            name=other.name or self.name,
            id=other.id or self.id,
            additional_kwargs=_merge_dicts(
                self.additional_kwargs, other.additional_kwargs
            ),
            response_metadata=_merge_dicts(
                self.response_metadata, other.response_metadata
            ),
            tool_calls=merged_calls,
            invalid_tool_calls=[*self.invalid_tool_calls, *other.invalid_tool_calls],
            tool_call_chunks=merged_chunks,
            usage_metadata=merged_usage,
        )


def _chunks_to_tool_calls(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, dict[str, str]] = {}
    for pos, ch in enumerate(chunks):
        idx = int(ch.get("index")) if ch.get("index") is not None else pos
        entry = grouped.setdefault(idx, {"id": "", "name": "", "args": ""})
        if ch.get("id"):
            entry["id"] = str(ch["id"])
        if ch.get("name"):
            entry["name"] += str(ch["name"])
        if ch.get("args"):
            entry["args"] += str(ch["args"])
    out: list[dict[str, Any]] = []
    for idx in sorted(grouped):
        raw = grouped[idx]
        if not raw["name"]:
            continue
        raw_args = raw["args"].strip()
        try:
            parsed_args = json.loads(raw_args) if raw_args else {}
            if not isinstance(parsed_args, dict):
                parsed_args = {"value": parsed_args}
        except json.JSONDecodeError:
            parsed_args = {}
        out.append(
            {
                "id": raw["id"],
                "name": raw["name"],
                "args": parsed_args,
                "type": "tool_call",
            }
        )
    return out


class ToolResultMessage(Message):
    role: str = "tool"
    type: str = "tool"
    tool_call_id: str = ""
    status: str = "success"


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
