"""把商品型号和护肤柜编号按原文留下。

话题记忆可以改写，这两类不行。值必须是用户原话或工具 JSON 里真实出现过的子串。
同一条型号后来被用户改口，新的为准，旧的标成已作废。工具返回的 product_id
和用户嘴里的型号分成两条，数字对不上就两张都留着，不合成一个新编号。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from Mojing.infra.json_utils import parse_json_safe as _parse_json
from Mojing.llm.messages import AssistantMessage, ToolResultMessage, UserMessage
from Mojing.memory.product_phrases import specific_product_phrases

_EXACT_WRITER = "exact_record"
_RECORD_TYPE = "record"
_CABINET_TOOLS = {
    "lookup_skincare_cabinet_product_status",
    "confirm_skincare_cabinet_record",
    "list_skincare_cabinet_products",
}
_MODEL_RE = re.compile(
    r"(?:^|[\s，。！？,])(?P<subject>[\u4e00-\u9fffA-Za-z0-9]{0,8})"
    r"(?P<slot>型号|色号|规格)(?:是|为|：|:)\s*(?P<value>[A-Za-z0-9\u4e00-\u9fff][\w.\-\u4e00-\u9fff]{0,31})"
)
_PHONE_RE = re.compile(r"手机号|电话号码|电话是|手机是")
_MAX_PREVIOUS = 5


@dataclass(slots=True)
class ExactFact:
    key: str
    content: str
    description: str
    seq: int
    metadata: dict[str, Any] = field(default_factory=dict)


def is_exact_record_topic(topic: str) -> bool:
    text = str(topic or "")
    return text.startswith(
        ("product_model:", "product_mention:", "cabinet:", "product_id:")
    )


def extract_exact_facts(
    messages: list, *, seq_base: int | None = None
) -> list[ExactFact]:
    """从一轮将被移出窗口的消息里抄下型号和柜内编号。"""
    base = int(time.time() * 1000) if seq_base is None else int(seq_base)
    facts: list[ExactFact] = []
    tool_names = _tool_names_by_call(messages)
    for index, message in enumerate(messages):
        seq = base + index
        if isinstance(message, UserMessage):
            facts.extend(_facts_from_user(_message_text(message.content), seq))
        elif isinstance(message, ToolResultMessage):
            c_id = getattr(message, "tool_call_id", None) or getattr(
                message, "call_id", ""
            )
            name = tool_names.get(str(c_id or ""))
            if name in _CABINET_TOOLS:
                facts.extend(_facts_from_cabinet_tool(str(message.content or ""), seq))
    return _dedupe_newer(facts)


def merge_exact_fact(existing: Any | None, incoming: ExactFact) -> ExactFact | None:
    """同一键的新说法覆盖旧说法。更旧的重放不再改写。完全相同则不写。"""
    if existing is None:
        return incoming
    old_seq = int((getattr(existing, "metadata", None) or {}).get("seq") or 0)
    old_content = str(getattr(existing, "content", "") or "")
    if incoming.content == old_content:
        return None
    if incoming.seq < old_seq:
        return None
    previous = list((getattr(existing, "metadata", None) or {}).get("previous") or [])
    previous = [{"content": old_content, "seq": old_seq}, *previous][:_MAX_PREVIOUS]
    metadata = dict(incoming.metadata)
    metadata["previous"] = previous
    return ExactFact(
        key=incoming.key,
        content=incoming.content,
        description=incoming.description,
        seq=incoming.seq,
        metadata=metadata,
    )


def format_pinned_records(items: list) -> str:
    if not items:
        return ""
    lines = [
        "# 原文记录",
        "下面的型号和产品编号是从用户原话或护肤柜工具结果里原样抄下的，没有改写。",
        "回答型号、色号、规格、product_id 时只能照抄这里。",
        "这里没有的编号，要说「这个编号我没记下」，不要编一个。",
        "标成已作废的是用户后来改口前的旧说法，不要再说。",
        "用户嘴里的型号和工具返回的 product_id 对不上时，两张都照实说，不要合成一个新编号。",
    ]
    for item in items:
        lines.append(f"- {getattr(item, 'content', '')}")
        metadata = getattr(item, "metadata", None) or {}
        for old in metadata.get("previous") or []:
            old_content = str((old or {}).get("content") or "").strip()
            if old_content:
                lines.append(f"  - 已作废：{old_content}")
    return "\n".join(lines)


async def retain_exact_records(
    memory: Any, messages: list, *, seq_base: int | None = None
) -> list[str]:
    """写入原文记录。返回这次真正落下的键。"""
    incoming = extract_exact_facts(messages, seq_base=seq_base)
    if not incoming:
        return []
    existing_items = await memory.list_exact_records()
    existing = {item.key: item for item in existing_items}
    written: list[str] = []
    for fact in incoming:
        merged = merge_exact_fact(existing.get(fact.key), fact)
        if merged is None:
            continue
        metadata = dict(merged.metadata)
        metadata["writer"] = _EXACT_WRITER
        metadata["seq"] = merged.seq
        await memory.store(
            merged.key,
            merged.content,
            description=merged.description,
            metadata=metadata,
            memory_type=_RECORD_TYPE,
        )
        existing[merged.key] = merged
        written.append(merged.key)
    return written


def _facts_from_user(text: str, seq: int) -> list[ExactFact]:
    if not text.strip():
        return []
    phone_context = _PHONE_RE.search(text) is not None
    facts: list[ExactFact] = []
    for match in _MODEL_RE.finditer(text):
        value = str(match.group("value") or "").strip()
        slot = str(match.group("slot") or "").strip()
        subject = str(match.group("subject") or "").strip()
        if not value or value not in text or not any(ch.isdigit() for ch in value):
            continue
        if phone_context and value.isdigit() and len(value) >= 7:
            continue
        quote = match.group(0).strip()
        if quote not in text:
            continue
        label = f"{subject}的{slot}" if subject else slot
        key = f"product_model:{subject or slot}:{slot}"
        facts.append(
            ExactFact(
                key=key,
                content=f"{label}是{value}（用户原话）",
                description=value,
                seq=seq,
                metadata={
                    "kind": "product_model",
                    "slot": slot,
                    "subject": subject,
                    "value": value,
                },
            )
        )
    for phrase in specific_product_phrases(text):
        if phrase not in text:
            continue
        facts.append(
            ExactFact(
                key=f"product_mention:{phrase}",
                content=f"{phrase}（用户原话）",
                description=phrase,
                seq=seq,
                metadata={"kind": "product_mention", "value": phrase},
            )
        )
    return facts


def _facts_from_cabinet_tool(raw: str, seq: int) -> list[ExactFact]:
    parsed = _parse_json(raw)
    if parsed is None:
        return []
    facts: list[ExactFact] = []
    for obj in _walk_dicts(parsed):
        product_id = str(obj.get("product_id") or obj.get("id") or "").strip()
        brand = str(obj.get("brand") or "").strip()
        product_name = str(obj.get("product_name") or "").strip()
        if not product_id or not product_id.isdigit():
            continue
        if product_id not in raw:
            continue
        if brand and brand not in raw:
            continue
        if product_name and product_name not in raw:
            continue
        if brand and product_name:
            key = f"cabinet:{brand}:{product_name}"
            content = (
                f"{brand} {product_name} 的 product_id 是 {product_id}（护肤柜返回）"
            )
        else:
            key = f"product_id:{product_id}"
            content = f"product_id 是 {product_id}（护肤柜返回）"
        facts.append(
            ExactFact(
                key=key,
                content=content,
                description=product_id,
                seq=seq,
                metadata={
                    "kind": "product_id",
                    "value": product_id,
                    "brand": brand,
                    "product_name": product_name,
                },
            )
        )
    return facts


def _dedupe_newer(facts: list[ExactFact]) -> list[ExactFact]:
    chosen: dict[str, ExactFact] = {}
    for fact in facts:
        current = chosen.get(fact.key)
        if current is None or fact.seq >= current.seq:
            if current is not None and fact.content != current.content:
                previous = list(fact.metadata.get("previous") or [])
                previous = [
                    {"content": current.content, "seq": current.seq},
                    *previous,
                ][:_MAX_PREVIOUS]
                fact = ExactFact(
                    key=fact.key,
                    content=fact.content,
                    description=fact.description,
                    seq=fact.seq,
                    metadata={**fact.metadata, "previous": previous},
                )
            chosen[fact.key] = fact
    return list(chosen.values())


def _tool_names_by_call(messages: list) -> dict[str, str]:
    names: dict[str, str] = {}
    for message in messages:
        if not isinstance(message, AssistantMessage):
            continue
        for call in message.tool_calls or []:
            call_id = (
                call.get("id") if isinstance(call, dict) else getattr(call, "id", None)
            )
            call_name = (
                call.get("name")
                if isinstance(call, dict)
                else getattr(call, "name", "")
            )
            if call_id:
                names[str(call_id)] = str(call_name or "")
    return names


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return " ".join(part for part in parts if part).strip()
    return str(content or "")


def _walk_dicts(value: Any) -> list[dict]:
    found: list[dict] = []
    if isinstance(value, dict):
        found.append(value)
        for item in value.values():
            found.extend(_walk_dicts(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_dicts(item))
    return found
