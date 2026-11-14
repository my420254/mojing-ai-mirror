"""具体瓶名必须能在用户原话、原文记录或本轮工具返回里找到。"""

from __future__ import annotations

import re
from typing import Any

from simpleclaw.core.messages import UserMessage

from Mojing.agent.memory.product_phrases import phrase_supported, specific_product_phrases
from Mojing.storage.memory_repo import AgentMemory


_SENTENCE_END = re.compile(r"[。！？\n]")
_HOLD_LIMIT = 80
_REPLACEMENT = "这个产品名字我没有记录。"


def sentence_is_ungrounded(sentence: str, allowed: str) -> bool:
    return any(not phrase_supported(phrase, allowed) for phrase in specific_product_phrases(sentence))


class ProductSentenceGate:
    """攒到一句再放行。句里的具体瓶名对不上来源，就换成没记录。"""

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
            if match is None:
                if len(self._buf) >= _HOLD_LIMIT:
                    ready.append(self._take(self._buf))
                    self._buf = ""
                break
            cut = match.end()
            ready.append(self._take(self._buf[:cut]))
            self._buf = self._buf[cut:]
        return ready

    def finish(self) -> str:
        if not self._buf:
            return ""
        tail = self._take(self._buf)
        self._buf = ""
        return tail

    def _take(self, sentence: str) -> str:
        if sentence_is_ungrounded(sentence, self.allowed):
            return _REPLACEMENT
        return sentence


async def load_product_sources(*, question: str, messages: list, db: Any = None, tenant_key: str = "") -> str:
    parts = [str(question or "")]
    for message in messages:
        if isinstance(message, UserMessage):
            text = message.content if isinstance(message.content, str) else ""
            if text:
                parts.append(text)
    if db is not None and str(tenant_key or "").strip():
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
