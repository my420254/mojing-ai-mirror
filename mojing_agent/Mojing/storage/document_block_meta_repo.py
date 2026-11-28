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
