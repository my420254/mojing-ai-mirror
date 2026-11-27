"""Dream 记忆变更集的确定性事务写入器(消除模型直接改库的幻觉风险)。"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from Mojing.memory.exact_records import is_exact_record_topic
from Mojing.memory.keeper import MemoryKeeper
from Mojing.storage.document_repo import (
    MAX_SKIN_NOTES_CHARS,
    USER_EDITABLE_SECTIONS,
    get_markdown_section_body,
    patch_user_markdown_section,
)
from Mojing.subagent.dream.protocol import MemoryChangeSet

_RAW_GPS_RE = re.compile(r"(?<!\d)-?\d{1,2}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}(?!\d)")
_EXPIRES_AT_RE = re.compile(
    r"expires_at\s*[=:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9:.+\-Zz]+)?)",
    re.IGNORECASE,
)


def _is_expired(line: str, now_utc: datetime) -> bool:
    m = _EXPIRES_AT_RE.search(line)
    if not m:
        return False
    raw = m.group(1).strip()
    if len(raw) == 10:
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date() < now_utc.date()
        except ValueError:
            return False
    norm = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return False
    dt_utc = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt_utc < now_utc


def _active_redlines(section_body: str, now_utc: datetime) -> list[str]:
    out: list[str] = []
    for ln in str(section_body or "").splitlines():
        s = ln.strip()
        if s.startswith("-") and "[来源:" in s and not _is_expired(s, now_utc):
            out.append(s)
    return out


class DocumentUpdateWriter:
    """Dream 睡眠对账专用的双 .md 档案受控写入器（强制校验溯源证据、禁存定位、保护有效红线与字数上限）。"""

    def __init__(self, document_repo: Any) -> None:
        self._doc_repo = document_repo

    async def apply(
        self,
        *,
        tenant_key: str,
        doc_name: str,
        content: str,
        reason: str,
        evidence_refs: dict[str, Any] | None,
        section: str = "",
        superseded_redlines: list[str] | None = None,
    ) -> dict[str, Any]:
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            return {"ok": False, "status": "rejected", "reason": "missing_reason"}
        if not isinstance(evidence_refs, dict) or not any(
            bool(v) for v in evidence_refs.values()
        ):
            return {"ok": False, "status": "rejected", "reason": "missing_evidence_refs"}
        clean_content = str(content or "").strip()
        if not clean_content:
            return {"ok": False, "status": "rejected", "reason": "empty_content"}
        if _RAW_GPS_RE.search(clean_content):
            return {
                "ok": False,
                "status": "rejected",
                "reason": "raw_gps_coordinates_forbidden",
            }

        if doc_name == "SKIN_NOTES.md":
            if len(clean_content) > MAX_SKIN_NOTES_CHARS:
                return {
                    "ok": False,
                    "status": "rejected",
                    "reason": f"skin_notes_exceeds_{MAX_SKIN_NOTES_CHARS}_chars",
                }
            existing = await self._doc_repo.get(tenant_key, "SKIN_NOTES.md") or ""
            if existing.strip() == clean_content:
                return {"ok": True, "status": "noop", "applied_count": 0}
            await self._doc_repo.set(
                tenant_key,
                "SKIN_NOTES.md",
                clean_content,
                change_source="dream_subagent",
                change_summary=clean_reason,
            )
            return {
                "ok": True,
                "status": "applied",
                "doc_name": "SKIN_NOTES.md",
                "applied_count": 1,
            }

        if doc_name == "USER.md":
            sec = str(section or "").strip()
            if sec not in USER_EDITABLE_SECTIONS:
                return {
                    "ok": False,
                    "status": "rejected",
                    "reason": "invalid_user_md_section",
                }
            if re.search(r"(?m)^#{1,2}\s+", clean_content) or "Learned Skin Profile" in clean_content:
                return {
                    "ok": False,
                    "status": "rejected",
                    "reason": "heading_or_managed_profile_forbidden",
                }
            existing_user = await self._doc_repo.get(tenant_key, "USER.md") or ""
            if sec == "skin":
                now_utc = datetime.now(UTC)
                superseded_set = {
                    str(x or "").strip() for x in (superseded_redlines or []) if str(x or "").strip()
                }
                for redline in _active_redlines(
                    get_markdown_section_body(existing_user, "skin"), now_utc
                ):
                    if redline not in clean_content and redline not in superseded_set:
                        return {
                            "ok": False,
                            "status": "rejected",
                            "reason": "active_safety_redline_protected",
                            "missing_redline": redline,
                        }
            updated = patch_user_markdown_section(existing_user, sec, clean_content)
            if updated == existing_user.strip():
                return {"ok": True, "status": "noop", "applied_count": 0}
            await self._doc_repo.set(
                tenant_key,
                "USER.md",
                updated,
                change_source="dream_subagent",
                change_summary=f"USER.md#{sec}: {clean_reason}",
            )
            return {
                "ok": True,
                "status": "applied",
                "doc_name": "USER.md",
                "section": sec,
                "applied_count": 1,
            }

        return {"ok": False, "status": "rejected", "reason": "unsupported_doc_name"}


class MemoryChangeSetWriter:
    def __init__(self, db: Any) -> None:
        self._db = db

    async def apply(
        self,
        *,
        tenant_key: str,
        changeset: MemoryChangeSet,
        full_mutation_allowed: bool,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for action in changeset.actions:
            allowed = full_mutation_allowed or (
                action.memory_type == "skin" and action.source == "main"
            )
            if not allowed:
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "mutation_disabled",
                    }
                )
                continue
            keeper = MemoryKeeper(self._db, tenant_key=tenant_key, source=action.source)
            if action.memory_type == "record" or is_exact_record_topic(
                action.target_topic
            ):
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "exact_record_protected",
                    }
                )
                continue
            if any(is_exact_record_topic(topic) for topic in action.merge_from_topics):
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "exact_record_protected",
                    }
                )
                continue
            if action.operation == "noop":
                results.append({"action_id": action.action_id, "status": "noop"})
                continue
            if action.operation == "delete":
                await keeper.delete_fact(key=action.target_topic)
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "applied",
                        "operation": "delete",
                    }
                )
                continue
            if not action.target_topic or not action.description or not action.content:
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "missing_memory_fields",
                    }
                )
                continue
            meta = {
                "change_source": "dream_subagent",
                "action_id": action.action_id,
                "reason": action.reason,
                "confidence": action.confidence,
                "evidence_refs": action.evidence_refs,
            }
            if action.operation == "merge" and action.merge_from_topics:
                await keeper.merge_topics(
                    from_keys=action.merge_from_topics,
                    into_key=action.target_topic,
                    content_override=action.content,
                    description_override=action.description,
                    memory_type=action.memory_type,
                    metadata=meta,
                    writer="dream_subagent",
                )
            else:
                await keeper.store_fact(
                    key=action.target_topic,
                    content=action.content,
                    description=action.description,
                    memory_type=action.memory_type,
                    metadata=meta,
                    writer="dream_subagent",
                )
            results.append(
                {
                    "action_id": action.action_id,
                    "status": "applied",
                    "operation": action.operation,
                }
            )
        return {
            "ok": all(item["status"] != "rejected" for item in results),
            "results": results,
            "applied_count": sum(1 for item in results if item["status"] == "applied"),
        }
