"""纯 LangChain 消息模型的上下文装配器（``ContextAssembler``）。

替代旧版 `simpleclaw.context.builder` 与 `RuntimeInputItem` 中间抽象，直接装配标准消息列表：
  - 严格保持不可变的 ``stable_prefix`` 系统消息，使火山引擎 ``previous_response_id``
    前缀缓存（Prefix Caching）命中率稳定维持在 95% 以上；
  - 将动态变化的 ``dynamic_tail`` 系统消息紧随稳定前缀之后追加，实现动静分离；
  - 仅在发往模型的临时提示列表最后一个 ``UserMessage`` 之前（或末尾）注入 ``one_turn``
    瞬态注意力提示，绝不污染持久化的 ``State["messages"]`` 对话历史；
  - 提供按 Token 预算裁剪历史的能力，并保证助手工具调用与工具结果消息始终成对保留。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from Mojing.llm.messages import (
    AssistantMessage,
    Message,
    UserMessage,
    SystemMessage,
    ToolResultMessage,
)


@dataclass(slots=True)
class AttentionHint:
    """单次模型调用前临时注入的瞬态注意力引导片段。"""

    content: str
    source: str
    placement: Literal["before_last_user", "tail"] = "before_last_user"
    priority: int = 50
    lifetime: Literal["one_turn", "until_changed"] = "one_turn"
    metadata: dict[str, Any] = field(default_factory=dict)


def estimate_message_tokens(message: Message) -> int:
    """兼容中英混排与 JSON 工具载荷的快速启发式 Token 估算器。"""
    raw = message.content
    if isinstance(raw, list):
        text_len = sum(len(json.dumps(item, ensure_ascii=False)) for item in raw)
    else:
        text_len = len(str(raw or ""))
    if isinstance(message, AssistantMessage) and message.tool_calls:
        text_len += len(json.dumps(message.tool_calls, ensure_ascii=False))
    # 按中英混排与 JSON 结构化字段的经验系数（约 1.6 个字符 / Token）估算开销
    return max(4, int(text_len / 1.6) + 4)


def trim_messages_to_budget(
    messages: Sequence[Message],
    *,
    max_tokens: int,
) -> list[Message]:
    """在 ``max_tokens`` 预算内保留最新历史消息，且绝不拆散成对的 tool_calls 与工具返回消息。"""
    if max_tokens <= 0 or not messages:
        return list(messages)

    # 将携带 tool_calls 的 AssistantMessage 与紧随其后的对应 ToolMessage 绑定为不可分割的原子组。
    groups: list[list[Message]] = []
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        if isinstance(msg, AssistantMessage) and msg.tool_calls:
            grp = [msg]
            i += 1
            while i < n and isinstance(messages[i], ToolResultMessage):
                grp.append(messages[i])
                i += 1
            groups.append(grp)
        else:
            groups.append([msg])
            i += 1

    kept_reversed: list[list[Message]] = []
    used = 0
    for grp in reversed(groups):
        grp_tokens = sum(estimate_message_tokens(m) for m in grp)
        if kept_reversed and used + grp_tokens > max_tokens:
            break
        kept_reversed.append(grp)
        used += grp_tokens

    kept: list[Message] = []
    for grp in reversed(kept_reversed):
        kept.extend(grp)
    return kept


class ContextAssembler:
    """为 ``VolcengineChatModel`` 构建单次调用专用的临时 LangChain 消息列表。"""

    def __init__(
        self,
        *,
        max_history_tokens: int = 24000,
    ) -> None:
        self.max_history_tokens = max_history_tokens

    def assemble(
        self,
        history: Sequence[Message] = (),
        *,
        stable_prefix: str = "",
        system_prompt: str = "",
        dynamic_sections: Sequence[str] = (),
        attention_hints: Sequence[AttentionHint] = (),
        lane: str = "hard",
        tenant_key: str = "",
        session_key: str = "",
    ) -> list[Message]:
        """返回全新装配的 ``list[Message]`` 临时副本，不修改原始 ``history``。"""
        out: list[Message] = []
        prefix = stable_prefix or system_prompt

        if prefix.strip():
            out.append(
                SystemMessage(
                    content=prefix,
                    additional_kwargs={
                        "cache_scope": "stable_prefix",
                        "lane": lane,
                        "tenant_key": tenant_key,
                        "session_key": session_key,
                        "cache_lane": lane,
                        "cache_tenant_key": tenant_key,
                        "cache_session_key": session_key,
                        "cache_stable_prefix": prefix,
                    },
                )
            )

        dynamic_text = "\n\n".join(
            s.strip() for s in dynamic_sections if s and s.strip()
        )
        if dynamic_text:
            out.append(
                SystemMessage(
                    content=dynamic_text,
                    additional_kwargs={"cache_scope": "dynamic_tail"},
                )
            )

        from Mojing.llm.messages import ToolResultMessage
        from Mojing.safety.untrusted import fence_untrusted

        trimmed = trim_messages_to_budget(history, max_tokens=self.max_history_tokens)
        for m in trimmed:
            if (
                isinstance(m, ToolResultMessage)
                and isinstance(m.content, str)
                and not m.content.startswith("<<<UNTRUSTED")
            ):
                out.append(
                    ToolResultMessage(
                        content=fence_untrusted("tool_result", m.content),
                        tool_call_id=m.tool_call_id,
                        name=m.name,
                        id=m.id,
                        additional_kwargs=dict(m.additional_kwargs),
                    )
                )
            else:
                out.append(m)

        if not attention_hints:
            return out

        ordered = sorted(attention_hints, key=lambda h: h.priority)
        before_user = [
            SystemMessage(
                content=h.content,
                additional_kwargs={
                    "ephemeral_source": h.source,
                    "lifetime": h.lifetime,
                },
            )
            for h in ordered
            if h.placement == "before_last_user" and h.content.strip()
        ]
        tail_hints = [
            SystemMessage(
                content=h.content,
                additional_kwargs={
                    "ephemeral_source": h.source,
                    "lifetime": h.lifetime,
                },
            )
            for h in ordered
            if h.placement in ("tail", "after_history") and h.content.strip()
        ]

        if before_user:
            last_human_idx = -1
            for idx in range(len(out) - 1, -1, -1):
                if isinstance(out[idx], UserMessage):
                    last_human_idx = idx
                    break
            if last_human_idx >= 0:
                out = out[:last_human_idx] + before_user + out[last_human_idx:]
            else:
                out.extend(before_user)

        out.extend(tail_hints)
        return out


class ContextBuilder:
    """将稳定系统提示区、动态提供者、按需技能目录及单轮注意力提示统一装配为 LangChain BaseMessage 列表。"""

    def __init__(
        self,
        stable_sections: Sequence[str] = (),
        *,
        stable_prompt_providers: Sequence[Any] = (),
        dynamic_context_providers: Sequence[Any] = (),
        attention_providers: Sequence[Any] = (),
        providers: Sequence[Any] = (),
        skill_registry: Any | None = None,
        include_skill_index: bool = True,
        attention_emission_store: Any | None = None,
        tenant_key: str = "__default__",
        cache_lane: str = "agent",
        cache_session_key: str = "",
        prefix_cache_tenant_key: str | None = None,
        prefix_cache_session_key: str | None = None,
        max_history_tokens: int = 24000,
        **_: Any,
    ) -> None:
        self._stable_sections = [s for s in stable_sections if s and str(s).strip()]
        self.stable_sections = self._stable_sections
        self._stable_prompt_providers = list(stable_prompt_providers or [])
        self._dynamic_context_providers = list(dynamic_context_providers or [])
        self._attention_providers = list(attention_providers or [])
        self.providers = list(providers or [])
        self._skill_registry = skill_registry
        self._include_skill_index = include_skill_index
        self._attention_emission_store = attention_emission_store
        self._tenant_key = tenant_key
        self.tenant_key = tenant_key
        self._cache_lane = cache_lane
        self.cache_lane = cache_lane
        self._cache_session_key = cache_session_key
        self.cache_session_key = cache_session_key
        self._prefix_cache_tenant_key = (
            prefix_cache_tenant_key
            if prefix_cache_tenant_key is not None
            else tenant_key
        )
        self.prefix_cache_tenant_key = self._prefix_cache_tenant_key
        self._prefix_cache_session_key = (
            prefix_cache_session_key
            if prefix_cache_session_key is not None
            else cache_session_key
        )
        self.prefix_cache_session_key = self._prefix_cache_session_key
        self._attention_signatures: dict[str, str] = {}
        self._attention_counts: dict[str, int] = {}
        self._active_scene_skills: dict[str, str] = {}
        self._assembler = ContextAssembler(max_history_tokens=max_history_tokens)

    @property
    def skill_registry(self) -> Any | None:
        return self._skill_registry

    @property
    def active_skill_names(self) -> list[str]:
        return list(self._active_scene_skills.keys())

    def activate_skill(self, name: str) -> str:
        if self._skill_registry is None:
            raise KeyError(name)
        doc = (
            self._skill_registry.load(name)
            if hasattr(self._skill_registry, "load")
            else self._skill_registry.get(name)
        )
        body = (
            self._skill_registry.render_skill_body(name)
            if hasattr(self._skill_registry, "render_skill_body")
            else getattr(doc, "body", "")
        )
        desc_name = getattr(getattr(doc, "descriptor", None), "name", None) or name
        self._active_scene_skills[desc_name] = body
        return body

    def deactivate_skill(self, name: str) -> None:
        self._active_scene_skills.pop(str(name or "").strip(), None)

    def clear_active_skills(self) -> None:
        self._active_scene_skills.clear()

    def render_skill_body(self, name: str) -> str:
        if self._skill_registry is None:
            return ""
        if hasattr(self._skill_registry, "render_skill_body"):
            return self._skill_registry.render_skill_body(name)
        return ""

    def set_attention_emission_store(self, store: Any | None) -> None:
        self._attention_emission_store = store

    def _infer_query(self, history: Sequence[Message], query: str | None) -> str:
        if query is not None:
            return query
        for msg in reversed(history):
            if isinstance(msg, UserMessage):
                c = msg.content
                if isinstance(c, str):
                    return c
                if isinstance(c, list):
                    return " ".join(
                        str(p.get("text", ""))
                        for p in c
                        if isinstance(p, dict) and p.get("type") == "text"
                    )
        return ""

    async def _should_emit_packet(self, ctx: Any, packet: Any) -> bool:
        import hashlib

        lifetime = getattr(packet, "lifetime", "one_turn")
        if lifetime in ("one_turn", "always"):
            return True
        meta = getattr(packet, "metadata", None) or {}
        subject_key = str(
            meta.get("emission_key")
            or meta.get("subject_key")
            or getattr(packet, "key", None)
            or getattr(packet, "source", "attention")
        )
        key = f"{self._tenant_key}:{self._cache_session_key}:{subject_key}"
        content_str = str(getattr(packet, "content", ""))
        sig = hashlib.sha256(content_str.encode("utf-8")).hexdigest()[:16]

        if self._attention_emission_store is not None:
            from Mojing.context.types import AttentionEmissionRecord

            rec = await self._attention_emission_store.get(key)
            if rec is None:
                rec = AttentionEmissionRecord(key=key)
            rec.seen_count += 1
            if lifetime == "until_changed":
                emit = rec.signature != sig
                if emit:
                    rec.signature = sig
                    rec.emitted_count += 1
                await self._attention_emission_store.put(rec)
                return emit
            if lifetime == "periodic":
                interval = max(
                    1,
                    int(
                        meta.get("interval")
                        or meta.get("every_n_turns")
                        or getattr(packet, "every_n_turns", 2)
                        or 2
                    ),
                )
                emit = (rec.seen_count == 1) or (rec.seen_count % interval == 0)
                if emit:
                    rec.emitted_count += 1
                await self._attention_emission_store.put(rec)
                return emit
            return True

        count = self._attention_counts.get(key, 0) + 1
        self._attention_counts[key] = count
        if lifetime == "until_changed":
            if self._attention_signatures.get(key) == sig:
                return False
            self._attention_signatures[key] = sig
            return True
        if lifetime == "periodic":
            interval = max(
                1,
                int(
                    meta.get("interval")
                    or meta.get("every_n_turns")
                    or getattr(packet, "every_n_turns", 2)
                    or 2
                ),
            )
            return (count == 1) or (count % interval == 0)
        return True

    def build_system_prompt(
        self,
        *,
        dynamic_sections: Sequence[Any] | None = None,
        context_metadata: dict[str, Any] | None = None,
    ) -> str:
        parts = list(self._stable_sections)
        for sec in dynamic_sections or []:
            content = getattr(sec, "content", sec)
            if content and str(content).strip():
                parts.append(str(content).strip())
        return "\n\n".join(parts)

    async def build_runtime_items(
        self,
        history: Sequence[Message],
        *,
        query: str | None = None,
        active_skills: Sequence[str] | None = None,
        attention_packets: Sequence[Any] = (),
        context_metadata: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        dynamic_sections: Sequence[Any] = (),
        dynamic_context_sections: Sequence[Any] = (),
        **_: Any,
    ) -> list[Message]:
        from Mojing.context.types import ContextBuildContext

        q = self._infer_query(history, query)
        skills = (
            list(active_skills)
            if active_skills is not None
            else self.active_skill_names
        )
        merged_meta = dict(context_metadata or metadata or {})
        ctx = ContextBuildContext(
            history=list(history),
            query=q,
            tenant_key=self._tenant_key,
            cache_lane=self._cache_lane,
            cache_session_key=self._cache_session_key,
            active_skills=skills,
            metadata=merged_meta,
        )
        stable_parts = list(self._stable_sections)
        for prov in self._stable_prompt_providers:
            for sec in await prov.collect_stable_prompt(ctx):
                c = getattr(sec, "content", sec)
                if c and str(c).strip():
                    stable_parts.append(str(c).strip())
        if self._skill_registry is not None and self._include_skill_index:
            idx = (
                self._skill_registry.render_index()
                if hasattr(self._skill_registry, "render_index")
                else ""
            )
            if idx and idx.strip():
                stable_parts.append(idx.strip())

        dyn_input = list(dynamic_sections or ()) + list(dynamic_context_sections or ())
        dyn_strs = [
            str(getattr(s, "content", s)) for s in dyn_input if getattr(s, "content", s)
        ]
        for prov in self._dynamic_context_providers:
            for sec in await prov.collect_dynamic_context(ctx):
                c = getattr(sec, "content", sec)
                if c and str(c).strip():
                    dyn_strs.append(str(c).strip())
        for skill_name, body in self._active_scene_skills.items():
            if body and body.strip():
                dyn_strs.append(body.strip())

        collected_packets = list(attention_packets or [])
        for prov in self._attention_providers:
            collected_packets.extend(await prov.collect_attention(ctx))
        filtered_packets = []
        for p in collected_packets:
            if getattr(p, "content", "") and await self._should_emit_packet(ctx, p):
                filtered_packets.append(p)

        hints = [
            AttentionHint(
                content=str(getattr(p, "content", "")),
                placement=str(getattr(p, "placement", "before_last_user")),
                lifetime=str(getattr(p, "lifetime", "one_turn")),
                priority=int(getattr(p, "priority", 100)),
                source=str(getattr(p, "source", "attention")),
            )
            for p in filtered_packets
        ]
        return self._assembler.assemble(
            history,
            stable_prefix="\n\n".join(stable_parts),
            dynamic_sections=dyn_strs,
            attention_hints=hints,
            lane=self._cache_lane,
            tenant_key=self._prefix_cache_tenant_key,
            session_key=self._prefix_cache_session_key,
        )

    async def build_messages(
        self,
        history: Sequence[Message],
        *,
        query: str = "",
        dynamic_sections: Sequence[Any] = (),
        attention_packets: Sequence[Any] = (),
    ) -> list[Message]:
        return await self.build_runtime_items(
            history,
            query=query,
            dynamic_sections=dynamic_sections,
            attention_packets=attention_packets,
        )

    async def build_chat_projection(
        self,
        history: Sequence[Message],
        *,
        query: str | None = None,
        active_skills: Sequence[str] | None = None,
        attention_packets: Sequence[Any] = (),
        context_metadata: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        dynamic_context_sections: Sequence[Any] = (),
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        msgs = await self.build_runtime_items(
            history,
            query=query,
            active_skills=active_skills,
            attention_packets=attention_packets,
            context_metadata=context_metadata,
            metadata=metadata,
            dynamic_context_sections=dynamic_context_sections,
            **kwargs,
        )
        out: list[dict[str, Any]] = []
        for m in msgs:
            role = getattr(m, "type", "user")
            if role == "human":
                role = "user"
            elif role == "ai":
                role = "assistant"
            kw = getattr(m, "additional_kwargs", {}) or {}
            if (
                role == "system"
                and kw.get("cache_scope") == "dynamic_tail"
                and out
                and out[0]["role"] == "system"
            ):
                dyn_c = getattr(m, "content", "")
                out[0]["_cache_dynamic_tail"] = dyn_c
                out[0]["content"] = f"{out[0]['content']}\n\n{dyn_c}".strip()
                continue
            item: dict[str, Any] = {"role": role, "content": getattr(m, "content", "")}
            if role == "system" and not out:
                item["_cache_tenant_key"] = kw.get(
                    "cache_tenant_key", self._prefix_cache_tenant_key
                )
                item["_cache_session_key"] = kw.get(
                    "cache_session_key", self._prefix_cache_session_key
                )
                item["_cache_lane"] = kw.get("cache_lane", self._cache_lane)
                item["_cache_stable_prefix"] = getattr(m, "content", "")
                item["_cache_dynamic_tail"] = ""
            out.append(item)
        return out
