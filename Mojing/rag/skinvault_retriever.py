"""面向 ''agent.skinvault_rag_chunks'' 成分百科库的 pgvector 向量 + 结构化词法混合检索器。"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_PREGNANCY_TOKENS = ("孕", "怀孕", "备孕", "妊娠", "哺乳", "孕妇")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9\+\-\.]+|[\u4e00-\u9fff]{2,}")
_PRE_RETRIEVE_TRIGGERS = (
    "烟酰胺",
    "水杨酸",
    "果酸",
    "甘醇酸",
    "杏仁酸",
    "乳糖酸",
    "壬二酸",
    "视黄醇",
    "a醇",
    "a醛",
    "a酯",
    "hpr",
    "维a酸",
    "阿达帕林",
    "异维a酸",
    "左旋维c",
    "原型维c",
    "vc",
    "维c",
    "玻色因",
    "蓝铜胜肽",
    "胜肽",
    "六胜肽",
    "光甘草定",
    "传明酸",
    "氨甲环酸",
    "熊果苷",
    "曲酸",
    "377",
    "苯乙基间苯二酚",
    "神经酰胺",
    "角鲨烷",
    "泛醇",
    "b5",
    "积雪草",
    "依克多因",
    "透明质酸",
    "玻尿酸",
    "阿魏酸",
    "麦角硫因",
    "辅酶q10",
    "过氧苯甲酰",
    "班赛",
    "克林霉素",
    "mit",
    "cmit",
    "卡松",
    "尼泊金酯",
    "苯氧乙醇",
    "防腐剂",
    "酒精",
    "香精",
    "机制",
    "靶点",
    "配伍",
    "冲突",
    "叠加",
    "能不能一起",
    "一起用",
    "建立耐受",
    "耐受",
    "ph",
    "比例",
    "浓度",
    "转化",
    "代谢",
    "刺激",
    "反黑",
    "脱皮",
    "爆痘",
    "屏障受损",
    "泛红",
    "红血丝",
    "玫瑰痤疮",
    "脂溢性皮炎",
    "特应性皮炎",
    "湿疹",
    "黄褐斑",
    "色沉",
    "痘印",
    "闭口",
    "粉刺",
    "黑头",
    "光老化",
    "防晒",
    "spf",
    "pa",
    "过敏",
    "刺痛",
    "灼热",
    "起疹",
    "孕期",
    "怀孕",
    "备孕",
    "妊娠",
    "孕妇",
    "哺乳",
    "喂奶",
    "经期",
    "医美术后",
    "刷酸",
)
_SKIN_DOMAIN_PATTERN = re.compile(
    r"(成分|活性物|酸类|美白|抗老|抗衰|祛痘|修护|敏感肌|激素|维[aAcCeE]|[0-9]+%)"
)


def should_pre_retrieve(query: str) -> bool:
    """当用户提问涉及成分药理、配伍禁忌、皮肤科护理或孕期安全红线时返回 True。"""
    q = str(query or "").strip().lower()
    if not q:
        return False
    return any(tok in q for tok in _PRE_RETRIEVE_TRIGGERS) or bool(
        _SKIN_DOMAIN_PATTERN.search(q)
    )


def format_rag_context(chunks: Sequence[SkinVaultChunk]) -> str:
    """将检索命中的 SkinVault 成分片段格式化为精简且带出处引用的动态上下文段落。"""
    if not chunks:
        return ""
    lines = [
        "## SkinVault 权威药理与红线参考（仅作当前轮事实依据，回答时精准引用关键机制/比例/禁忌）"
    ]
    for c in chunks:
        flag = "【妊娠禁忌红线】" if c.pregnancy_risk else ""
        lines.append(f"- [{c.doc_id}] {flag}{c.title}：{c.content}")
    return "\n".join(lines)


def format_skinvault_search_payload(
    query: str,
    chunks: Sequence[SkinVaultChunk],
    *,
    response_format: str = "detailed",
) -> dict[str, Any]:
    """将 SkinVault 检索片段序列化为详尽或精简版 JSON 载荷(未命中时附带 ''next_step'' 指引)。"""
    fmt = (
        "concise"
        if str(response_format or "").strip().lower() == "concise"
        else "detailed"
    )
    results: list[dict[str, Any]] = []
    for c in chunks:
        if fmt == "concise":
            text = str(c.content or "").strip()
            snippet = text if len(text) <= 160 else text[:157].rstrip() + "..."
            results.append(
                {
                    "doc_id": c.doc_id,
                    "category": c.category,
                    "title": c.title,
                    "content": snippet,
                    "pregnancy_risk": c.pregnancy_risk,
                }
            )
        else:
            results.append(
                {
                    "doc_id": c.doc_id,
                    "category": c.category,
                    "title": c.title,
                    "content": c.content,
                    "pregnancy_risk": c.pregnancy_risk,
                    "risk": c.risk,
                    "ingredients": list(c.ingredients),
                    "score": c.score,
                }
            )
    payload: dict[str, Any] = {
        "ok": True,
        "query": query,
        "response_format": fmt,
        "count": len(chunks),
        "results": results,
    }
    if not chunks:
        payload["next_step"] = (
            "未检索到匹配切片。请尝试使用通用成分别名（如视黄醇/A醇、水杨酸、烟酰胺）"
            "或将 category 设为 'all' 后重检；若仍无命中，请诚实告知知识库暂无专门条目。"
        )
    return payload


@dataclass(frozen=True)
class SkinVaultChunk:
    doc_id: str
    category: str
    title: str
    content: str
    pregnancy_risk: bool
    risk: str
    ingredients: tuple[str, ...]
    score: float


def _extract_terms(text: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for m in _TOKEN_RE.finditer(str(text or "").lower()):
        tok = m.group(0)
        if tok not in seen:
            seen.add(tok)
            terms.append(tok)
        if re.fullmatch(r"[\u4e00-\u9fff]+", tok) and len(tok) > 2:
            for i in range(len(tok) - 1):
                bg = tok[i : i + 2]
                if bg not in seen:
                    seen.add(bg)
                    terms.append(bg)
    return terms


def _parse_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def score_chunk(
    *,
    query: str,
    title: str,
    content: str,
    metadata: dict[str, Any],
    pregnancy_risk: bool,
    vector_score: float = 0.0,
) -> float:
    """计算融合向量余弦相似度、精确成分名命中加权与词面重合度的综合相关性得分。"""
    q_lower = str(query or "").strip().lower()
    if not q_lower:
        return round(vector_score, 4)

    title_l = title.lower()
    content_l = content.lower()
    ingredients = [
        str(i).strip() for i in (metadata.get("ingredients") or []) if str(i).strip()
    ]

    score = float(vector_score) * 3.0
    for ing in ingredients:
        if ing.lower() in q_lower:
            score += 4.0

    for term in _extract_terms(q_lower):
        if term in title_l:
            score += 1.5
        elif term in content_l:
            score += 0.6

    if pregnancy_risk and any(tok in q_lower for tok in _PREGNANCY_TOKENS):
        score += 2.5

    return round(score, 4)


class SkinVaultRetriever:
    """查询 ''agent.skinvault_rag_chunks'' 公共药理知识库，结合 pgvector 余弦召回与词法精排。"""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def search(
        self,
        query: str,
        *,
        category: str | None = None,
        top_k: int = 3,
        query_embedding: Sequence[float] | None = None,
    ) -> list[SkinVaultChunk]:
        q = str(query or "").strip()
        if not q or self._db is None or not hasattr(self._db, "fetch"):
            return []

        limit_k = max(1, min(10, int(top_k)))
        if query_embedding is None:
            try:
                import asyncio

                from Mojing.rag.embedder import aembed_query

                query_embedding = await asyncio.wait_for(
                    aembed_query(q), timeout=0.35
                )
            except Exception as exc:
                from loguru import logger

                logger.warning(
                    "SkinVault query embedding unavailable, degrading to lexical: {}: {}",
                    type(exc).__name__,
                    exc,
                )
                query_embedding = None
        params: list[Any] = []
        where_parts: list[str] = []
        if category and str(category).strip():
            params.append(str(category).strip())
            where_parts.append(f"category = ${len(params)}")
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        if query_embedding is not None:
            vec_literal = (
                "[" + ",".join(f"{float(v):.6f}" for v in query_embedding) + "]"
            )
            params.append(vec_literal)
            vec_idx = len(params)
            sql = (
                "SELECT doc_id, category, title, content, metadata_json, pregnancy_risk, "
                f"CASE WHEN embedding IS NOT NULL THEN 1.0 - (embedding <=> ${vec_idx}::vector) ELSE 0.0 END AS vec_score "
                f"FROM agent.skinvault_rag_chunks {where_sql} "
                f"ORDER BY vec_score DESC LIMIT {max(limit_k * 6, 30)}"
            )
        else:
            sql = (
                "SELECT doc_id, category, title, content, metadata_json, pregnancy_risk, 0.0 AS vec_score "
                f"FROM agent.skinvault_rag_chunks {where_sql}"
            )

        rows = await self._db.fetch(sql, *params)
        scored: list[SkinVaultChunk] = []
        for row in rows:
            meta = _parse_metadata(
                row.get("metadata_json")
                if hasattr(row, "get")
                else row["metadata_json"]
            )
            title = str(row["title"] or "")
            content = str(row["content"] or "")
            preg = bool(row["pregnancy_risk"])
            vec_score = float(row["vec_score"] or 0.0)
            s = score_chunk(
                query=q,
                title=title,
                content=content,
                metadata=meta,
                pregnancy_risk=preg,
                vector_score=vec_score,
            )
            if query_embedding is not None:
                if vec_score < 0.45 and s < 4.0:
                    continue
                if s < 1.35:
                    continue
            elif s <= 0.0:
                continue
            scored.append(
                SkinVaultChunk(
                    doc_id=str(row["doc_id"]),
                    category=str(row["category"]),
                    title=title,
                    content=content,
                    pregnancy_risk=preg,
                    risk=str(meta.get("risk") or ""),
                    ingredients=tuple(str(x) for x in (meta.get("ingredients") or [])),
                    score=s,
                )
            )
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit_k]
