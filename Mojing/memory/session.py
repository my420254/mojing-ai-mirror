from __future__ import annotations

from Mojing.memory.base import Memory, MemoryItem


class SessionMemory(Memory):

    def __init__(self) -> None:
        self._store: dict[str, MemoryItem] = {}

    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
    ) -> None:
        self._store[key] = MemoryItem(
            key=key,
            content=content,
            description=description,
            metadata=metadata or {},
        )

    async def retrieve(self, query: str = "", top_k: int = 20) -> list[MemoryItem]:
        items = list(self._store.values())

        if query:
            q = query.lower()
            items = [
                i
                for i in items
                if q in i.key.lower()
                or q in i.description.lower()
                or q in i.content.lower()
            ]

        return items[-top_k:]
