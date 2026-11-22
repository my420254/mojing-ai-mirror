"""「我之前说的那瓶是哪个」只许引用已经写下的原文。

不读化妆柜，也不把模型新说的名字算进去。原文里没有具体名字，就回答没留下。
"""

from __future__ import annotations

import re
from typing import Any

from Mojing.llm.messages import UserMessage
from Mojing.storage.memory_repo import AgentMemory

_PAST = ("之前", "昨天", "前天", "两天前", "上次", "那天", "前几天")
_WHICH = ("哪个", "哪瓶", "是啥", "是什么", "叫什么", "哪一瓶")
_CATEGORIES = (
    "身体乳",
    "精华",
    "面霜",
    "乳液",
    "防晒",
    "洁面",
    "化妆水",
    "眼霜",
    "洗面奶",
)
_FILLER = re.compile(r"[\s的了是很用说之前天那个这瓶我你都好来着吗呢吧呀啊]")


def asks_which_past_product(question: str) -> bool:
    text = str(question or "")
    return any(word in text for word in _PAST) and any(word in text for word in _WHICH)


def grounded_past_product_reply(question: str, sources: list[str]) -> str | None:
    """命中这类问题时返回必须使用的回复。其他问题返回 None，继续走模型。"""
    if not asks_which_past_product(question):
        return None
    category = _category(question)
    spans = []
    for source in sources:
        span = _specific_span(str(source or ""), category)
        if span:
            spans.append(span)
    if not spans:
        return "这瓶的名字我没留下。"
    return f"你当时说的是：{spans[-1]}"


async def resolve_past_product_reply(
    *,
    question: str,
    messages: list,
    db: Any = None,
    tenant_key: str = "",
) -> str | None:
    if not asks_which_past_product(question):
        return None
    sources = await _memory_sources(db, tenant_key, question)
    sources.extend(_user_sources(messages, question))
    return grounded_past_product_reply(question, sources)


def _category(question: str) -> str:
    for name in _CATEGORIES:
        if name in question:
            return name
    return ""


def _specific_span(text: str, category: str) -> str | None:
    if not text.strip():
        return None
    if category:
        idx = text.find(category)
        if idx < 0:
            return None
        start = max(0, idx - 16)
        end = min(len(text), idx + len(category) + 16)
        span = text[start:end].strip("，。！？,. \n")
    else:
        span = text.strip()
        if len(span) > 40:
            return None
    rest = _FILLER.sub("", span.replace(category, "") if category else span)
    if len(rest) < 2:
        return None
    return span


def _user_sources(messages: list, question: str) -> list[str]:
    sources: list[str] = []
    asked = str(question or "").strip()
    for message in messages:
        if not isinstance(message, UserMessage):
            continue
        text = _message_text(message.content).strip()
        if text and text != asked:
            sources.append(text)
    return sources


async def _memory_sources(db: Any, tenant_key: str, question: str) -> list[str]:
    if db is None or not str(tenant_key or "").strip():
        return []
    try:
        memory = AgentMemory(db, tenant_key=tenant_key, source="main")
        items = await memory.retrieve(query=question, top_k=20)
    except Exception:
        return []
    sources: list[str] = []
    for item in items:
        if getattr(item, "content", ""):
            sources.append(str(item.content))
        if getattr(item, "description", ""):
            sources.append(str(item.description))
    return sources


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return " ".join(part for part in parts if part)
    return str(content or "")
