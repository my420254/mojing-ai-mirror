from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    Message,
    UserMessage,
    ToolResultMessage,
)

from Mojing.context.assembler import ContextAssembler
from Mojing.context.types import ToolCall
from Mojing.tools.base import compute_tool_call_fingerprint


@dataclass(slots=True)
class LoopEvent:
    type: str
    token: str = ""
    tool_name: str = ""
    result: str = ""
    message: str = ""
    arguments: dict[str, Any] | None = None


@dataclass(slots=True)
class TextEvent(LoopEvent):
    type: str = "text"


@dataclass(slots=True)
class ToolResultEvent(LoopEvent):
    type: str = "tool_result"


@dataclass(slots=True)
class DoneEvent(LoopEvent):
    type: str = "done"


@dataclass(slots=True)
class ErrorEvent(LoopEvent):
    type: str = "error"


from Mojing.safety.untrusted import truncate_tool_output_for_llm


def build_user_content(
    message: str, media: list[str] | None = None
) -> str | list[dict[str, Any]]:
    if not media:
        return message
    parts: list[dict[str, Any]] = []
    if message:
        parts.append({"type": "text", "text": message})
    for ref in media:
        parts.append({"type": "image_url", "image_url": {"url": ref}})
    return parts


_PARALLEL_READ_ONLY_TOOLS = frozenset(
    {
        "query_weather",
        "retrieve_evidence",
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
        "check_runtime_status",
        "search_skincare_knowledge",
        "device_status",
        "cron_list",
        "list_reminders",
    }
)
_MAX_CALLS_PER_TOOL_PER_TURN = 2
_TURN_TOKEN_HARD_BUDGET = 24_576


class MojingSessionLoop:

    def __init__(
        self,
        llm: LLMProvider | Any,
        tool_registry: Any,
        *,
        max_iterations: int = 7,
        context_builder: Any | None = None,
        tool_lifecycle: Any | None = None,
        messages: list[Message] | None = None,
        history_offset: int = 0,
        consolidated_from: int = 0,
        compressor: Any | None = None,
        on_context_compressed: Any | None = None,
        **_: Any,
    ) -> None:
        self.llm = llm
        self.tool_registry = tool_registry
        self.max_iterations = max_iterations
        self.context_builder = context_builder
        self.tool_lifecycle = tool_lifecycle
        self.compressor = compressor
        self.on_context_compressed = on_context_compressed
        self.messages: list[Message] = list(messages or [])
        self.history_offset = history_offset
        self.consolidated_from = consolidated_from
        self.last_usage: dict[str, int] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }

    @property
    def absolute_message_count(self) -> int:
        return self.history_offset + len(self.messages)

    def local_index_for_absolute(self, absolute_idx: int) -> int:
        return max(0, min(len(self.messages), absolute_idx - self.history_offset))

    def messages_since_absolute(self, absolute_idx: int) -> list[Message]:
        return list(self.messages[self.local_index_for_absolute(absolute_idx) :])

    def normalize_message_window(self) -> None:
        while self.messages and isinstance(self.messages[0], ToolResultMessage):
            self.messages.pop(0)
            self.history_offset += 1

    async def wait_background_tasks(self, timeout: float = 2.0) -> None:
        del timeout

    async def run(
        self,
        message: str,
        *,
        persist_user_input: bool = True,
        dynamic_context_sections: list[Any] | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        attention_packets: list[Any] | None = None,
        context_metadata: dict[str, Any] | None = None,
        interrupt_event: asyncio.Event | None = None,
        llm: LLMProvider | None = None,
        **_: Any,
    ) -> AsyncIterator[LoopEvent]:
        meta = dict(context_metadata or {})
        self.last_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        sess_key = str(meta.get("session_key") or meta.get("tenant_key") or "__default__")
        seen_lifecycles: set[int] = set()
        for lc in (
            self.tool_lifecycle,
            getattr(getattr(self.tool_registry, "_execution_runtime", None), "tool_lifecycle", None),
            getattr(getattr(self.tool_registry, "_runtime", None), "tool_lifecycle", None),
        ):
            if lc is not None and id(lc) not in seen_lifecycles:
                seen_lifecycles.add(id(lc))
                reset_fn = getattr(lc, "reset_turn", None)
                if callable(reset_fn):
                    reset_fn(sess_key)

        user_msg = UserMessage(content=build_user_content(message, media))
        model_user_msg = (
            UserMessage(
                content=build_user_content(
                    message, list(media or []) + list(model_media or [])
                )
            )
            if model_media
            else user_msg
        )
        in_turn: list[Message] = [model_user_msg]
        if persist_user_input:
            self.messages.append(user_msg)

        tools_map = {}
        if self.tool_registry is not None:
            raw = getattr(self.tool_registry, "_tools", None) or getattr(
                self.tool_registry, "tools", None
            )
            if isinstance(raw, dict):
                tools_map = dict(raw)
            elif hasattr(self.tool_registry, "catalog"):
                tools_map = dict(
                    getattr(self.tool_registry.catalog, "_tools", {}) or {}
                )

        tools_list = list(tools_map.values())
        if self.tool_registry is not None and hasattr(self.tool_registry, "exposure_state"):
            exp_state = getattr(self.tool_registry, "exposure_state", None)
            for t in tools_list:
                if getattr(t, "name", "") == "load_skill" and hasattr(t, "set_context"):
                    t.set_context(
                        context_builder=getattr(self.context_builder, "_builder", None)
                        or self.context_builder,
                        exposure_state=exp_state,
                    )
        active_llm = llm or self.llm
        model = (
            active_llm.bind_tools(tools_list)
            if tools_list and hasattr(active_llm, "bind_tools")
            else active_llm
        )
        system_prompt = ""
        if self.context_builder is not None and hasattr(
            self.context_builder, "build_system_prompt"
        ):
            system_prompt = self.context_builder.build_system_prompt(
                dynamic_sections=dynamic_context_sections,
                context_metadata=context_metadata,
            )

        assembler = ContextAssembler()
        seen_fps: set[str] = set()
        tool_call_counts: dict[str, int] = {}
        consecutive_dupe_turns = 0
        force_closing_step = False
        tenant_key = str(meta.get("tenant_key") or "")
        turn_provider_snapshot: dict[str, Any] = {}
        iter_context_metadata = {
            **(context_metadata or {}),
            "_turn_provider_snapshot": turn_provider_snapshot,
        }
        for iteration in range(self.max_iterations):
            if interrupt_event is not None and interrupt_event.is_set():
                raise asyncio.CancelledError
            history = self.messages if persist_user_input else (self.messages + in_turn)
            if (
                iteration == 0
                and self.compressor is not None
                and hasattr(self.compressor, "compress_window")
            ):
                comp_res = await self.compressor.compress_window(
                    history,
                    session_key=sess_key,
                    tenant_key=tenant_key,
                )
                if comp_res.changed:
                    offset_before = self.history_offset
                    if persist_user_input:
                        self.messages = list(comp_res.current)
                        self.history_offset += comp_res.dropped_count
                        history = self.messages
                    else:
                        history = list(comp_res.current)
                    offset_after = self.history_offset
                    if self.on_context_compressed is not None:
                        from Mojing.context.compressor import ContextCompressionEvent

                        ev = ContextCompressionEvent(
                            reason="token_budget",
                            dropped_count=comp_res.dropped_count,
                            summary_text=comp_res.summary_text,
                            tokens_before=comp_res.tokens_before,
                            tokens_after=comp_res.tokens_after,
                            dropped=list(comp_res.dropped),
                            history_offset_before=offset_before,
                            history_offset_after=offset_after,
                            iteration=iteration,
                            trigger="token_budget",
                        )
                        cb_res = self.on_context_compressed(ev)
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
            if persist_user_input and model_media and history:
                history = [
                    model_user_msg if m is user_msg else m for m in history
                ]
            effective_dynamic_sections = list(dynamic_context_sections or ())
            if any(
                kw in message
                for kw in ("流脓", "渗液", "水疱", "破溃", "大面积红肿", "眼周肿胀", "呼吸困难")
            ):
                from Mojing.context.types import ContextSection

                effective_dynamic_sections.append(
                    ContextSection(
                        content="【急性重度症状安全红线】用户描述疑似急性重度皮肤病变/感染或过敏急症。第一句必须立即叫停所有功能性护肤品，并明确建议立即前往皮肤科就诊；严禁推荐任何处方药、激素药膏或替代护肤方案。",
                        source="acute_medical_redline",
                    )
                )
            if self.compressor is not None and hasattr(
                self.compressor, "get_session_summary"
            ):
                anchored_summary = str(
                    self.compressor.get_session_summary(
                        session_key=sess_key,
                        tenant_key=tenant_key,
                    )
                    or ""
                ).strip()
                if anchored_summary and not getattr(
                    self.compressor, "include_summary_message", False
                ):
                    from Mojing.context.types import ContextSection

                    effective_dynamic_sections.append(
                        ContextSection(
                            content=f"【早期对话锚点摘要】\n{anchored_summary}",
                            source="anchored_compression",
                        )
                    )
            is_closing_step = (
                self.max_iterations >= 2 and iteration == (self.max_iterations - 1)
            ) or force_closing_step
            from Mojing.context.assembler import estimate_message_tokens

            turn_tokens = sum(estimate_message_tokens(m) for m in in_turn)
            over_turn_budget = turn_tokens > _TURN_TOKEN_HARD_BUDGET
            if is_closing_step:
                from Mojing.context.types import ContextSection

                effective_dynamic_sections.append(
                    ContextSection(
                        content="【系统收尾指令】已达到本轮工具调用步数上限，请立即基于已有信息用自然语言温和收尾并回答用户，不要再调用任何工具。",
                        source="react_closing_guardrail",
                    )
                )
            elif over_turn_budget:
                from Mojing.context.types import ContextSection

                effective_dynamic_sections.append(
                    ContextSection(
                        content="【系统预算指令】本轮上下文预算已达上限，请停止派发新的增量后台任务，直接总结已有结果回答用户。",
                        source="react_token_budget_guardrail",
                    )
                )
            if self.context_builder is not None and hasattr(
                self.context_builder, "build_runtime_items"
            ):
                lc_messages = await self.context_builder.build_runtime_items(
                    history,
                    dynamic_sections=effective_dynamic_sections,
                    context_metadata=iter_context_metadata,
                )
            else:
                lc_messages = assembler.assemble(
                    history,
                    system_prompt=system_prompt,
                    dynamic_sections=effective_dynamic_sections,
                )
                obs_meta = meta.get("turn_obs_meta")
                if isinstance(obs_meta, dict) and assembler.last_stats is not None:
                    obs_meta["context_budget"] = assembler.last_stats.as_metadata()
            visible_tools_list = tools_list
            if (
                self.tool_registry is not None
                and getattr(self.tool_registry, "exposure_state", None) is not None
                and hasattr(self.tool_registry, "visible_tool_names")
            ):
                vis_names = set(self.tool_registry.visible_tool_names())
                visible_tools_list = [
                    t for t in tools_list if getattr(t, "name", "") in vis_names
                ]
            full_msg: AssistantMessageChunk | None = None
            if is_closing_step:
                active_tools_for_step: list[Any] = []
                if hasattr(active_llm, "bind_tools"):
                    try:
                        step_model = active_llm.bind_tools(
                            visible_tools_list, tool_choice="none"
                        )
                    except TypeError:
                        step_model = active_llm
                else:
                    step_model = active_llm
            elif over_turn_budget:
                active_tools_for_step = [
                    t for t in visible_tools_list if getattr(t, "read_only", False)
                ]
                step_model = (
                    active_llm.bind_tools(active_tools_for_step)
                    if active_tools_for_step and hasattr(active_llm, "bind_tools")
                    else active_llm
                )
            else:
                active_tools_for_step = visible_tools_list
                step_model = (
                    active_llm.bind_tools(active_tools_for_step)
                    if active_tools_for_step and hasattr(active_llm, "bind_tools")
                    else active_llm
                )
            tool_schemas = [
                t.to_openai_schema() if hasattr(t, "to_openai_schema") else t
                for t in active_tools_for_step
            ] or None
            if hasattr(step_model, "astream"):
                if not hasattr(active_llm, "bind_tools"):
                    import inspect as _inspect

                    sig = _inspect.signature(step_model.astream)
                    if "tools" in sig.parameters or any(
                        p.kind == _inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    ):
                        stream = step_model.astream(lc_messages, tools=tool_schemas)
                    else:
                        stream = step_model.astream(lc_messages)
                else:
                    stream = step_model.astream(lc_messages)
            else:
                stream = step_model.stream_with_retry(lc_messages, tools=tool_schemas)
            extra_tool_calls: list[dict[str, Any]] = []
            try:
                async for chunk in stream:
                    if interrupt_event is not None and interrupt_event.is_set():
                        raise asyncio.CancelledError
                    if isinstance(chunk, AssistantMessageChunk):
                        full_msg = chunk if full_msg is None else full_msg + chunk
                        if chunk.content and not getattr(full_msg, "tool_calls", None):
                            yield TextEvent(token=str(chunk.content))
                    elif (isinstance(chunk, dict) and chunk.get("name")) or getattr(
                        chunk, "name", None
                    ):
                        if isinstance(chunk, dict):
                            tc_id = str(
                                chunk.get("id") or f"call_{len(extra_tool_calls) + 1}"
                            )
                            tc_name = str(chunk.get("name") or "")
                            tc_args = (
                                chunk.get("args")
                                if chunk.get("args") is not None
                                else (chunk.get("arguments") or {})
                            )
                        else:
                            tc_id = str(
                                getattr(chunk, "id", "")
                                or f"call_{len(extra_tool_calls) + 1}"
                            )
                            tc_name = str(getattr(chunk, "name", ""))
                            tc_args = (
                                getattr(chunk, "args", None)
                                or getattr(chunk, "arguments", None)
                                or {}
                            )
                        extra_tool_calls.append(
                            {"id": tc_id, "name": tc_name, "args": tc_args}
                        )
                    else:
                        tok = (
                            getattr(chunk, "delta", None)
                            or getattr(chunk, "token", None)
                            or ""
                        )
                        if tok:
                            c = AssistantMessageChunk(content=str(tok))
                            full_msg = c if full_msg is None else full_msg + c
                            yield TextEvent(token=str(tok))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                yield ErrorEvent(message=str(exc))
                return

            um = (
                getattr(full_msg, "usage_metadata", None)
                if full_msg is not None
                else None
            )
            if not isinstance(um, dict) or not (
                um.get("input_tokens") or um.get("output_tokens")
            ):
                um = getattr(step_model, "_last_usage", None)
            if isinstance(um, dict):
                self.last_usage["input_tokens"] += int(um.get("input_tokens") or 0)
                self.last_usage["output_tokens"] += int(um.get("output_tokens") or 0)
                self.last_usage["total_tokens"] += int(um.get("total_tokens") or 0)

            tool_calls = (
                list(getattr(full_msg, "tool_calls", None) or [])
                if full_msg is not None
                else []
            ) + extra_tool_calls
            if is_closing_step and tool_calls:
                tool_calls = []
            if not tool_calls:
                final_text = (
                    str(getattr(full_msg, "content", "") or "")
                    if full_msg is not None
                    else ""
                )
                if is_closing_step and not final_text.strip():
                    final_text = "我已经帮你把刚才的请求提交后台处理了，等结果出来后会第一时间通知你。"
                    yield TextEvent(token=final_text)
                ai_msg = AssistantMessage(content=final_text)
                if persist_user_input:
                    self.messages.append(ai_msg)
                else:
                    in_turn.append(ai_msg)
                yield DoneEvent(result=final_text)
                return

            ai_msg = AssistantMessage(
                content=str(getattr(full_msg, "content", "") or ""),
                tool_calls=tool_calls,
            )
            if persist_user_input:
                self.messages.append(ai_msg)
            else:
                in_turn.append(ai_msg)

            all_dupes_this_iter = True
            turn_runtime_ctx = {
                **(context_metadata or {}),
                "query": message,
                "user_query": message,
            }

            async def _exec_single_tool(t_name: str, t_id: str, t_args: dict[str, Any]) -> str:
                if self.tool_registry is not None and hasattr(
                    self.tool_registry, "execute"
                ):
                    res = await self.tool_registry.execute(
                        ToolCall(id=t_id, name=t_name, arguments=t_args),
                        interrupt_event=interrupt_event,
                        runtime_context=turn_runtime_ctx,
                    )
                    return str(getattr(res, "content", res))
                if t_name in tools_map:
                    from Mojing.tools.execution_runtime import ToolExecutionRuntime

                    res = await ToolExecutionRuntime().invoke(
                        ToolCall(id=t_id, name=t_name, arguments=t_args),
                        tools_map[t_name],
                        list(tools_map.keys()),
                        interrupt_event=interrupt_event,
                        runtime_context=turn_runtime_ctx,
                    )
                    return str(getattr(res, "content", res))
                return f"Error: unknown tool {t_name}"

            prepared_calls: list[tuple[str, str, dict[str, Any], str]] = []
            for tc in tool_calls:
                t_name = str(tc.get("name") or "")
                t_id = str(tc.get("id") or "")
                t_args = dict(tc.get("args") or {})
                fp = compute_tool_call_fingerprint(t_name, t_args)
                if fp in seen_fps:
                    prepared_calls.append((t_name, t_id, t_args, "dupe"))
                    continue
                if tool_call_counts.get(t_name, 0) >= _MAX_CALLS_PER_TOOL_PER_TURN:
                    all_dupes_this_iter = False
                    prepared_calls.append((t_name, t_id, t_args, "cap"))
                    continue
                all_dupes_this_iter = False
                seen_fps.add(fp)
                tool_call_counts[t_name] = tool_call_counts.get(t_name, 0) + 1
                prepared_calls.append((t_name, t_id, t_args, "run"))

            non_dupe_indices = [
                idx for idx, (_, _, _, mode) in enumerate(prepared_calls) if mode == "run"
            ]
            ro_indices = [
                idx
                for idx in non_dupe_indices
                if prepared_calls[idx][0] in _PARALLEL_READ_ONLY_TOOLS
                or bool(getattr(tools_map.get(prepared_calls[idx][0]), "read_only", False))
            ]

            resolved_contents: dict[int, str] = {}
            if len(ro_indices) > 1:
                parallel_results = await asyncio.gather(
                    *(
                        _exec_single_tool(
                            prepared_calls[idx][0],
                            prepared_calls[idx][1],
                            prepared_calls[idx][2],
                        )
                        for idx in ro_indices
                    )
                )
                for idx, content in zip(ro_indices, parallel_results):
                    resolved_contents[idx] = content

            for idx, (t_name, t_id, t_args, mode) in enumerate(prepared_calls):
                if mode == "dupe":
                    import json as _json

                    t_content = _json.dumps(
                        {
                            "ok": False,
                            "action": "deduped",
                            "reason": "duplicate_tool_invocation_in_turn",
                            "message_focus": f"{t_name} 刚刚已经以相同参数执行过，请勿重复调用，直接根据上一次结果回答。",
                        },
                        ensure_ascii=False,
                    )
                elif mode == "cap":
                    import json as _json

                    t_content = _json.dumps(
                        {
                            "ok": False,
                            "action": "capped",
                            "reason": "tool_per_turn_cap_exceeded",
                            "message_focus": f"{t_name} 本轮已达到最多 {_MAX_CALLS_PER_TOOL_PER_TURN} 次调用上限，请勿微调参数继续重试，直接基于已有结果回答。",
                        },
                        ensure_ascii=False,
                    )
                elif idx in resolved_contents:
                    t_content = resolved_contents[idx]
                else:
                    t_content = await _exec_single_tool(t_name, t_id, t_args)
                tm = ToolResultMessage(content=t_content, tool_call_id=t_id, name=t_name)
                if persist_user_input:
                    self.messages.append(tm)
                else:
                    in_turn.append(tm)
                yield ToolResultEvent(
                    tool_name=t_name,
                    result=t_content,
                    arguments=dict(t_args) if isinstance(t_args, dict) else None,
                )

            # 异步 durable 工具（如 deep_research / analyze_image / generate_skin_diary）单次提交成功后
            # 直接输出确定的用户确认文案，省去第 2 轮多余的大模型复述往返。
            if (
                len(prepared_calls) == 1
                and prepared_calls[0][3] == "run"
                and not str(getattr(full_msg, "content", "") or "").strip()
                and getattr(tools_map.get(prepared_calls[0][0]), "execution_mode", "") == "durable"
            ):
                import json as _json

                try:
                    _parsed = _json.loads(t_content)
                except (_json.JSONDecodeError, TypeError) as exc:
                    logger.debug("Durable fast-reply JSON parse skipped: {}", exc)
                    _parsed = None
                if (
                    isinstance(_parsed, dict)
                    and _parsed.get("ok") is True
                    and _parsed.get("action") == "submitted"
                ):
                    fast_reply = str(_parsed.get("message_focus") or "").strip()
                    if fast_reply:
                        yield TextEvent(token=fast_reply)
                        ai_fast = AssistantMessage(content=fast_reply)
                        if persist_user_input:
                            self.messages.append(ai_fast)
                        else:
                            in_turn.append(ai_fast)
                        yield DoneEvent(result=fast_reply)
                        return

            if all_dupes_this_iter:
                consecutive_dupe_turns += 1
                force_closing_step = True
                if consecutive_dupe_turns >= 2:
                    yield ErrorEvent(
                        message="服务正在整理刚才的处理结果，请稍后重试。"
                    )
                    return
            else:
                consecutive_dupe_turns = 0

        yield ErrorEvent(
            message=f"MojingSessionLoop exceeded max_iterations={self.max_iterations}"
        )


ReactLoop = MojingSessionLoop
