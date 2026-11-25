"""个人安全本体仓库与后台预编译（过敏原 / 孕哺期 / 医美术后 / 皮肤百科 <= 350 字）。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

_POSITIVE_ALLERGEN_PAT = re.compile(
    r"([^\s，。,；;：:()（）]+)\s*(?:[：:]\s*)?(?:强阳性|阳性|\(\+\+?\+?|\+\+)"
)
_NEGATIVE_PAT = re.compile(r"(?:阴性|\(-\)|未见异常|不过敏)")
_WIKI_MAX_CHARS = 350


def extract_positive_safety_records(text: str) -> list[dict[str, Any]]:
    """从斑贴报告或个人文档文本中抽取确诊阳性过敏原与孕哺/术后状态，过滤阴性项。"""
    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _NEGATIVE_PAT.search(line) and not re.search(r"强阳性|阳性|\(\+", line):
            continue
        for m in _POSITIVE_ALLERGEN_PAT.finditer(line):
            item = m.group(1).strip(" -*•·：:")
            if item and not _NEGATIVE_PAT.search(item):
                key = ("allergen", item)
                if key not in seen:
                    seen.add(key)
                    records.append(
                        {
                            "category": "allergen",
                            "item_name": item,
                            "polarity": "positive",
                        }
                    )
        if any(k in line for k in ("妊娠", "怀孕", "孕期", "哺乳期")) and "非孕" not in line:
            key = ("pregnancy_lactation", "孕哺期")
            if key not in seen:
                seen.add(key)
                records.append(
                    {
                        "category": "pregnancy_lactation",
                        "item_name": "孕哺期",
                        "polarity": "positive",
                        "expires_at": datetime.now(UTC) + timedelta(days=180),
                    }
                )
    return records


def compile_skin_wiki_overview(
    existing_md: str,
    *,
    summary_points: list[str] | None = None,
    max_chars: int = _WIKI_MAX_CHARS,
) -> str:
    """写新替旧编译浓缩《肤质与近况总览》，严格保证字符数 <= 350。"""
    header = "# 肤质与近况总览"
    lines: list[str] = []
    for line in str(existing_md or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s not in lines:
            lines.append(s)
    for pt in summary_points or ():
        clean_pt = str(pt or "").strip()
        if not clean_pt:
            continue
        bullet = clean_pt if clean_pt.startswith("-") else f"- {clean_pt}"
        # 写新替旧：保留最新同前缀或追加在末尾
        lines = [ln for ln in lines if ln != bullet]
        lines.append(bullet)

    # 优先保留最新要点，确保总长度严格 <= max_chars
    selected: list[str] = []
    for ln in reversed(lines):
        candidate = "\n".join([header, *reversed([*selected, ln])])
        if len(candidate) <= max_chars:
            selected.append(ln)
        elif not selected:
            budget = max(10, max_chars - len(header) - 1)
            selected.append(ln[:budget])
            break
        else:
            break
    result = "\n".join([header, *reversed(selected)]).strip()
    return result[:max_chars]


class SafetyOntologyRepo:
    """PostgreSQL `agent.user_safety_ontology` 读写仓库。"""

    def __init__(self, db: Any | None) -> None:
        self._db = db

    @staticmethod
    def _make_id(user_id: str, category: str, item_name: str, source_type: str, source_id: str) -> str:
        raw = f"{user_id}|{category}|{item_name}|{source_type}|{source_id}"
        return "ont_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    async def upsert_records(
        self,
        user_id: str,
        records: list[dict[str, Any]],
        *,
        source_type: str,
        source_id: str = "",
    ) -> int:
        if self._db is None or not user_id or not records:
            return 0
        count = 0
        async with self._db.acquire() as conn:
            for rec in records:
                if str(rec.get("polarity") or "positive").lower() != "positive":
                    continue
                category = str(rec.get("category") or "").strip()
                item_name = str(rec.get("item_name") or "").strip()
                if not category or not item_name:
                    continue
                expires_at = rec.get("expires_at")
                if category == "pregnancy_lactation" and expires_at is None:
                    expires_at = datetime.now(UTC) + timedelta(days=180)
                ont_id = self._make_id(user_id, category, item_name, source_type, source_id)
                await conn.execute(
                    """
                    INSERT INTO agent.user_safety_ontology (
                        ontology_id, user_id, category, item_name, polarity,
                        source_type, source_id, expires_at, metadata_json, deleted
                    )
                    VALUES ($1, $2, $3, $4, 'positive', $5, $6, $7, $8::jsonb, FALSE)
                    ON CONFLICT (ontology_id) DO UPDATE SET
                        expires_at = EXCLUDED.expires_at,
                        metadata_json = EXCLUDED.metadata_json,
                        deleted = FALSE,
                        updated_at = NOW()
                    """,
                    ont_id,
                    str(user_id),
                    category,
                    item_name,
                    source_type,
                    source_id,
                    expires_at,
                    json.dumps(rec.get("metadata") or {}, ensure_ascii=False),
                )
                count += 1
        return count

    async def delete_by_source(
        self,
        user_id: str,
        *,
        source_type: str,
        source_id: str,
    ) -> int:
        if self._db is None or not user_id or not source_id:
            return 0
        async with self._db.acquire() as conn:
            res = await conn.execute(
                """
                UPDATE agent.user_safety_ontology
                SET deleted = TRUE, updated_at = NOW()
                WHERE user_id = $1 AND source_type = $2 AND source_id = $3 AND deleted = FALSE
                """,
                str(user_id),
                source_type,
                source_id,
            )
        if isinstance(res, str) and res.startswith("UPDATE "):
            try:
                return int(res.split()[-1])
            except ValueError:
                return 0
        return 0

    async def list_active(self, user_id: str) -> list[dict[str, Any]]:
        if self._db is None or not user_id:
            return []
        acq = self._db.acquire_readonly if hasattr(self._db, "acquire_readonly") else self._db.acquire
        async with acq() as conn:
            rows = await conn.fetch(
                """
                SELECT ontology_id, category, item_name, source_type, source_id, expires_at
                FROM agent.user_safety_ontology
                WHERE user_id = $1
                  AND deleted = FALSE
                  AND (expires_at IS NULL OR expires_at > NOW())
                ORDER BY updated_at DESC
                LIMIT 50
                """,
                str(user_id),
            )
        return [dict(r) for r in rows]
