"""ContextBuilder — 为 LLM 组装最终消息列表。

稳定部分 / 动态部分拆分
------------------------
用法
----
    builder = ContextBuilder(
        stable_sections=["# Agent\n...", "# Soul\n..."],
        memory=mysql_memory,
        tenant_key="user_001",
    )
    messages = await builder.build(
        history=loop.messages,
        dynamic_sections=["## User Profile\n..."],
        query="用户当前消息",
    )
"""

from __future__ import annotations

import json
from typing import Any

from simpleclaw.core.messages import AssistantMessage, ToolResultMessage, UserMessage
from simpleclaw.memory.base import Memory

_HISTORICAL_IMAGE_PLACEHOLDER = "[用户已上传图片]"
_FETCHED_IMAGE_ACTION = "image_fetched"


class ContextBuilder:
    """组装消息，并对系统提示词进行稳定/动态部分拆分。"""

    _SEP = "\n\n---\n\n"

    def __init__(
        self,
        stable_sections: list[str],
        *,
        memory: Memory | None = None,
        tenant_key: str = "__default__",
        cache_lane: str = "agent",
        cache_session_key: str = "",
    ) -> None:
        self._stable_sections = stable_sections
        self._memory = memory
        self._tenant_key = tenant_key
        self._cache_lane = cache_lane
        self._cache_session_key = cache_session_key

    async def build(
        self,
        history: list,
        *,
        dynamic_sections: list[str] | None = None,
        reminder: str | None = None,
        append_reminder_at_end: bool = False,
        tail_system_messages: list[str] | None = None,
        query: str = "",
    ) -> list[dict]:
        """构建供 LLMProvider.stream() 使用的最终消息列表。

        Args:
            history:          ReactLoop.messages（内部 Message 对象）
            dynamic_sections: 额外的每租户字符串（USER.md、自拍时距等），注入系统提示
            reminder:         冒泡提示（话题追踪 / 情绪），默认插入到最后一条用户消息前
            append_reminder_at_end: 若为 True，则把 reminder 追加到历史尾部
            tail_system_messages:   本轮临时系统消息，只参与本次推理，不进入历史
            query:            当前用户输入，用作记忆检索查询
        """
        # --- 稳定前缀 ---
        stable_parts = [s for s in self._stable_sections if s and s.strip()]
        stable_prefix = self._SEP.join(stable_parts)

        # --- 动态尾部 ---
        dynamic_parts = list(dynamic_sections or [])

        if self._memory:
            mem_section = await self._memory.as_section(query=query)
            if mem_section:
                dynamic_parts.append(mem_section)

        dynamic_parts = [s for s in dynamic_parts if s and s.strip()]
        dynamic_tail = self._SEP.join(dynamic_parts)

        full_prompt = self._SEP.join(p for p in [stable_prefix, dynamic_tail] if p)

        result: list[dict] = []

        if full_prompt:
            result.append({
                "role": "system",
                "content": full_prompt,
                "_cache_stable_prefix": stable_prefix,
                "_cache_dynamic_tail":  dynamic_tail,
                "_cache_tenant_key":    self._tenant_key,
                "_cache_lane":          self._cache_lane,
                "_cache_session_key":   self._cache_session_key,
            })

        # 找到最后一条用户消息在 history 中的索引，用于插入 reminder。
        last_user_idx: int | None = None
        for i, msg in enumerate(history):
            if isinstance(msg, UserMessage):
                last_user_idx = i

        # --- 对话历史 ---
        fetched_image_contexts: list[dict] = []
        for idx, msg in enumerate(history):
            if isinstance(msg, UserMessage):
                # reminder 冒泡：紧贴生成点，插在最后一条用户消息之前
                if reminder and not append_reminder_at_end and idx == last_user_idx:
                    result.append({"role": "system", "content": reminder})
                content = msg.content
                if idx != last_user_idx:
                    content = _replace_historical_images(content)
                result.append({"role": "user", "content": content})

            elif isinstance(msg, AssistantMessage):
                if msg.tool_calls:
                    result.append({
                        "role": "assistant",
                        "content": msg.content,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": tc.arguments,
                                },
                            }
                            for tc in msg.tool_calls
                        ],
                    })
                else:
                    result.append({"role": "assistant", "content": msg.content})

            elif isinstance(msg, ToolResultMessage):
                result.append({
                    "role": "tool",
                    "tool_call_id": msg.call_id,
                    "content": msg.content,
                })
                if last_user_idx is not None and idx > last_user_idx:
                    image_context = _build_fetched_image_context(msg.content)
                    if image_context:
                        fetched_image_contexts.append(image_context)

        for image_context in fetched_image_contexts:
            result.append(image_context)

        if reminder and (append_reminder_at_end or last_user_idx is None):
            result.append({"role": "system", "content": reminder})

        for content in tail_system_messages or []:
            text = str(content or "").strip()
            if text:
                result.append({"role": "system", "content": text})

        return result


def _replace_historical_images(content):
    """Replace historical image inputs with a text marker.

    Only the current user turn should send real image_url parts to the LLM.
    Older images remain available through image analysis tables and USER.md,
    but should not be re-sent as multimodal input on every later turn.
    """
    if not isinstance(content, list):
        return content

    text_parts: list[str] = []
    image_count = 0

    for item in content:
        if not isinstance(item, dict):
            text = str(item).strip()
            if text:
                text_parts.append(text)
            continue

        item_type = item.get("type")
        if item_type in {"image_url", "input_image"} or "image_url" in item:
            image_count += 1
            continue

        if item_type in {"text", "input_text"}:
            text = str(item.get("text") or "").strip()
            if text:
                text_parts.append(text)
            continue

        text = str(item.get("text") or "").strip()
        if text:
            text_parts.append(text)

    if image_count:
        text_parts.append(
            _HISTORICAL_IMAGE_PLACEHOLDER
            if image_count == 1
            else f"{_HISTORICAL_IMAGE_PLACEHOLDER} x{image_count}"
        )

    return "\n".join(text_parts).strip() or _HISTORICAL_IMAGE_PLACEHOLDER


def _build_fetched_image_context(tool_content: str) -> dict | None:
    payload = _parse_json_object(tool_content)
    if not payload:
        return None
    if str(payload.get("action") or "").strip() != _FETCHED_IMAGE_ACTION:
        return None

    image_url = str(payload.get("image_url") or "").strip()
    if not image_url:
        return None

    focus = str(payload.get("message_focus") or "").strip()
    uploaded_at = str(payload.get("uploaded_at") or "").strip()
    source = str(payload.get("source") or "").strip()
    details = []
    if uploaded_at:
        details.append(f"上传时间：{uploaded_at}")
    if source:
        details.append(f"来源：{source}")
    detail_text = "\n".join(details)
    text = (
        "【系统补充的历史图片】\n"
        f"{focus or '这是一张用户之前上传的历史皮肤照，请结合当前问题看图回答。'}"
    )
    if detail_text:
        text += "\n" + detail_text

    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": image_url}},
        ],
    }


def _parse_json_object(content: str) -> dict[str, Any] | None:
    try:
        value = json.loads(content)
    except Exception:
        return None
    return value if isinstance(value, dict) else None
