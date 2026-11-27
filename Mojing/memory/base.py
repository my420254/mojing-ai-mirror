from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class MemoryItem:

    key: str
    content: str
    description: str = ""
    metadata: dict = field(default_factory=dict)


class Memory(ABC):

    @abstractmethod
    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
    ) -> None:
        ...

    @abstractmethod
    async def retrieve(self, query: str = "", top_k: int = 20) -> list[MemoryItem]:
        ...

    async def as_section(self, query: str = "", top_k: int = 20) -> str:
        items = await self.retrieve(query=query, top_k=top_k)
        if not items:
            return ""
        lines = [
            f"- {item.key} — {item.description or item.content[:80]}"
            for item in items
        ]
        return "# Memory\n\n" + "\n".join(lines)
