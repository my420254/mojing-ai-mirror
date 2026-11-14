"""Snapshot delta and prompt/attention summarization helpers for scenario runner."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from simpleclaw.context import AttentionPacket
from simpleclaw.core.messages import MediaRef
from simpleclaw.runtime.items import (
    RuntimeContentBlock,
    RuntimeFunctionCallItem,
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
)


def _empty_session_snapshot() -> dict[str, Any]:
    return {"message_count": 0, "last_seq": None, "recent_messages": []}


def _doc_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"docs": {}}
    for name, before_doc in before.get("docs", {}).items():
        after_doc = (after.get("docs") or {}).get(name) or {}
        before_content = before_doc.get("content") or ""
        after_content = after_doc.get("content") or ""
        out["docs"][name] = {
            "changed": before_content != after_content,
            "before_chars": len(before_content),
            "after_chars": len(after_content),
        }
    return out


def _snapshot_errors(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for phase, snapshot in (("before", before), ("after", after)):
        for item in snapshot.get("snapshot_errors") or []:
            errors.append({"phase": phase, **item})
    return errors


def _runtime_tasks_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("task_id") for item in before.get("runtime_tasks", [])}
    created = []
    for item in after.get("runtime_tasks", []):
        if item.get("task_id") not in before_ids:
            created.append(item)
    return list(reversed(created))


def _image_jobs_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("job_id") for item in before.get("image_jobs", [])}
    created = []
    for item in after.get("image_jobs", []):
        if item.get("job_id") not in before_ids:
            created.append(item)
    return list(reversed(created))


def _dream_artifacts_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_keys = {item.get("artifact_key") for item in before.get("dream_artifacts", [])}
    return [
        item
        for item in after.get("dream_artifacts", [])
        if item.get("artifact_key") not in before_keys
    ]


def _cron_jobs_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("id") for item in before.get("cron_jobs", [])}
    created = []
    for item in after.get("cron_jobs", []):
        if item.get("id") not in before_ids:
            created.append(item)
    return created


def _skin_diary_results_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("id") for item in before.get("skin_diary_results", [])}
    created = []
    for item in after.get("skin_diary_results", []):
        if item.get("id") not in before_ids:
            created.append(item)
    return list(reversed(created))


def _session_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    before_session = before.get("session") or {}
    after_session = after.get("session") or {}
    before_count = int(before_session.get("message_count") or 0)
    after_count = int(after_session.get("message_count") or 0)
    before_last_seq = before_session.get("last_seq")
    return {
        "message_count_before": before_count,
        "message_count_after": after_count,
        "message_count_delta": after_count - before_count,
        "new_messages": _new_session_messages(after_session, before_last_seq),
    }


def _subagent_session_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    before_sessions = before.get("subagent_sessions") or {}
    after_sessions = after.get("subagent_sessions") or {}
    for name, before_session in before_sessions.items():
        after_session = after_sessions.get(name) or {}
        before_count = int((before_session or {}).get("message_count") or 0)
        after_count = int(after_session.get("message_count") or 0)
        before_last_seq = (before_session or {}).get("last_seq")
        out[name] = {
            "message_count_before": before_count,
            "message_count_after": after_count,
            "message_count_delta": after_count - before_count,
            "new_messages": _new_session_messages(after_session, before_last_seq),
        }
    return out


def _new_session_messages(after_session: dict[str, Any], before_last_seq: Any) -> list[dict[str, Any]]:
    try:
        last_seq = int(before_last_seq) if before_last_seq is not None else -1
    except (TypeError, ValueError):
        last_seq = -1
    out: list[dict[str, Any]] = []
    for item in after_session.get("recent_messages") or []:
        if not isinstance(item, dict):
            continue
        try:
            seq = int(item.get("seq")) if item.get("seq") is not None else -1
        except (TypeError, ValueError):
            seq = -1
        if seq > last_seq:
            out.append(item)
    return out


def _maybe_wrap_prompt_capture(
    loop,
    *,
    enabled: bool,
    captures: list[dict[str, Any]],
    max_chars: int,
):
    if not enabled:
        return lambda: None

    original = loop._get_messages_async

    async def _capturing_get_messages_async():
        messages = await original()
        captures.append(_summarize_prompt_messages(
            messages,
            call_no=len(captures) + 1,
            max_chars=max(200, max_chars),
        ))
        return messages

    loop._get_messages_async = _capturing_get_messages_async

    def restore() -> None:
        loop._get_messages_async = original

    return restore


def _maybe_wrap_attention_capture(
    loop,
    *,
    enabled: bool,
    captures: list[dict[str, Any]],
):
    builder = getattr(loop, "context_builder", None)
    if not enabled or builder is None or not hasattr(builder, "_collect_attention_packets"):
        return lambda: None

    original = builder._collect_attention_packets

    async def _capturing_collect_attention_packets(ctx, *, attention_packets):
        packets = await original(ctx, attention_packets=attention_packets)
        captures.append({
            "call": len(captures) + 1,
            "packets": _summarize_attention_packets(packets),
        })
        return packets

    builder._collect_attention_packets = _capturing_collect_attention_packets

    def restore() -> None:
        builder._collect_attention_packets = original

    return restore


def _summarize_attention_packets(packets: list[AttentionPacket]) -> list[dict[str, Any]]:
    return [_summarize_attention_packet(packet) for packet in packets]


def _summarize_attention_packet(packet: AttentionPacket) -> dict[str, Any]:
    content = packet.content
    return {
        "source": packet.source,
        "placement": packet.placement,
        "lifetime": packet.lifetime,
        "role": packet.role,
        "priority": packet.priority,
        "metadata": packet.metadata,
        "content_kind": _prompt_content_kind(content),
        "content_chars": len(_prompt_content_to_text(content)),
        "content_preview": _truncate_debug_text(_prompt_content_to_text(content), 2000),
    }


def _summarize_prompt_messages(
    messages: list[Any],
    *,
    call_no: int,
    max_chars: int,
) -> dict[str, Any]:
    rendered = [_summarize_prompt_message(idx, msg, max_chars=max_chars) for idx, msg in enumerate(messages)]
    joined = "\n".join(item.get("text_preview") or "" for item in rendered)
    return {
        "call": call_no,
        "message_count": len(messages),
        "attention_detected": {
            "evidence_retrieval_hint": "【需要补充证据】" in joined,
            "topic_reminder": (
                "【当前正在聊】" in joined
                or "【代聊点】" in joined
                or "当前用户状态偏【" in joined
            ),
            "image_upload_state": "【本轮图片状态】" in joined,
            "first_token_opener": (
                "【本轮你已经发送给用户的第一句回复】" in joined
                or "【已发送给用户的接话短句】" in joined
                or "【本轮已经发送给用户的开场白】" in joined
            ),
        },
        "messages": rendered,
    }


def _summarize_prompt_message(idx: int, msg: Any, *, max_chars: int) -> dict[str, Any]:
    if _is_runtime_prompt_item(msg):
        return _summarize_runtime_prompt_item(idx, msg, max_chars=max_chars)

    role = str(msg.get("role") or "")
    content = msg.get("content")
    text = _prompt_content_to_text(content)
    item: dict[str, Any] = {
        "idx": idx,
        "role": role,
        "content_kind": _prompt_content_kind(content),
        "text_chars": len(text),
        "text_preview": _truncate_debug_text(text, max_chars),
        "text_full": text,
    }
    if role == "system":
        stable_prefix = str(msg.get("_cache_stable_prefix") or "")
        dynamic_tail = str(msg.get("_cache_dynamic_tail") or "")
        item["stable_prefix_chars"] = len(stable_prefix)
        item["dynamic_tail_chars"] = len(dynamic_tail)
        item["stable_prefix_preview"] = _truncate_debug_text(
            stable_prefix,
            max_chars,
        )
        item["stable_prefix_full"] = stable_prefix
        item["dynamic_tail_preview"] = _truncate_debug_text(
            dynamic_tail,
            max_chars,
        )
        item["dynamic_tail_full"] = dynamic_tail
    tool_calls = msg.get("tool_calls") or []
    if tool_calls:
        item["tool_calls"] = [
            {
                "id": call.get("id"),
                "name": ((call.get("function") or {}).get("name") or call.get("name")),
                "arguments": ((call.get("function") or {}).get("arguments") or call.get("arguments")),
            }
            for call in tool_calls
        ]
    return item


def _is_runtime_prompt_item(item: Any) -> bool:
    return isinstance(item, (
        RuntimeMessageItem,
        RuntimeFunctionCallItem,
        RuntimeFunctionOutputItem,
    ))


def _summarize_runtime_prompt_item(
    idx: int,
    item: RuntimeInputItem,
    *,
    max_chars: int,
) -> dict[str, Any]:
    if isinstance(item, RuntimeMessageItem):
        text = _runtime_content_to_text(item.content)
        out: dict[str, Any] = {
            "idx": idx,
            "role": item.role,
            "item_type": item.item_type,
            "content_kind": _runtime_content_kind(item.content),
            "text_chars": len(text),
            "text_preview": _truncate_debug_text(text, max_chars),
            "text_full": text,
        }
        if item.role == "system":
            metadata = item.metadata or {}
            stable_prefix = str(metadata.get("cache_stable_prefix") or "")
            dynamic_tail = str(metadata.get("cache_dynamic_tail") or "")
            out["stable_prefix_chars"] = len(stable_prefix)
            out["dynamic_tail_chars"] = len(dynamic_tail)
            out["stable_prefix_preview"] = _truncate_debug_text(stable_prefix, max_chars)
            out["stable_prefix_full"] = stable_prefix
            out["dynamic_tail_preview"] = _truncate_debug_text(dynamic_tail, max_chars)
            out["dynamic_tail_full"] = dynamic_tail
        return out

    if isinstance(item, RuntimeFunctionCallItem):
        return {
            "idx": idx,
            "role": "assistant",
            "item_type": item.item_type,
            "content_kind": "function_call",
            "text_chars": len(item.content or ""),
            "text_preview": _truncate_debug_text(item.content or "", max_chars),
            "text_full": item.content or "",
            "tool_calls": [{
                "id": item.call_id,
                "name": item.name,
                "arguments": json.dumps(item.arguments, ensure_ascii=False, default=str),
            }],
        }

    text = str(item.output or "")
    out = {
        "idx": idx,
        "role": "tool",
        "item_type": item.item_type,
        "tool_call_id": item.call_id,
        "content_kind": "function_call_output",
        "text_chars": len(text),
        "text_preview": _truncate_debug_text(text, max_chars),
        "text_full": text,
    }
    if item.media:
        out["media"] = [_runtime_media_ref(media) for media in item.media]
    return out


def _runtime_content_kind(content: str | list[RuntimeContentBlock]) -> str:
    if isinstance(content, list):
        return "multimodal"
    if isinstance(content, str):
        return "text"
    return type(content).__name__


def _runtime_content_to_text(content: str | list[RuntimeContentBlock]) -> str:
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if block.type == "text":
            parts.append(block.text)
        elif block.type == "image":
            url = block.url or block.data
            parts.append(f"[image] {url}".strip())
        elif block.url:
            parts.append(f"[{block.type}] {block.url}")
        else:
            parts.append(f"[{block.type}] {block.detail}".strip())
    return "\n".join(part for part in parts if part)


def _runtime_media_ref(media: MediaRef) -> dict[str, Any]:
    return {
        "type": media.type,
        "url": media.url,
        "media_id": media.media_id,
        "source": media.source,
        "mime_type": media.mime_type,
        "detail": media.detail,
    }


def _prompt_content_kind(content: Any) -> str:
    if isinstance(content, list):
        return "multimodal"
    if isinstance(content, str):
        return "text"
    return type(content).__name__


def _prompt_content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                parts.append(str(item))
                continue
            item_type = str(item.get("type") or "")
            if item_type in {"text", "input_text"}:
                parts.append(str(item.get("text") or ""))
                continue
            image_url = item.get("image_url")
            if isinstance(image_url, dict):
                parts.append(f"[image_url] {image_url.get('url') or ''}")
            elif image_url:
                parts.append(f"[image_url] {image_url}")
            elif item_type in {"image_url", "input_image"}:
                parts.append("[image_url]")
            else:
                parts.append(json.dumps(item, ensure_ascii=False, default=str))
        return "\n".join(part for part in parts if part)
    return json.dumps(content, ensure_ascii=False, default=str)

