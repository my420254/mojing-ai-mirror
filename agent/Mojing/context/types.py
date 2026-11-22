"""Mojing 上下文提供者、注意力数据包与标准化消息载荷协议定义。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Content = str | list[dict[str, Any]]
AttentionRole = Literal["system", "user"]
AttentionPlacement = Literal["before_last_user", "after_history", "tail"]
AttentionLifetime = Literal["one_turn", "until_changed", "periodic", "always"]


@dataclass(slots=True)
class MediaRef:
    """用户上传媒体资产（图片/音频/文档文件）的标准化引用结构。"""

    type: str = "image"
    url: str | None = ""
    data: str | None = None
    mime_type: str | None = ""
    media_id: str | None = None
    source: str | None = None
    detail: str | None = None
    file_id: str = ""
    storage_key: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "url": self.url,
            "data": self.data,
            "mime_type": self.mime_type,
            "media_id": self.media_id,
            "source": self.source,
            "detail": self.detail,
            "file_id": self.file_id,
            "storage_key": self.storage_key,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MediaRef:
        return cls(
            type=str(data.get("type") or "image"),
            url=data.get("url") or "",
            data=data.get("data"),
            mime_type=data.get("mime_type") or "",
            media_id=data.get("media_id"),
            source=data.get("source"),
            detail=data.get("detail"),
            file_id=str(data.get("file_id") or ""),
            storage_key=str(data.get("storage_key") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass(slots=True)
class ContextBuildContext:
    """传递给各 ContextProvider 的轮次级不可变元信息快照。"""

    history: list[Any] = field(default_factory=list)
    query: str | None = ""
    tenant_key: str | None = "__default__"
    session_key: str | None = None
    origin_session_key: str | None = None
    cache_lane: str = "agent"
    cache_session_key: str = ""
    agent_name: str | None = None
    available_tools: list[str] = field(default_factory=list)
    active_skills: list[str] = field(default_factory=list)
    memory: Any | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ContextSection:
    """注入到稳定系统前缀区或动态上下文区的结构化提示分节。"""

    content: str
    key: str = ""
    source: str = "dynamic"
    title: str | None = None
    priority: int = 100
    cacheable: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.key and self.source:
            self.key = self.source
        elif self.key and self.source == "dynamic":
            self.source = self.key


@dataclass(slots=True)
class AttentionPacket:
    """按指定注入位置插入的高优先级单轮注意力提示包。"""

    content: Content
    key: str = ""
    source: str = "attention"
    title: str | None = None
    role: AttentionRole = "system"
    placement: AttentionPlacement = "before_last_user"
    lifetime: AttentionLifetime = "one_turn"
    priority: int = 100
    every_n_turns: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.key and self.source:
            self.key = self.source
        elif self.key and self.source == "attention":
            self.source = self.key


PromptSection = ContextSection


class ContextProvider(Protocol):
    async def get_sections(self, ctx: ContextBuildContext) -> list[ContextSection]: ...

    async def get_attention_packets(
        self, ctx: ContextBuildContext
    ) -> list[AttentionPacket]: ...


class AttentionProvider(Protocol):
    async def get_attention_packets(
        self, ctx: ContextBuildContext
    ) -> list[AttentionPacket]: ...

    async def collect_attention(
        self, ctx: ContextBuildContext
    ) -> list[AttentionPacket]: ...


class StablePromptProvider(Protocol):
    async def collect_stable_prompt(
        self, ctx: ContextBuildContext
    ) -> list[ContextSection]: ...


class DynamicContextProvider(Protocol):
    async def collect_dynamic_context(
        self, ctx: ContextBuildContext
    ) -> list[ContextSection]: ...


@dataclass(slots=True)
class MemoryDynamicContextProvider:
    memory: Any
    top_k: int = 20
    source: str = "memory"

    async def collect_dynamic_context(
        self, ctx: ContextBuildContext
    ) -> list[ContextSection]:
        section = await self.memory.as_section(query=ctx.query, top_k=self.top_k)
        if not section or not str(section).strip():
            return []
        return [ContextSection(key=self.source, content=str(section))]


@dataclass(slots=True)
class ToolCall:
    """统一标准化后的工具调用请求结构（与 LangChain AssistantMessage.tool_calls 兼容）。"""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    @property
    def args(self) -> dict[str, Any]:
        return self.arguments

    def _as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "args": self.arguments,
            "type": "tool_call",
        }

    def get(self, key: str, default: Any = None) -> Any:
        return self._as_dict().get(key, default)

    def items(self):
        return self._as_dict().items()

    def keys(self):
        return self._as_dict().keys()

    def __getitem__(self, key: str) -> Any:
        return self._as_dict()[key]

    def __iter__(self):
        return iter(self._as_dict())

    def __len__(self) -> int:
        return 4


@dataclass(slots=True)
class AttentionEmissionRecord:
    key: str
    signature: str = ""
    seen_count: int = 0
    emitted_count: int = 0


class AttentionEmissionStore(Protocol):
    async def get(self, key: str) -> AttentionEmissionRecord | None: ...

    async def put(self, record: AttentionEmissionRecord) -> None: ...


def normalize_tool_arguments(raw: Any) -> dict[str, Any]:
    """将持久化或流式传输的工具调用参数规范化解析为字典类型。"""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}
