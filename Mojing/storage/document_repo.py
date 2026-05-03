"""DocumentRepository — 从 nb_tenant_documents 读取按租户存储的文档。

表结构关键字段：
  tenant_key, doc_type (e.g. "user"), doc_name (e.g. "USER.md"), content
  唯一键：(tenant_key, doc_type, doc_name)

doc_name → doc_type 映射：
  USER.md      → user
  SOUL.md      → soul
  BOUNDARIES.md → boundaries
  其他          → doc
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from Mojing.storage.database import Database

_DOC_TYPE_MAP = {
    "USER.md":       "user",
    "SOUL.md":       "soul",
    "BOUNDARIES.md": "boundaries",
    "SKIN_DIARY_TODO.md": "skin_diary_todo",
}


def _doc_type(doc_name: str) -> str:
    return _DOC_TYPE_MAP.get(doc_name, "doc")


class DocumentRepository:
    """对 nb_tenant_documents 的轻量读写封装层。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        """返回文档内容，若文档不存在则返回 None。"""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT content
                    FROM nb_tenant_documents
                    WHERE tenant_key = %s AND doc_name = %s AND is_active = 1
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (tenant_key, doc_name),
                )
                row = await cur.fetchone()
        return row[0] if row else None

    async def get_metadata(self, tenant_key: str, doc_name: str) -> dict[str, Any] | None:
        """Return lightweight document metadata without loading large content."""
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT content_hash, updated_at, created_at
                    FROM nb_tenant_documents
                    WHERE tenant_key = %s AND doc_name = %s AND is_active = 1
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (tenant_key, doc_name),
                )
                row = await cur.fetchone()
                cols = [d[0] for d in cur.description] if cur.description else []
        if row is None:
            return None
        item = dict(zip(cols, row))
        for key in ("updated_at", "created_at"):
            value = item.get(key)
            if isinstance(value, datetime):
                item[key] = value.strftime("%Y-%m-%d %H:%M:%S")
        return item

    async def set(self, tenant_key: str, doc_name: str, content: str) -> None:
        """插入或更新一条文档记录（由后处理写入器调用）。"""
        from datetime import datetime
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        doc_type = _doc_type(doc_name)
        content_hash = hashlib.md5(content.encode("utf-8")).hexdigest()

        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO nb_tenant_documents
                        (tenant_key, doc_type, doc_name, content, content_hash,
                         format, version_no, is_active, created_by, updated_by,
                         created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 'markdown', 1, 1, 'agent', 'agent', %s, %s)
                    ON DUPLICATE KEY UPDATE
                        content      = VALUES(content),
                        content_hash = VALUES(content_hash),
                        updated_by   = VALUES(updated_by),
                        updated_at   = VALUES(updated_at)
                    """,
                    (tenant_key, doc_type, doc_name, content, content_hash, now, now),
                )
