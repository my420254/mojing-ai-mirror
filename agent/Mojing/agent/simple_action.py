"""Mojing Agent 简单硬件动作（Simple Action）执行器。

使用轻量模型 `doubao-seed-2-0-lite` 搭配极简提示词 `short_action.md` 执行设备控灯与音量调整，
仅开放 `device_command` 与 `device_status` 两个工具，并挂设强制拦截 `capture_photo` 拍照越权的升级门禁。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from loguru import logger

from Mojing.config import make_simple_action_llm_config
from Mojing.context.assembler import ContextAssembler, ContextBuilder
from Mojing.harness.tool_gates import (
    ToolGateDecision,
    ToolInvocationContext,
    ToolLifecycle,
)
from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    ToolResultMessage,
    UserMessage,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.runtime.session_loop import MojingSessionLoop as ReactLoop
from Mojing.runtime.timing import elapsed_ms
from Mojing.tools.registry import ToolRegistry

_ROOT = Path(__file__).resolve().parents[1]
_SHORT_ACTION_PROMPT_PATH = _ROOT / "workspace" / "device" / "short_action.md"


class _CapturePhotoGateHook:
    def __init__(self) -> None:
        self.triggered = False

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name == "device_command":
            params = ctx.params or {}
            if params.get("command") == "capture_photo":
                logger.warning(
                    "🚦 action.gate_violation: capture_photo attempted in simple action lane, escalating!"
                )
                self.triggered = True
                return ToolGateDecision.deny(
                    action="escalate_to_hard",
                    reason="capture_photo is forbidden in simple action lane",
                    ok=False,
                )
        return None


class SimpleActionRunner:
    """基于轻量 Lite 模型执行单轮低延迟设备动作控制。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        cache_repo: Any | None = None,
    ) -> None:
        if llm is None:
            sc_cfg = make_simple_action_llm_config()
            cfg = VolcengineConfig(
                model=sc_cfg.model,
                api_key=sc_cfg.api_key,
                api_base=sc_cfg.api_base or "https://ark.cn-beijing.volces.com/api/v3",
                max_tokens=int(getattr(sc_cfg, "max_tokens", 1024) or 1024),
                temperature=float(getattr(sc_cfg, "temperature", 0.2) or 0.2),
                thinking=bool(getattr(sc_cfg, "thinking", False)),
                prefix_cache_lane="device_simple_action",
            )
            self._llm: Any = VolcengineChatModel(config=cfg, cache_repo=cache_repo)
        else:
            self._llm = llm
        self._prompt_text = ""
        if _SHORT_ACTION_PROMPT_PATH.is_file():
            self._prompt_text = _SHORT_ACTION_PROMPT_PATH.read_text(encoding="utf-8")

    async def run(
        self,
        message: str,
        *,
        source_loop: ReactLoop,
        tenant_key: str,
        session_key: str,
        on_text: Callable[[str], Awaitable[None]] | None = None,
        interrupt_event: asyncio.Event | None = None,
    ) -> tuple[str, bool]:
        """执行设备控制动作。

        Returns:
            tuple[str, bool]: `(回复文本, 是否需升级转入完整 HARD 主通道)`。
        """
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        gate_hook = _CapturePhotoGateHook()
        if isinstance(self._llm, LLMProvider):
            action_tools = []
            tools_map = {}
            for name in ("device_command", "device_status"):
                tool = source_loop.tool_registry.catalog.get(name)
                if tool is not None:
                    action_tools.append(tool)
                    tools_map[name] = tool

            bound = self._llm.bind_tools(action_tools) if action_tools else self._llm
            lc_history = []
            for m in list(source_loop.messages or [])[-6:]:
                if isinstance(m, (UserMessage, UserMessage)):
                    lc_history.append(UserMessage(content=m.content))
                elif isinstance(m, (AssistantMessage, AssistantMessage)):
                    lc_history.append(AssistantMessage(content=m.content or ""))
            lc_history.append(UserMessage(content=message))

            reply_parts: list[str] = []
            needs_escalation = False
            logger.info(
                "⏱ ttft action.started session={} tenant={} +{}ms tools={}",
                session_key,
                tenant_key,
                elapsed_ms(),
                list(tools_map.keys()),
            )
            for _ in range(2):
                lc_messages = ContextAssembler().assemble(
                    system_prompt=self._prompt_text,
                    history=lc_history,
                )
                full_msg: AssistantMessageChunk | None = None
                pending_text: list[str] = []
                leaked_fc_tag = False
                async for chunk in bound.astream(lc_messages):
                    if interrupt_event is not None and interrupt_event.is_set():
                        raise asyncio.CancelledError
                    if isinstance(chunk, AssistantMessageChunk):
                        full_msg = chunk if full_msg is None else full_msg + chunk
                        if chunk.content and not getattr(full_msg, "tool_calls", None):
                            tok = str(chunk.content)
                            pending_text.append(tok)
                            joined = "".join(pending_text)
                            if (
                                "<|FunctionCallBegin|>" in joined
                                or "<|FunctionCall" in joined
                            ):
                                leaked_fc_tag = True
                if leaked_fc_tag:
                    logger.warning(
                        "🚦 action.leaked_fc_tag session={}, escalating to hard",
                        session_key,
                    )
                    needs_escalation = True
                    reply_parts.clear()
                    break
                if pending_text and not getattr(full_msg, "tool_calls", None):
                    text_out = "".join(pending_text)
                    reply_parts.append(text_out)
                    if on_text is not None:
                        await on_text(text_out)

                tool_calls = (
                    list(getattr(full_msg, "tool_calls", None) or [])
                    if full_msg is not None
                    else []
                )
                if not tool_calls:
                    break
                lc_history.append(
                    AssistantMessage(
                        content=str(getattr(full_msg, "content", "") or ""),
                        tool_calls=tool_calls,
                    )
                )
                for tc in tool_calls:
                    t_name = str(tc.get("name") or "")
                    t_args = dict(tc.get("args") or {})
                    t_id = str(tc.get("id") or "")
                    decision = await gate_hook.before_tool(
                        ToolInvocationContext(
                            call=tc,
                            tool=tools_map.get(t_name),
                            tool_name=t_name,
                            params=t_args,
                            tenant_key=tenant_key,
                            session_key=session_key,
                            user_message=message,
                        )
                    )
                    if decision is not None and not decision.allowed:
                        needs_escalation = True
                        break
                    tool_obj = tools_map.get(t_name)
                    if tool_obj is None:
                        t_content = f"Error: unknown tool {t_name}"
                    else:
                        from Mojing.context.types import ToolCall as MojingToolCall
                        from Mojing.tools.execution_runtime import ToolExecutionRuntime

                        action_rt = (
                            getattr(
                                source_loop.tool_registry, "_execution_runtime", None
                            )
                            or ToolExecutionRuntime()
                        )
                        res = await action_rt.invoke(
                            MojingToolCall(id=t_id, name=t_name, arguments=t_args),
                            tool_obj,
                            list(tools_map.keys()),
                            runtime_context={
                                "tenant_key": tenant_key,
                                "session_key": session_key,
                                "query": message,
                                "user_query": message,
                            },
                        )
                        t_content = str(getattr(res, "content", res))
                    lc_history.append(
                        ToolResultMessage(
                            content=t_content, tool_call_id=t_id, name=t_name
                        )
                    )
                if needs_escalation:
                    break

            final_text = "".join(reply_parts).strip()
            if not needs_escalation and final_text:
                source_loop.messages.append(UserMessage(message))
                source_loop.messages.append(AssistantMessage(final_text))
            return ("" if needs_escalation else final_text), needs_escalation

        # 1. 提取仅包含 device_command 与 device_status 的精简工具注册表并配置拍照熔断闸门
        action_registry = ToolRegistry(
            runtime_services=source_loop.tool_registry.runtime_services,
            tool_lifecycle=ToolLifecycle([gate_hook]),
            invocation_store=source_loop.tool_registry.invocation_store,
            permission_policy=source_loop.tool_registry.permission_policy,
        )
        for name in ("device_command", "device_status"):
            tool = source_loop.tool_registry.catalog.get(name)
            if tool is not None:
                action_registry.register(tool)

        builder = ContextBuilder(
            stable_sections=[self._prompt_text],
            tenant_key=tenant_key,
            cache_lane="device_simple_action",
            cache_session_key=session_key,
            prefix_cache_tenant_key="__mojing_shared__",
            prefix_cache_session_key="__shared_action__",
        )

        action_loop = ReactLoop(
            self._llm,
            action_registry,
            max_iterations=2,
            context_builder=builder,
        )

        # 挂载历史消息与偏移量
        action_loop.messages = list(source_loop.messages)
        action_loop.history_offset = getattr(source_loop, "history_offset", 0)
        action_loop.consolidated_from = getattr(source_loop, "consolidated_from", 0)
        reply_parts: list[str] = []
        needs_escalation = False

        logger.info(
            "⏱ ttft action.started session={} tenant={} +{}ms tools={}",
            session_key,
            tenant_key,
            elapsed_ms(),
            action_registry.tool_names,
        )

        try:
            async for event in action_loop.run(
                message, interrupt_event=interrupt_event
            ):
                if gate_hook.triggered:
                    needs_escalation = True
                    break
                ev_type = getattr(event, "type", None)
                if ev_type == "text" and getattr(event, "token", None):
                    reply_parts.append(event.token)
                    if on_text is not None:
                        await on_text(event.token)
                elif ev_type == "tool_result":
                    if gate_hook.triggered:
                        needs_escalation = True
                        break
        finally:
            waiter = getattr(action_loop, "wait_background_tasks", None)
            if waiter is not None:
                res = waiter(timeout=2.0)
                if inspect.isawaitable(res):
                    await res

        # 检查生成消息中是否包含非法 capture_photo
        if not needs_escalation and not gate_hook.triggered:
            for msg in action_loop.messages[len(source_loop.messages) :]:
                if isinstance(msg, AssistantMessage) and msg.tool_calls:
                    for call in msg.tool_calls:
                        c_name = (
                            call.get("name")
                            if isinstance(call, dict)
                            else getattr(call, "name", "")
                        )
                        c_args = (
                            (call.get("args") or call.get("arguments"))
                            if isinstance(call, dict)
                            else getattr(call, "arguments", None)
                        )
                        if (
                            c_name == "device_command"
                            and (c_args or {}).get("command") == "capture_photo"
                        ):
                            needs_escalation = True
                            break

        if needs_escalation or gate_hook.triggered:
            return "", True

        full_text = "".join(reply_parts).strip()
        # 同步回写消息与状态至主循环历史
        source_loop.messages = list(action_loop.messages)
        if hasattr(source_loop, "history_offset"):
            source_loop.history_offset = action_loop.history_offset
        if hasattr(source_loop, "consolidated_from"):
            source_loop.consolidated_from = action_loop.consolidated_from
        return full_text, False
