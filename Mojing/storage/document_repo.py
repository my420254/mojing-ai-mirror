"""DocumentRepository — 从 agent.agent_documents 读取按用户存储的文档。

表结构关键字段：
  user_id, document_type (e.g. "user"), document_name (e.g. "USER.md"), content_markdown
  唯一键：(user_id, document_type, document_name)

doc_name → doc_type 映射：
  USER.md      → user
  SOUL.md      → soul
  其他          → doc
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from Mojing.infra.json_utils import parse_json_dict as _parse_json
from Mojing.infra.user_read_cache import (
    get_or_load_document,
    invalidate_cached_document,
)
from Mojing.storage.database import Database

_DOC_TYPE_MAP = {
    "USER.md": "user",
    "SKIN_NOTES.md": "skin_notes",
    "SOUL.md": "soul",
    "SKIN_DIARY_TODO.md": "skin_diary_todo",
}

MAX_SKIN_NOTES_CHARS = 800


def _doc_type(doc_name: str) -> str:
    return _DOC_TYPE_MAP.get(doc_name, "doc")


@dataclass(slots=True)
class DocumentWriteContext:
    """文档变更记录的轻量级溯源追踪元信息(记录触发来源与关联任务 ID)。"""

    change_source: str | None = None
    source_task_id: str | None = None
    session_key: str | None = None
    trace_id: str | None = None
    message_seq_start: int | None = None
    message_seq_end: int | None = None
    change_summary: str | None = None
    operator_id: str | None = None


_DOCUMENT_WRITE_CONTEXT: contextvars.ContextVar[DocumentWriteContext | None] = (
    contextvars.ContextVar("mojing_document_write_context", default=None)
)


@contextmanager
def document_write_context(
    *,
    change_source: str | None = None,
    source_task_id: str | None = None,
    session_key: str | None = None,
    trace_id: str | None = None,
    message_seq_start: int | None = None,
    message_seq_end: int | None = None,
    change_summary: str | None = None,
    operator_id: str | None = None,
):
    """在当前异步执行上下文中为后续所有文档写入操作附加溯源来源标记。"""

    token = _DOCUMENT_WRITE_CONTEXT.set(
        DocumentWriteContext(
            change_source=change_source,
            source_task_id=source_task_id,
            session_key=session_key,
            trace_id=trace_id,
            message_seq_start=message_seq_start,
            message_seq_end=message_seq_end,
            change_summary=change_summary,
            operator_id=operator_id,
        )
    )
    try:
        yield
    finally:
        _DOCUMENT_WRITE_CONTEXT.reset(token)


class DocumentRepository:
    """对 agent.agent_documents 的轻量读写封装层。"""

    def __init__(self, db: Database, *, redis_client: Any | None = None) -> None:
        """初始化文档仓储实例，支持可选 Redis 旁路缓存加速高频读。

    入参说明:
        db: 数据库连接池实例。
        redis_client: 可选异步 Redis 客户端，用于 USER.md 等低频写高频读文档的 Cache-Aside 缓存。

    生产考量: 实例构建时完成必要成员的引用绑定与初始校验，避免运行时空指针异常。
        """
        self._db = db
        self._redis = redis_client

    def set_redis_client(self, redis_client: Any | None) -> None:
        """动态绑定或替换异步 Redis 客户端，供基础设施装配阶段延迟注入。

    入参说明:
        redis_client: 异步 Redis 客户端实例，传 None 时自动回退为直连 PostgreSQL。
        """
        self._redis = redis_client

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        """按 Cache-Aside + Singleflight 策略读取文档正文，命中 Redis 时免查 PostgreSQL，未命中合并回源并回填。"""

        async def _load_from_pg() -> str | None:
            ctx = (
                self._db.acquire_readonly(tenant_key=tenant_key)
                if hasattr(self._db, "acquire_readonly")
                else self._db.acquire()
            )
            async with ctx as conn:
                row = await conn.fetchrow(
                    """
                    SELECT content_markdown
                    FROM agent.agent_documents
                    WHERE user_id = $1
                      AND document_name = $2
                      AND deleted = false
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    tenant_key,
                    doc_name,
                )
            return row["content_markdown"] if row else None

        return await get_or_load_document(
            self._redis, tenant_key, doc_name, _load_from_pg
        )

    async def get_metadata(
        self, tenant_key: str, doc_name: str
    ) -> dict[str, Any] | None:
        """仅返回轻量级文档版本与时间元信息，避免不必要地拉取大字段正文。"""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT metadata_json, updated_at, created_at
                FROM agent.agent_documents
                WHERE user_id = $1
                  AND document_name = $2
                  AND deleted = false
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                tenant_key,
                doc_name,
            )
        if row is None:
            return None
        metadata = _parse_json(row["metadata_json"])
        item = {
            "content_hash": metadata.get("content_hash"),
            "updated_at": row["updated_at"],
            "created_at": row["created_at"],
        }
        return _format_datetime_fields(item, ("updated_at", "created_at"))

    async def list_versions_by_source_tasks(
        self,
        *,
        tenant_key: str,
        source_task_ids: list[str] | tuple[str, ...],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """根据已知的运行时任务 ID 列表反查其产出的历史文档版本记录。"""
        tenant_key = str(tenant_key or "").strip()
        task_ids = [
            str(task_id or "").strip()
            for task_id in source_task_ids
            if str(task_id or "").strip()
        ]
        if not tenant_key or not task_ids:
            return []
        task_ids = task_ids[:50]
        limit = max(1, min(int(limit or 20), 100))
        del tenant_key, task_ids, limit
        return []

    async def list_recent_versions_for_session(
        self,
        *,
        tenant_key: str,
        session_key: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """版本快照黑洞表已下线，返回空列表。"""
        del tenant_key, session_key, limit
        return []

    async def set(
        self,
        tenant_key: str,
        doc_name: str,
        content: str,
        *,
        change_source: str | None = None,
        source_task_id: str | None = None,
        session_key: str | None = None,
        trace_id: str | None = None,
        message_seq_start: int | None = None,
        message_seq_end: int | None = None,
        change_summary: str | None = None,
        operator_id: str | None = None,
    ) -> None:
        """插入或更新一条文档记录(由后处理写入器调用)。"""
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        doc_type = _doc_type(doc_name)
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        ctx = _DOCUMENT_WRITE_CONTEXT.get()
        meta = DocumentWriteContext(
            change_source=change_source
            or (ctx.change_source if ctx else None)
            or "document_repo",
            source_task_id=source_task_id or (ctx.source_task_id if ctx else None),
            session_key=session_key or (ctx.session_key if ctx else None),
            trace_id=trace_id or (ctx.trace_id if ctx else None),
            message_seq_start=message_seq_start
            if message_seq_start is not None
            else (ctx.message_seq_start if ctx else None),
            message_seq_end=message_seq_end
            if message_seq_end is not None
            else (ctx.message_seq_end if ctx else None),
            change_summary=change_summary or (ctx.change_summary if ctx else None),
            operator_id=operator_id or (ctx.operator_id if ctx else None) or "agent",
        )

        await self._pg_set(
            tenant_key=tenant_key,
            doc_name=doc_name,
            doc_type=doc_type,
            content=content,
            content_hash=content_hash,
            meta=meta,
        )
        await invalidate_cached_document(self._redis, tenant_key, doc_name)

    async def _pg_set(
        self,
        *,
        tenant_key: str,
        doc_name: str,
        doc_type: str,
        content: str,
        content_hash: str,
        meta: DocumentWriteContext,
    ) -> None:
        document_id = _document_id(tenant_key, doc_type, doc_name)
        metadata = {
            "content_hash": content_hash,
            "format": "markdown",
            "change_source": _trim(meta.change_source, 64),
            "session_key": _trim(meta.session_key, 256),
            "message_seq_start": meta.message_seq_start,
            "message_seq_end": meta.message_seq_end,
            "operator_id": _trim(meta.operator_id, 255),
        }
        async with self._db.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT version, metadata_json
                    FROM agent.agent_documents
                    WHERE document_id = $1 AND deleted = false
                    LIMIT 1
                    """,
                    document_id,
                )
                if (
                    row
                    and _parse_json(row["metadata_json"]).get("content_hash")
                    == content_hash
                ):
                    return
                next_version = int(row["version"] or 0) + 1 if row else 1
                await conn.execute(
                    """
                    INSERT INTO agent.agent_documents
                        (document_id, user_id, tenant_key, document_type, document_name,
                         content_markdown, content_json, version, source_task_id,
                         metadata_json, created_at, updated_at, deleted)
                    VALUES
                        ($1, $2, $2, $3, $4,
                         $5, '{}'::jsonb, $6, $7,
                         $8::jsonb, now(), now(), false)
                    ON CONFLICT (document_id) DO UPDATE SET
                        content_markdown = EXCLUDED.content_markdown,
                        version = EXCLUDED.version,
                        source_task_id = EXCLUDED.source_task_id,
                        metadata_json = EXCLUDED.metadata_json,
                        updated_at = now(),
                        deleted = false
                    """,
                    document_id,
                    tenant_key,
                    doc_type,
                    doc_name,
                    content,
                    next_version,
                    _trim(meta.source_task_id, 64),
                    json.dumps(metadata, ensure_ascii=False, default=str),
                )


def _trim(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _format_version_row(row: dict[str, Any]) -> dict[str, Any]:
    for key in ("created_at",):
        value = row.get(key)
        if isinstance(value, datetime):
            row[key] = value.strftime("%Y-%m-%d %H:%M:%S")
    return row


def _document_id(tenant_key: str, doc_type: str, doc_name: str) -> str:
    return hashlib.sha256(f"{tenant_key}:{doc_type}:{doc_name}".encode()).hexdigest()[
        :32
    ]


def _format_datetime_fields(
    item: dict[str, Any], keys: tuple[str, ...]
) -> dict[str, Any]:
    for key in keys:
        value = item.get(key)
        if isinstance(value, datetime):
            item[key] = value.strftime("%Y-%m-%d %H:%M:%S")
    return item


USER_EDITABLE_SECTIONS: tuple[str, ...] = (
    "identity",
    "style",
    "skin",
    "lifestyle",
    "goals",
)
_MANAGED_USER_SECTIONS: tuple[str, ...] = ("## Learned Skin Profile",)
_PATCH_POSITIVE_RE = re.compile(
    r"([^\s，。,；;：:()（）]+)\s*(?:[：:]\s*)?(?:强阳性|阳性|\(\+\+?\+?|\+\+)"
)
_PATCH_NEGATIVE_RE = re.compile(r"(?:阴性|\(-\)|未见异常|不过敏)")


def get_markdown_section_body(content: str, section: str) -> str:
    heading = re.escape(f"## {section}")
    m = re.search(rf"(?m)^{heading}[^\n]*\n((?:(?!##\s+).*(?:\n|$))*)", str(content or ""))
    if not m:
        return ""
    body = m.group(1).strip()
    return "" if body == "（无内容）" else body


def patch_user_markdown_section(existing: str, section: str, body: str) -> str:
    base = str(existing or "").strip()
    if not base:
        parts = [f"## {sec}\n\n（无内容）" for sec in USER_EDITABLE_SECTIONS]
        parts.extend(_MANAGED_USER_SECTIONS)
        base = "\n\n".join(parts)
    norm_body = str(body or "").strip() or "（无内容）"
    replacement = f"## {section}\n\n{norm_body}"
    heading_esc = re.escape(f"## {section}")
    pattern = rf"(?m)^{heading_esc}[^\n]*(?:\n(?!##\s+).*)*"
    if re.search(pattern, base):
        return re.sub(pattern, replacement, base, count=1).strip()
    managed_starts = [
        m.start()
        for h in _MANAGED_USER_SECTIONS
        if (m := re.search(rf"(?m)^{re.escape(h)}[^\n]*", base)) is not None
    ]
    if not managed_starts:
        return f"{base}\n\n{replacement}".strip()
    idx = min(managed_starts)
    return f"{base[:idx].rstrip()}\n\n{replacement}\n\n{base[idx:].lstrip()}".strip()


def sync_personal_doc_to_user_md(user_md: str, *, doc_id: str, doc_text: str) -> str:
    """将个人上传报告中的明确阳性过敏原/特殊生理期增量写入 USER.md##skin，附带 doc_id 来源标签以便删文级联清理。"""
    tag = f"personal_doc:{doc_id}"
    new_bullets: list[str] = []
    seen: set[str] = set()
    for raw_line in str(doc_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _PATCH_NEGATIVE_RE.search(line) and not re.search(r"强阳性|阳性|\(\+", line):
            continue
        for m in _PATCH_POSITIVE_RE.finditer(line):
            item = m.group(1).strip(" -*•·：:")
            if item and not _PATCH_NEGATIVE_RE.search(item) and item not in seen:
                seen.add(item)
                new_bullets.append(f"- {item}过敏/阳性 [来源: {tag}]")
        if any(k in line for k in ("妊娠", "怀孕", "孕期", "哺乳期")) and "非孕" not in line and "孕哺期" not in seen:
            seen.add("孕哺期")
            exp = (datetime.now(UTC) + timedelta(days=180)).strftime("%Y-%m-%d")
            new_bullets.append(f"- 孕哺期 [来源: {tag} | expires_at={exp}]")
    if not new_bullets:
        return user_md
    cur_skin = get_markdown_section_body(user_md, "skin")
    kept = [ln for ln in cur_skin.splitlines() if ln.strip() and tag not in ln]
    kept.extend(new_bullets)
    return patch_user_markdown_section(user_md, "skin", "\n".join(kept))


def remove_personal_doc_from_user_md(user_md: str, *, doc_id: str) -> str:
    """删除个人上传文档时，级联移除 USER.md##skin 中来源于该 doc_id 的条目，保留口述画像与测肤区块。"""
    if not user_md or not doc_id:
        return user_md
    tag = f"personal_doc:{doc_id}"
    if tag not in user_md:
        return user_md
    cur_skin = get_markdown_section_body(user_md, "skin")
    kept = [ln for ln in cur_skin.splitlines() if ln.strip() and tag not in ln]
    return patch_user_markdown_section(user_md, "skin", "\n".join(kept))
