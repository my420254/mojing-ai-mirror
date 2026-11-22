"""具体瓶名必须能在用户原话、原文记录或本轮工具返回里找到。"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger

from Mojing.llm.messages import UserMessage

from Mojing.memory.product_phrases import phrase_supported, specific_product_phrases
from Mojing.services._pg_helpers import is_uuid
from Mojing.storage.memory_repo import AgentMemory

_SENTENCE_END = re.compile(r"[。！？\n]")
_CLAUSE_END = re.compile(r"[，,；;：:]")
_HOLD_LIMIT = 80
_REPLACEMENT = "这个产品名字我没有记录。"


def sentence_is_ungrounded(sentence: str, allowed: str) -> bool:
    return any(
        not phrase_supported(phrase, allowed)
        for phrase in specific_product_phrases(sentence)
    )


class ProductSentenceGate:
    """攒到一句再放行。句里的具体瓶名对不上来源，就换成没记录。不含具体瓶名的分句在逗号处即可流式放行。"""

    def __init__(self, allowed: str) -> None:
        self.allowed = allowed
        self._buf = ""

    def add_source(self, text: str) -> None:
        extra = str(text or "").strip()
        if extra:
            self.allowed = f"{self.allowed}\n{extra}"

    def push(self, token: str) -> list[str]:
        self._buf += str(token or "")
        ready: list[str] = []
        while True:
            match = _SENTENCE_END.search(self._buf)
            if match is not None:
                cut = match.end()
                ready.append(self._take(self._buf[:cut]))
                self._buf = self._buf[cut:]
                continue
            clause_match = _CLAUSE_END.search(self._buf)
            if clause_match is not None:
                cut = clause_match.end()
                candidate = self._buf[:cut]
                if not specific_product_phrases(candidate):
                    ready.append(candidate)
                    self._buf = self._buf[cut:]
                    continue
            if len(self._buf) >= _HOLD_LIMIT:
                ready.append(self._take(self._buf))
                self._buf = ""
            break
        return ready

    def finish(self) -> str:
        if not self._buf:
            return ""
        tail = self._take(self._buf)
        self._buf = ""
        return tail

    def _take(self, sentence: str) -> str:
        if sentence_is_ungrounded(sentence, self.allowed):
            phrases = specific_product_phrases(sentence)
            logger.warning(
                "ProductSentenceGate blocked sentence={!r} phrases={} allowed_len={}",
                sentence,
                phrases,
                len(self.allowed),
            )
            return f"{_REPLACEMENT}\n" if sentence.endswith("\n") else _REPLACEMENT
        return sentence


async def load_product_sources(
    *, question: str, messages: list, db: Any = None, tenant_key: str = ""
) -> str:
    parts = [str(question or "")]
    for message in messages:
        if isinstance(message, UserMessage):
            text = message.content if isinstance(message.content, str) else ""
            if text:
                parts.append(text)
    if db is not None and str(tenant_key or "").strip():
        if is_uuid(tenant_key):
            try:
                async with db.acquire() as conn:
                    rows = await conn.fetch(
                        """
                        SELECT brand, product_name, category
                        FROM backend.skincare_cabinet_products
                        WHERE user_id = $1::uuid AND deleted = FALSE
                        """,
                        str(tenant_key).strip(),
                    )
                for row in rows:
                    brand = str(row.get("brand") or "").strip()
                    pname = str(row.get("product_name") or "").strip()
                    category = str(row.get("category") or "").strip()
                    if brand or pname:
                        parts.append(f"{brand}{pname}")
                        parts.append(f"{brand} {pname}".strip())
                    if brand and category:
                        parts.append(f"{brand}{category}")
                        parts.append(f"{brand} {category}")
                    if category:
                        parts.append(category)
            except Exception as exc:
                logger.warning("product_grounding cabinet query failed tenant={}: {}", tenant_key, exc)
        try:
            memory = AgentMemory(db, tenant_key=tenant_key, source="main")
            items = await memory.retrieve(query=question, top_k=20)
        except Exception:
            items = []
        for item in items:
            if getattr(item, "content", ""):
                parts.append(str(item.content))
            if getattr(item, "description", ""):
                parts.append(str(item.description))
    return "\n".join(part for part in parts if part)
