"""加载当前租户名下可供 Dream 审阅与核对的肤况/护肤柜资产摘要。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from Mojing.storage.memory_repo import AgentMemory
from Mojing.subagent.dream.protocol import DreamAssetSnapshot


class DreamAssetLoader:
    def __init__(self, *, db: Any, document_repo: Any) -> None:
        self._db = db
        self._document_repo = document_repo

    async def load(self, *, tenant_key: str) -> DreamAssetSnapshot:
        memory_entries: list[dict[str, Any]] = []
        try:
            items = await AgentMemory(
                self._db, tenant_key=tenant_key, source="main"
            ).retrieve(top_k=50)
            memory_entries = [
                {
                    "topic": item.key,
                    "description": item.description,
                    "content": item.content,
                }
                for item in items
            ]
        except Exception as exc:
            logger.warning("DreamAssetLoader memory retrieve failed tenant={}: {}", tenant_key, exc)

        documents: dict[str, str] = {}
        metadata: dict[str, dict[str, Any]] = {}
        for doc_name in ("USER.md", "SKIN_NOTES.md", "SOUL.md"):
            try:
                documents[doc_name] = (
                    await self._document_repo.get(tenant_key, doc_name) or ""
                )
                metadata[doc_name] = (
                    await self._document_repo.get_metadata(tenant_key, doc_name) or {}
                )
            except Exception as exc:
                logger.debug("DreamAssetLoader doc load skipped doc={}: {}", doc_name, exc)
                documents[doc_name] = ""
                metadata[doc_name] = {}
        return DreamAssetSnapshot(
            memory_entries=memory_entries,
            user_md=documents["USER.md"],
            skin_notes_md=documents["SKIN_NOTES.md"],
            soul_md=documents["SOUL.md"],
            document_metadata=metadata,
        )
