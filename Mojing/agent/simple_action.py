"""Simple Action runner for Mojing Agent.

Handles device lighting and volume commands using doubao-seed-2-0-lite with
the compact short_action.md prompt, only 2 tools (device_command, device_status),
and a strict gate forbidding capture_photo.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger
from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.events import TextEvent, ToolResultEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.core.messages import AssistantMessage
from simpleclaw.core.timing import elapsed_ms
from simpleclaw.harness.lifecycle import (
    ToolGateDecision,
    ToolInvocationContext,
    ToolLifecycle,
)
from simpleclaw.llm.volcengine import VolcengineLLM
from simpleclaw.tools.registry import ToolRegistry

from Mojing.config import make_simple_action_llm_config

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
    """Executes single-turn device action through lightweight Lite model."""

    def __init__(
        self,
        *,
        llm: VolcengineLLM | None = None,
        cache_repo: Any | None = None,
    ) -> None:
        self._llm = llm or VolcengineLLM(
            make_simple_action_llm_config(),
            cache_repo=cache_repo,
            prefix_cache_lane="device_simple_action",
        )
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
        """Execute device action.

        Returns:
            tuple[str, bool]: (reply_text, needs_escalation)
        """
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError

        # 1. 提取仅包含 device_command 与 device_status 的精简工具注册表并配置拍照熔断闸门
        gate_hook = _CapturePhotoGateHook()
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
            session_key, tenant_key, elapsed_ms(), action_registry.tool_names,
        )

        try:
            async for event in action_loop.run(message, interrupt_event=interrupt_event):
                if gate_hook.triggered:
                    needs_escalation = True
                    break
                if isinstance(event, TextEvent) and event.token:
                    reply_parts.append(event.token)
                    if on_text is not None:
                        await on_text(event.token)
                elif isinstance(event, ToolResultEvent):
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
            for msg in action_loop.messages[len(source_loop.messages):]:
                if isinstance(msg, AssistantMessage) and msg.tool_calls:
                    for call in msg.tool_calls:
                        if call.name == "device_command" and (call.arguments or {}).get("command") == "capture_photo":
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
