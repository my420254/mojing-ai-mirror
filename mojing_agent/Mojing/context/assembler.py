from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from loguru import logger

from Mojing.llm.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)


@dataclass(slots=True)
class AttentionHint:

    content: str
    source: str
    placement: Literal["before_last_user", "tail"] = "before_last_user"
    priority: int = 50
    lifetime: Literal["one_turn", "until_changed"] = "one_turn"
    metadata: dict[str, Any] = field(default_factory=dict)


def estimate_text_tokens(text: Any) -> int:
    s = str(text or "")
    if not s:
        return 0
    return max(1, int(len(s) / 1.6) + 2)


_IMAGE_PART_EQUIV_CHARS = 410


def estimate_message_tokens(message: Message) -> int:
    raw = message.content
    if isinstance(raw, list):
        text_len = 0
        for item in raw:
            if isinstance(item, dict) and str(item.get("type") or "") in {
                "image_url",
                "input_image",
            }:
                text_len += _IMAGE_PART_EQUIV_CHARS
            elif isinstance(item, dict) and str(item.get("type") or "") in {
                "text",
                "input_text",
            }:
                text_len += len(str(item.get("text") or ""))
            else:
                text_len += len(json.dumps(item, ensure_ascii=False))
    else:
        text_len = len(str(raw or ""))
    if isinstance(message, AssistantMessage) and message.tool_calls:
        text_len += len(json.dumps(message.tool_calls, ensure_ascii=False))
    return max(4, int(text_len / 1.6) + 4)


def trim_messages_to_budget(
    messages: Sequence[Message],
    *,
    max_tokens: int,
) -> list[Message]:
    if max_tokens <= 0 or not messages:
        return list(messages)

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, trim_messages

    lc_pairs: list[tuple[Any, Message]] = []
    for idx, msg in enumerate(messages):
        if isinstance(msg, UserMessage):
            lc_msg: Any = HumanMessage(content="u", id=str(idx))
        elif isinstance(msg, AssistantMessage):
            tcs = []
            for tc in msg.tool_calls or []:
                tcs.append(
                    {
                        "id": str(tc.get("id") or f"call_{idx}"),
                        "name": str(tc.get("name") or "tool"),
                        "args": dict(tc.get("args") or {}),
                    }
                )
            lc_msg = AIMessage(content="a", tool_calls=tcs, id=str(idx))
        elif isinstance(msg, ToolResultMessage):
            lc_msg = ToolMessage(
                content="t",
                tool_call_id=str(msg.tool_call_id or "call"),
                name=str(msg.name or "tool"),
                id=str(idx),
            )
        else:
            lc_msg = HumanMessage(content="x", id=str(idx))
        lc_pairs.append((lc_msg, msg))

    idx_to_msg = {str(idx): orig for idx, (_, orig) in enumerate(lc_pairs)}

    def _count_lc(lc_seq: Sequence[Any]) -> int:
        return sum(estimate_message_tokens(idx_to_msg[str(m.id)]) for m in lc_seq)

    trimmed_lc = trim_messages(
        [lc for lc, _ in lc_pairs],
        max_tokens=max_tokens,
        strategy="last",
        token_counter=_count_lc,
        include_system=True,
        allow_partial=False,
        start_on="human",
    )
    if not trimmed_lc:
        last_user = 0
        for i in range(len(messages) - 1, -1, -1):
            if isinstance(messages[i], UserMessage):
                last_user = i
                break
        return list(messages[last_user:])
    return [idx_to_msg[str(m.id)] for m in trimmed_lc]


@dataclass(frozen=True, slots=True)
class ContextBudgetPolicy:

    max_total_tokens: int = 12000
    max_warm_total_tokens: int = 2400
    max_warm_sub_bucket_tokens: int = 1300
    warm_sub_bucket_caps: dict[str, int] = field(
        default_factory=lambda: {
            "current_time": 120,
            "authorized_user_location": 240,
            "skincare_cabinet_warm": 500,
            "anchored_compression": 700,
            "main_agent": 400,
            "personal_memory": 600,
            "leak_canary": 160,
        }
    )
    warm_priority_order: tuple[str, ...] = (
        "leak_canary",
        "current_time",
        "authorized_user_location",
        "skincare_cabinet_warm",
        "anchored_compression",
        "main_agent",
        "personal_memory",
    )
    warm_render_order: tuple[str, ...] = (
        "main_agent",
        "skincare_cabinet_warm",
        "anchored_compression",
        "personal_memory",
        "authorized_user_location",
        "current_time",
        "leak_canary",
    )
    max_attention_tokens: int = 900
    max_history_tokens: int = 2200


@dataclass(slots=True)
class ContextBucketStats:

    stable_tokens: int = 0
    stable_chars: int = 0
    warm_tokens: int = 0
    warm_chars: int = 0
    warm_sub_buckets: dict[str, dict[str, int]] = field(default_factory=dict)
    warm_trimmed_count: int = 0
    attention_tokens: int = 0
    attention_chars: int = 0
    attention_dropped_count: int = 0
    history_tokens: int = 0
    history_chars: int = 0
    history_budget_tokens: int = 0
    history_dropped_messages: int = 0
    total_tokens: int = 0

    def as_metadata(self) -> dict[str, Any]:
        return {
            "stable_tokens": self.stable_tokens,
            "stable_chars": self.stable_chars,
            "warm_tokens": self.warm_tokens,
            "warm_chars": self.warm_chars,
            "warm_sub_buckets": dict(self.warm_sub_buckets),
            "warm_trimmed_count": self.warm_trimmed_count,
            "attention_tokens": self.attention_tokens,
            "attention_chars": self.attention_chars,
            "attention_dropped_count": self.attention_dropped_count,
            "history_tokens": self.history_tokens,
            "history_chars": self.history_chars,
            "history_budget_tokens": self.history_budget_tokens,
            "history_dropped_messages": self.history_dropped_messages,
            "total_tokens": self.total_tokens,
        }


def _truncate_text_to_tokens(text: str, max_tokens: int) -> tuple[str, bool]:
    clean = text.strip()
    if max_tokens <= 0 or not clean:
        return "", bool(clean)
    if estimate_text_tokens(clean) <= max_tokens:
        return clean, False
    suffix = "\n...[已按配额截断]"
    suffix_tokens = estimate_text_tokens(suffix)
    budget = max(1, max_tokens - suffix_tokens)
    kept_lines: list[str] = []
    used = 0
    for line in clean.splitlines():
        lt = estimate_text_tokens(line)
        if kept_lines and used + lt > budget:
            break
        if not kept_lines and lt > budget:
            char_cap = max(8, int((budget - 2) * 1.6))
            return clean[:char_cap].rstrip() + suffix, True
        kept_lines.append(line)
        used += lt
    if not kept_lines:
        char_cap = max(8, int((budget - 2) * 1.6))
        return clean[:char_cap].rstrip() + suffix, True
    return "\n".join(kept_lines) + suffix, True


class ContextAssembler:

    def __init__(
        self,
        *,
        max_history_tokens: int | None = None,
        budget_policy: ContextBudgetPolicy | None = None,
    ) -> None:
        if budget_policy is not None:
            self.budget_policy = budget_policy
            self.max_history_tokens = (
                max_history_tokens
                if max_history_tokens is not None
                else budget_policy.max_history_tokens
            )
        elif max_history_tokens is not None:
            self.budget_policy = ContextBudgetPolicy(max_history_tokens=max_history_tokens)
            self.max_history_tokens = max_history_tokens
        else:
            self.budget_policy = ContextBudgetPolicy()
            self.max_history_tokens = self.budget_policy.max_history_tokens
        self.last_stats: ContextBucketStats | None = None

    def _apply_warm_budget(
        self,
        dynamic_sections: Sequence[Any],
    ) -> tuple[list[str], dict[str, dict[str, int]], int]:
        policy = self.budget_policy
        normalized: list[tuple[int, str, str]] = []
        for idx, item in enumerate(dynamic_sections):
            raw_content = getattr(item, "content", item)
            txt = str(raw_content or "").strip()
            if not txt:
                continue
            src = str(getattr(item, "source", "") or "dynamic").strip() or "dynamic"
            normalized.append((idx, src, txt))

        if not normalized:
            return [], {}, 0

        prio_map = {name: i for i, name in enumerate(policy.warm_priority_order)}
        ordered = sorted(
            normalized,
            key=lambda row: (prio_map.get(row[1], len(prio_map)), row[0]),
        )

        sub_stats: dict[str, dict[str, int]] = {}
        sub_used: dict[str, int] = {}
        kept_entries: list[tuple[int, str, str]] = []
        total_warm_used = 0
        trimmed_count = 0

        for orig_idx, src, txt in ordered:
            sub_cap = policy.warm_sub_bucket_caps.get(
                src, policy.max_warm_sub_bucket_tokens
            )
            already_sub = sub_used.get(src, 0)
            rem_sub = max(0, sub_cap - already_sub)
            rem_total = max(0, policy.max_warm_total_tokens - total_warm_used)
            allowed = min(rem_sub, rem_total)
            if allowed <= 0:
                trimmed_count += 1
                continue
            bounded_txt, was_trimmed = _truncate_text_to_tokens(txt, allowed)
            if not bounded_txt:
                trimmed_count += 1
                continue
            if was_trimmed:
                trimmed_count += 1
            toks = estimate_text_tokens(bounded_txt)
            sub_used[src] = already_sub + toks
            total_warm_used += toks
            st_entry = sub_stats.setdefault(src, {"tokens": 0, "chars": 0, "sections": 0})
            st_entry["tokens"] += toks
            st_entry["chars"] += len(bounded_txt)
            st_entry["sections"] += 1
            kept_entries.append((orig_idx, src, bounded_txt))

        render_map = {name: i for i, name in enumerate(policy.warm_render_order)}
        kept_entries.sort(
            key=lambda row: (render_map.get(row[1], len(render_map)), row[0])
        )
        return [txt for _, _, txt in kept_entries], sub_stats, trimmed_count

    def assemble(
        self,
        history: Sequence[Message] = (),
        *,
        stable_prefix: str = "",
        system_prompt: str = "",
        dynamic_sections: Sequence[Any] = (),
        attention_hints: Sequence[AttentionHint] = (),
        lane: str = "hard",
        tenant_key: str = "",
        session_key: str = "",
    ) -> list[Message]:
        out: list[Message] = []
        prefix = stable_prefix or system_prompt
        stats = ContextBucketStats()

        if prefix.strip():
            stats.stable_tokens = estimate_text_tokens(prefix)
            stats.stable_chars = len(prefix)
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

        bounded_warm, warm_sub_stats, warm_trimmed = self._apply_warm_budget(
            dynamic_sections
        )
        stats.warm_sub_buckets = warm_sub_stats
        stats.warm_trimmed_count = warm_trimmed
        dynamic_text = "\n\n".join(bounded_warm)
        if dynamic_text:
            stats.warm_tokens = estimate_text_tokens(dynamic_text)
            stats.warm_chars = len(dynamic_text)
            out.append(
                SystemMessage(
                    content=dynamic_text,
                    additional_kwargs={"cache_scope": "dynamic_tail"},
                )
            )

        ordered_hints = sorted(attention_hints, key=lambda h: h.priority)
        kept_hints: list[AttentionHint] = []
        att_used = 0
        att_dropped = 0
        for h in ordered_hints:
            hc = str(h.content or "").strip()
            if not hc:
                continue
            rem_att = self.budget_policy.max_attention_tokens - att_used
            if rem_att <= 0:
                att_dropped += 1
                continue
            htok = estimate_text_tokens(hc)
            if htok > rem_att:
                if not kept_hints:
                    clipped, _ = _truncate_text_to_tokens(hc, rem_att)
                    if clipped:
                        kept_hints.append(
                            AttentionHint(
                                content=clipped,
                                source=h.source,
                                placement=h.placement,
                                priority=h.priority,
                                lifetime=h.lifetime,
                                metadata=h.metadata,
                            )
                        )
                        att_used += estimate_text_tokens(clipped)
                    else:
                        att_dropped += 1
                else:
                    att_dropped += 1
                continue
            kept_hints.append(h)
            att_used += htok

        stats.attention_tokens = att_used
        stats.attention_chars = sum(len(h.content) for h in kept_hints)
        stats.attention_dropped_count = att_dropped

        from Mojing.llm.messages import ToolResultMessage
        from Mojing.safety.untrusted import fence_untrusted

        remaining_total = max(
            0,
            self.budget_policy.max_total_tokens
            - stats.stable_tokens
            - stats.warm_tokens
            - stats.attention_tokens,
        )
        history_budget = min(
            self.budget_policy.max_history_tokens, remaining_total
        )
        stats.history_budget_tokens = history_budget
        fenced_history: list[Message] = []
        for m in history:
            if (
                isinstance(m, ToolResultMessage)
                and isinstance(m.content, str)
                and not m.content.startswith("<<<UNTRUSTED")
            ):
                fenced_history.append(
                    ToolResultMessage(
                        content=fence_untrusted("tool_result", m.content),
                        tool_call_id=m.tool_call_id,
                        name=m.name,
                        id=m.id,
                        additional_kwargs=dict(m.additional_kwargs),
                    )
                )
            else:
                fenced_history.append(m)
        trimmed = trim_messages_to_budget(fenced_history, max_tokens=history_budget)
        stats.history_dropped_messages = max(0, len(fenced_history) - len(trimmed))
        for m in trimmed:
            stats.history_tokens += estimate_message_tokens(m)
            raw_c = m.content
            stats.history_chars += (
                len(raw_c) if isinstance(raw_c, str) else len(str(raw_c or ""))
            )
            out.append(m)

        stats.total_tokens = (
            stats.stable_tokens
            + stats.warm_tokens
            + stats.attention_tokens
            + stats.history_tokens
        )
        self.last_stats = stats

        if not kept_hints:
            return out

        before_user = [
            SystemMessage(
                content=h.content,
                additional_kwargs={
                    "ephemeral_source": h.source,
                    "lifetime": h.lifetime,
                },
            )
            for h in kept_hints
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
            for h in kept_hints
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
        max_history_tokens: int | None = None,
        budget_policy: ContextBudgetPolicy | None = None,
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
        self._assembler = ContextAssembler(
            max_history_tokens=max_history_tokens,
            budget_policy=budget_policy,
        )

    @property
    def last_stats(self) -> ContextBucketStats | None:
        return self._assembler.last_stats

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
        desc = getattr(doc, "descriptor", None)
        desc_name = getattr(desc, "name", None) or name
        materialization = (
            str(getattr(desc, "materialization", None) or "scene").strip().lower()
        )
        if materialization == "scene":
            body = (
                self._skill_registry.render_skill_body(name)
                if hasattr(self._skill_registry, "render_skill_body")
                else getattr(doc, "body", "")
            )
            self._active_scene_skills[desc_name] = body
            return "scene"
        return materialization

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

    def _resolve_snapshot_db(self) -> Any | None:
        for prov in (*self._attention_providers, *self._dynamic_context_providers):
            for attr in ("runtime_task_repo", "image_repo", "document_repo"):
                repo = getattr(prov, attr, None)
                db = getattr(repo, "_db", None)
                if db is not None and hasattr(db, "acquire"):
                    return db
        return None

    async def _collect_attention_packets(
        self,
        ctx: ContextBuildContext,
        *,
        attention_packets: list[AttentionPacket] | None = None,
    ) -> list[AttentionPacket]:
        attention_batches: list[Any] = []
        if self._attention_providers:
            attention_batches = list(
                await asyncio.gather(
                    *(prov.collect_attention(ctx) for prov in self._attention_providers)
                )
            )
        collected_packets = list(attention_packets or [])
        for batch in attention_batches:
            collected_packets.extend(batch)
        filtered_packets: list[AttentionPacket] = []
        for p in collected_packets:
            if getattr(p, "content", "") and await self._should_emit_packet(ctx, p):
                filtered_packets.append(p)
        return filtered_packets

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
        from Mojing.context.types import ContextBuildContext, ContextSection

        t_build_start = time.perf_counter()
        t_build_start_ns = time.time_ns()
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

        provider_snapshot = merged_meta.get("_turn_provider_snapshot")
        stable_batches: list[Any] = []
        dynamic_batches: list[Any] = []
        hints: list[AttentionHint] | None = None
        if isinstance(provider_snapshot, dict) and provider_snapshot.get("populated"):
            stable_batches = list(provider_snapshot.get("stable_batches") or [])
            dynamic_batches = list(provider_snapshot.get("dynamic_batches") or [])
            hints = list(provider_snapshot.get("hints") or [])
        else:
            from Mojing.runtime.task_snapshot import (
                TurnTaskSnapshot,
                current_turn_task_snapshot,
                reset_turn_task_snapshot,
                set_turn_task_snapshot,
            )

            snap_token = None
            if (
                self._tenant_key
                and self._tenant_key != "__default__"
                and current_turn_task_snapshot(self._tenant_key) is None
            ):
                snap_db = self._resolve_snapshot_db()
                if snap_db is not None:
                    snap = await TurnTaskSnapshot.fetch(
                        snap_db,
                        tenant_key=self._tenant_key,
                        session_key=str(merged_meta.get("session_key") or ""),
                    )
                    snap_token = set_turn_task_snapshot(snap)
            try:
                stable_coros = [
                    prov.collect_stable_prompt(ctx)
                    for prov in self._stable_prompt_providers
                ]
                dynamic_coros = [
                    prov.collect_dynamic_context(ctx)
                    for prov in self._dynamic_context_providers
                ]
                all_results = await asyncio.gather(
                    *stable_coros,
                    *dynamic_coros,
                    self._collect_attention_packets(
                        ctx, attention_packets=attention_packets
                    ),
                )
            finally:
                if snap_token is not None:
                    reset_turn_task_snapshot(snap_token)
            n_st = len(stable_coros)
            n_dy = len(dynamic_coros)
            stable_batches = list(all_results[:n_st])
            dynamic_batches = list(all_results[n_st : n_st + n_dy])
            filtered_packets = list(all_results[-1])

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
            if isinstance(provider_snapshot, dict):
                provider_snapshot["populated"] = True
                provider_snapshot["stable_batches"] = stable_batches
                provider_snapshot["dynamic_batches"] = dynamic_batches
                provider_snapshot["hints"] = hints

        stable_parts = list(self._stable_sections)
        for batch in stable_batches:
            for sec in batch:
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
        dyn_items: list[Any] = [
            s for s in dyn_input if getattr(s, "content", s) and str(getattr(s, "content", s)).strip()
        ]
        for batch in dynamic_batches:
            for sec in batch:
                c = getattr(sec, "content", sec)
                if c and str(c).strip():
                    dyn_items.append(sec)
        for skill_name, body in self._active_scene_skills.items():
            if body and body.strip():
                dyn_items.append(
                    ContextSection(content=body.strip(), source=f"scene_skill:{skill_name}")
                )
        assembled = self._assembler.assemble(
            history,
            stable_prefix="\n\n".join(stable_parts),
            dynamic_sections=dyn_items,
            attention_hints=hints,
            lane=self._cache_lane,
            tenant_key=self._prefix_cache_tenant_key,
            session_key=self._prefix_cache_session_key,
        )
        obs_meta = merged_meta.get("turn_obs_meta")
        build_ms = round((time.perf_counter() - t_build_start) * 1000.0, 2)
        if isinstance(obs_meta, dict):
            obs_meta["context_build_ms"] = build_ms
            if self._assembler.last_stats is not None:
                obs_meta["context_budget"] = self._assembler.last_stats.as_metadata()
        try:
            import hashlib

            from Mojing.infra.llm_obs import record_turn_span
            from Mojing.infra.pii_redactor import redact_for_observability

            static_prompt_full = redact_for_observability("\n\n".join(stable_parts))
            static_version = (
                hashlib.sha256(static_prompt_full.encode("utf-8")).hexdigest()[:12]
                if static_prompt_full
                else ""
            )
            section_full: list[dict[str, Any]] = []
            for sec in dyn_items:
                src = str(getattr(sec, "source", "dynamic") or "dynamic")
                txt = redact_for_observability(str(getattr(sec, "content", sec) or ""))
                section_full.append(
                    {
                        "source": src,
                        "chars": len(txt),
                        "content": txt,
                    }
                )
            attention_full = [
                {
                    "source": h.source,
                    "placement": h.placement,
                    "content": redact_for_observability(h.content),
                }
                for h in hints
            ]
            record_turn_span(
                name="context_assembly",
                as_type="chain",
                start_time_ns=t_build_start_ns,
                end_time_ns=time.time_ns(),
                duration_ms=build_ms,
                input_data={
                    "query": redact_for_observability(q),
                    "history_messages": len(history),
                    "active_skills": list(self._active_scene_skills.keys()),
                },
                output_data={
                    "static_system_prompt": static_prompt_full,
                    "static_prompt_version": static_version,
                    "stable_prefix_chars": sum(len(p) for p in stable_parts),
                    "dynamic_sections": section_full,
                    "attention_hints": attention_full,
                },
                metadata={
                    "build_ms": build_ms,
                    "context_budget": (
                        self._assembler.last_stats.as_metadata()
                        if self._assembler.last_stats is not None
                        else None
                    ),
                },
            )
        except Exception as exc:
            logger.debug("context_assemble span recording skipped: {}", exc)
        return assembled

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
