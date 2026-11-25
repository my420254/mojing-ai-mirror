"""Agent 专属文档分段区块同步元信息（Ticket 10 已下线该表，保留空实现接口）。"""

from __future__ import annotations

from typing import Any


class DocumentBlockMetaRepository:
    def __init__(self, db: Any = None) -> None:
        self._db = db

    async def get_block_meta(self, **_kwargs: Any) -> dict[str, Any] | None:
        return None

    async def upsert_block(self, **_kwargs: Any) -> None:
        return None

    async def upsert_block_meta(self, **_kwargs: Any) -> None:
        return None
