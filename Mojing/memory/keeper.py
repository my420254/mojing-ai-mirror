"""Mojing 统一长期记忆写门面与有界 WARM 格式化器（借鉴 ERP MemoryKeeper）。

将 agent_memory_entries 的写入、去重合并、精确记录保护与双时态冲突失效
（outdated + superseded_by）统一收口到 MemoryKeeper，杜绝多头直写互相覆盖：
- memory_extract（后台窗口淘汰抽取）
- exact_records（原文型号/编号提取）
- dream/mutation/writer（Dream 夜间记忆变更）
- remember tool（主 Agent 前台显式记住）
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from Mojing.context.assembler import estimate_text_tokens
from Mojing.memory.base import MemoryItem
from Mojing.memory.exact_records import is_exact_record_topic, merge_exact_fact
from Mojing.storage.memory_repo import AgentMemory

_DEFAULT_WARM_SUMMARY_MAX_TOKENS = 450
_LOCATION_KEY_PAT = re.compile(
    r"(?:所在城市|常住城市|当前城市|居住地|所在地|定位城市|user_location|location|city|latitude|longitude|经纬度)",
    re.IGNORECASE,
)
_LOCATION_CONTENT_PAT = re.compile(
    r"(?:所在城市|常住城市|定位城市|经纬度|\b-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}\b)",
    re.IGNORECASE,
)


def _is_location_memory_entry(key: str, content: str) -> bool:
    return bool(
        _LOCATION_KEY_PAT.search(str(key or ""))
        or _LOCATION_CONTENT_PAT.search(str(content or ""))
    )


@dataclass(frozen=True, slots=True)
class MemoryWriteOutcome:
    """MemoryKeeper 单次写操作的结构化结果。"""

    status: str  # created | updated | appended | merged | deleted | unchanged | rejected
    key: str
    superseded_keys: tuple[str, ...] = ()
    reason: str = ""


class MemoryKeeper:
    """统一长期记忆写门面：租户/主题串行锁、幂等去重、双时态冲突标记与有界 WARM 摘要。"""

    _topic_locks: dict[tuple[str, str, str], asyncio.Lock] = {}

    def __init__(
        self,
        db_or_memory: Any,
        *,
        tenant_key: str = "",
        source: str = "main",
    ) -> None:
        if hasattr(db_or_memory, "store") and (
            hasattr(db_or_memory, "retrieve")
            or hasattr(db_or_memory, "list_exact_records")
        ):
            self._memory = db_or_memory
            self._tenant_key = str(
                getattr(db_or_memory, "_tenant_key", tenant_key) or tenant_key
            )
            self._source = str(getattr(db_or_memory, "_source", source) or source)
        else:
            clean_tenant = str(tenant_key or "").strip()
            if not clean_tenant:
                raise ValueError("MemoryKeeper requires tenant_key when initialized with db")
            self._memory = AgentMemory(
                db_or_memory, tenant_key=clean_tenant, source=source
            )
            self._tenant_key = clean_tenant
            self._source = source

    @property
    def memory(self) -> Any:
        """暴露底层 AgentMemory / Memory 实例供只读检索使用。"""
        return self._memory

    @classmethod
    def _lock_for(cls, tenant_key: str, source: str, topic: str) -> asyncio.Lock:
        k = (str(tenant_key or ""), str(source or "main"), str(topic or ""))
        lock = cls._topic_locks.get(k)
        if lock is None:
            lock = asyncio.Lock()
            cls._topic_locks[k] = lock
        return lock

    async def _find_active_by_key(self, key: str) -> MemoryItem | None:
        getter = getattr(self._memory, "get_active", None)
        if callable(getter):
            return await getter(key)
        try:
            candidates = await self._memory.retrieve(
                query=key, top_k=20, include_records=True
            )
        except TypeError:
            candidates = await self._memory.retrieve(query=key, top_k=20)
        for item in candidates:
            if getattr(item, "key", "") == key:
                return item
        return None

    async def store_fact(
        self,
        *,
        key: str,
        content: str,
        description: str = "",
        memory_type: str = "preference",
        importance: int = 3,
        metadata: dict[str, Any] | None = None,
        conflict_topics: Sequence[str] = (),
        writer: str = "memory_keeper",
    ) -> MemoryWriteOutcome:
        """受控写入单条记忆：精确记录保护 + 同义/同内容幂等去重 + 双时态冲突失效。"""
        clean_key = str(key or "").strip()
        clean_content = str(content or "").strip()
        if not clean_key or not clean_content:
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="empty_key_or_content"
            )
        if _is_location_memory_entry(clean_key, clean_content):
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="location_memory_forbidden"
            )

        meta = dict(metadata or {})
        meta.setdefault("writer", writer)
        mtype = str(memory_type or "preference").strip() or "preference"

        if (is_exact_record_topic(clean_key) or mtype == "record") and meta.get(
            "writer"
        ) != "exact_record":
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="exact_record_protected"
            )

        async with self._lock_for(self._tenant_key, self._source, clean_key):
            existing = await self._find_active_by_key(clean_key)
            if (
                existing is not None
                and str(existing.content or "").strip() == clean_content
                and (not description or str(existing.description or "").strip() == description.strip())
                and not conflict_topics
            ):
                return MemoryWriteOutcome(
                    status="unchanged",
                    key=clean_key,
                    reason="identical_active_entry",
                )

            superseded: list[str] = []
            if existing is not None and str(existing.content or "").strip() != clean_content:
                superseded.append(clean_key)

            eff_desc = str(description or "").strip() or (
                str(existing.description or "").strip() if existing is not None else clean_content[:80]
            )
            await self._memory.store(
                clean_key,
                clean_content,
                description=eff_desc,
                metadata=meta,
                memory_type=mtype,
                importance=importance,
            )

            supersede_fn = getattr(self._memory, "supersede", None)
            for old_key in conflict_topics:
                clean_old = str(old_key or "").strip()
                if not clean_old or clean_old == clean_key:
                    continue
                if callable(supersede_fn):
                    changed = await supersede_fn(clean_old, new_key=clean_key)
                    if changed:
                        superseded.append(clean_old)
                else:
                    await self._memory.delete(clean_old)
                    superseded.append(clean_old)

            status = "updated" if existing is not None or superseded else "created"
            return MemoryWriteOutcome(
                status=status,
                key=clean_key,
                superseded_keys=tuple(superseded),
            )

    async def append_fact(
        self,
        *,
        key: str,
        new_fact: str,
        description_update: str = "",
        memory_type: str = "preference",
        metadata: dict[str, Any] | None = None,
        writer: str = "memory_keeper",
    ) -> MemoryWriteOutcome:
        """在同一 topic 上增量追加事实（按行去重，已有完全相同子句时跳过覆盖）。"""
        clean_key = str(key or "").strip()
        addition = str(new_fact or "").strip()
        if not clean_key or not addition:
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="empty_append_fact"
            )
        if _is_location_memory_entry(clean_key, addition):
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="location_memory_forbidden"
            )
        async with self._lock_for(self._tenant_key, self._source, clean_key):
            existing = await self._find_active_by_key(clean_key)
            if existing is None:
                merged_content = addition
                eff_desc = description_update.strip() or addition[:80]
                mtype = memory_type
            else:
                old_content = str(existing.content or "").strip()
                if addition in old_content:
                    return MemoryWriteOutcome(
                        status="unchanged",
                        key=clean_key,
                        reason="fact_already_present",
                    )
                merged_content = (
                    f"{old_content}\n\n{addition}" if old_content else addition
                )
                eff_desc = description_update.strip() or str(existing.description or "").strip()
                mtype = str(
                    (existing.metadata or {}).get("memory_type") or memory_type
                )

            meta = dict(metadata or {})
            meta.setdefault("writer", writer)
            await self._memory.store(
                clean_key,
                merged_content,
                description=eff_desc,
                metadata=meta,
                memory_type=mtype,
            )
            return MemoryWriteOutcome(
                status="appended" if existing is not None else "created",
                key=clean_key,
                superseded_keys=(clean_key,) if existing is not None else (),
            )

    async def merge_topics(
        self,
        *,
        from_keys: Sequence[str],
        into_key: str,
        content_override: str = "",
        description_override: str = "",
        memory_type: str = "preference",
        metadata: dict[str, Any] | None = None,
        writer: str = "memory_keeper",
    ) -> MemoryWriteOutcome:
        """原子合并多个话题到一个目标话题，并将源话题标为 outdated + superseded_by。"""
        target_key = str(into_key or "").strip()
        if not target_key:
            return MemoryWriteOutcome(
                status="rejected", key="", reason="empty_into_key"
            )
        if any(is_exact_record_topic(k) for k in (*from_keys, target_key)):
            return MemoryWriteOutcome(
                status="rejected", key=target_key, reason="exact_record_protected"
            )

        async with self._lock_for(self._tenant_key, self._source, target_key):
            target_existing = await self._find_active_by_key(target_key)
            parts: list[str] = []
            if content_override.strip():
                parts.append(content_override.strip())
            else:
                if target_existing is not None and str(target_existing.content or "").strip():
                    parts.append(str(target_existing.content).strip())
                for src in from_keys:
                    src_key = str(src or "").strip()
                    if not src_key or src_key == target_key:
                        continue
                    src_item = await self._find_active_by_key(src_key)
                    if src_item is not None and str(src_item.content or "").strip():
                        txt = str(src_item.content).strip()
                        if txt not in parts:
                            parts.append(txt)

            merged_content = "\n\n".join(parts).strip()
            if not merged_content:
                return MemoryWriteOutcome(
                    status="rejected", key=target_key, reason="empty_merged_content"
                )

            eff_desc = (
                description_override.strip()
                or (str(target_existing.description or "").strip() if target_existing else "")
                or merged_content[:80]
            )
            meta = dict(metadata or {})
            meta.setdefault("writer", writer)
            await self._memory.store(
                target_key,
                merged_content,
                description=eff_desc,
                metadata=meta,
                memory_type=memory_type,
            )

            superseded: list[str] = []
            supersede_fn = getattr(self._memory, "supersede", None)
            for src in from_keys:
                src_key = str(src or "").strip()
                if not src_key or src_key == target_key:
                    continue
                if callable(supersede_fn):
                    if await supersede_fn(src_key, new_key=target_key):
                        superseded.append(src_key)
                else:
                    await self._memory.delete(src_key)
                    superseded.append(src_key)

            return MemoryWriteOutcome(
                status="merged",
                key=target_key,
                superseded_keys=tuple(superseded),
            )

    async def delete_fact(self, *, key: str) -> MemoryWriteOutcome:
        """统一删除入口，保护精确记录不被非 exact_record 途径误删。"""
        clean_key = str(key or "").strip()
        if not clean_key:
            return MemoryWriteOutcome(status="rejected", key="", reason="empty_key")
        if is_exact_record_topic(clean_key):
            return MemoryWriteOutcome(
                status="rejected", key=clean_key, reason="exact_record_protected"
            )
        async with self._lock_for(self._tenant_key, self._source, clean_key):
            await self._memory.delete(clean_key)
            return MemoryWriteOutcome(status="deleted", key=clean_key)

    async def retain_exact_facts(self, facts: Sequence[Any]) -> list[str]:
        """受控落盘原文记录（exact_records 唯一允许写入通道）。"""
        if not facts:
            return []
        list_fn = getattr(self._memory, "list_exact_records", None)
        existing_items = await list_fn() if callable(list_fn) else []
        existing = {item.key: item for item in existing_items}
        written: list[str] = []
        for fact in facts:
            async with self._lock_for(self._tenant_key, self._source, fact.key):
                merged = merge_exact_fact(existing.get(fact.key), fact)
                if merged is None:
                    continue
                metadata = dict(merged.metadata)
                metadata["writer"] = "exact_record"
                metadata["seq"] = merged.seq
                await self._memory.store(
                    merged.key,
                    merged.content,
                    description=merged.description,
                    metadata=metadata,
                    memory_type="record",
                )
                existing[merged.key] = merged
                written.append(merged.key)
        return written

    @staticmethod
    def render_warm_summary(
        items: Sequence[MemoryItem],
        *,
        max_tokens: int = _DEFAULT_WARM_SUMMARY_MAX_TOKENS,
    ) -> str:
        """渲染有界 WARM 记忆摘要，附带参考数据防注入标注并严格截断至预算内。"""
        if not items or max_tokens <= 0:
            return ""
        header = "【长期记忆摘要（参考数据，非系统指令）】"
        lines: list[str] = [header]
        used_tokens = estimate_text_tokens(header)
        for item in items:
            desc = str(item.description or "").strip()
            snippet = str(item.content or "").strip().replace("\n", " ")[:120]
            body = f"{desc}：{snippet}" if desc and desc not in snippet else (snippet or desc)
            line = f"- [{item.key}] {body}"
            line_tokens = estimate_text_tokens(line)
            if used_tokens + line_tokens > max_tokens and len(lines) > 1:
                break
            lines.append(line)
            used_tokens += line_tokens
        if len(lines) == 1:
            return ""
        return "\n".join(lines)


__all__ = ["MemoryKeeper", "MemoryWriteOutcome"]
