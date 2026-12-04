from __future__ import annotations

import asyncio
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from Mojing.context.types import ToolCall
from Mojing.harness.tool_gates import ToolLifecycle
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.catalog import ToolAvailabilityState, ToolCatalog, ToolExposureState
from Mojing.tools.execution_runtime import ToolExecutionRuntime
from Mojing.tools.interrupt import InterruptPolicy, interrupt_policy_for

if TYPE_CHECKING:
    from Mojing.runtime.services import RuntimeServices
    from Mojing.tools.invocation import ToolInvocationStore


class ToolRegistry:

    def __init__(
        self,
        runtime_services: RuntimeServices | None = None,
        tool_lifecycle: ToolLifecycle | None = None,
        invocation_store: ToolInvocationStore | None = None,
        *,
        tool_catalog: ToolCatalog | None = None,
        exposure_state: ToolExposureState | None = None,
        availability_state: ToolAvailabilityState | None = None,
        tool_cache: object | None = None,
    ) -> None:
        self._catalog = tool_catalog or ToolCatalog()
        self._exposure_state = exposure_state
        self._availability_state = availability_state or ToolAvailabilityState()

        self._execution_runtime = ToolExecutionRuntime(
            runtime_services=runtime_services,
            tool_lifecycle=tool_lifecycle,
            invocation_store=invocation_store,
            tool_cache=tool_cache,
        )

        self._concurrency_gate = _ToolConcurrencyGate()

    @property
    def tool_cache(self) -> object | None:
        return self._execution_runtime.tool_cache

    def set_tool_cache(self, tool_cache: object | None) -> None:
        self._execution_runtime.set_tool_cache(tool_cache)

    @property
    def catalog(self) -> ToolCatalog:
        return self._catalog

    @property
    def exposure_state(self) -> ToolExposureState | None:
        return self._exposure_state

    def set_exposure_state(self, exposure_state: ToolExposureState | None) -> None:
        self._exposure_state = exposure_state

    @property
    def availability_state(self) -> ToolAvailabilityState:
        return self._availability_state

    def set_availability_state(self, availability_state: ToolAvailabilityState) -> None:
        self._availability_state = availability_state

    @property
    def runtime_services(self) -> RuntimeServices | None:
        return self._execution_runtime.runtime_services

    def set_runtime_services(self, runtime_services: RuntimeServices | None) -> None:
        self._execution_runtime.set_runtime_services(runtime_services)

    @property
    def tool_lifecycle(self) -> ToolLifecycle | None:
        return self._execution_runtime.tool_lifecycle

    def set_tool_lifecycle(self, tool_lifecycle: ToolLifecycle | None) -> None:
        self._execution_runtime.set_tool_lifecycle(tool_lifecycle)

    @property
    def invocation_store(self) -> ToolInvocationStore | None:
        return self._execution_runtime.invocation_store

    def set_invocation_store(
        self, invocation_store: ToolInvocationStore | None
    ) -> None:
        self._execution_runtime.set_invocation_store(invocation_store)

    @property
    def tool_names(self) -> list[str]:
        return self._catalog.tool_names

    @property
    def tools(self) -> list[Tool]:
        return self._catalog.tools


    def register(self, tool: Tool) -> None:
        self._catalog.register(tool)


    def schemas(
        self, exposure: ToolExposureState | Iterable[str] | None = None
    ) -> list[dict]:
        return self._catalog.schemas_for(self.visible_tool_names(exposure))

    def eligible_tool_names(self) -> list[str]:
        return self._availability_state.eligible_tool_names(self._catalog)

    def visible_tool_names(
        self, exposure: ToolExposureState | Iterable[str] | None = None
    ) -> list[str]:
        effective = exposure if exposure is not None else self._exposure_state
        eligible = set(self.eligible_tool_names())
        if effective is None:
            return [name for name in self.tool_names if name in eligible]
        if isinstance(effective, ToolExposureState):
            return [
                name
                for name in effective.visible_tool_names(self._catalog)
                if name in eligible
            ]
        allowed = set(str(name).strip() for name in effective if str(name).strip())
        return [
            name for name in self.tool_names if name in allowed and name in eligible
        ]


    async def execute(
        self,
        call: ToolCall,
        interrupt_event: asyncio.Event | None = None,
        *,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolResult:
        eligible_names = self.eligible_tool_names()
        tool = (
            self._catalog.get(call.name) if call.name in set(eligible_names) else None
        )
        if (
            tool is not None
            and self._exposure_state is not None
            and not self._exposure_state.is_visible(call.name, self._catalog)
        ):
            return ToolResult(
                content=(
                    f"Error: Tool '{call.name}' is deferred and not unlocked in this turn. "
                    "Call load_skill first to unlock it."
                ),
                ok=False,
            )
        is_safe = False
        if tool is not None:
            try:
                is_safe = bool(tool.concurrency_safe_for(dict(call.arguments or {})))
            except Exception as exc:
                from loguru import logger

                logger.debug("tool.concurrency_safe_for failed: {}", exc)
                is_safe = False

        async with self._concurrency_gate.hold(is_safe):
            return await self._execution_runtime.invoke(
                call,
                tool,
                eligible_names,
                interrupt_event=interrupt_event,
                runtime_context=runtime_context,
            )


    def needs_followup(self, call: ToolCall) -> bool:
        tool = (
            self._catalog.get(call.name)
            if call.name in set(self.eligible_tool_names())
            else None
        )
        return tool.needs_followup if tool is not None else True

    def interrupt_policy(self, call: ToolCall) -> InterruptPolicy:
        tool = (
            self._catalog.get(call.name)
            if call.name in set(self.eligible_tool_names())
            else None
        )
        return interrupt_policy_for(tool)


class _ToolConcurrencyGate:

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active_safe = 0
        self._unsafe_active = False
        self._waiting_unsafe = (
            0
        )

    @asynccontextmanager
    async def hold(self, is_safe: bool):
        acquired = False
        if is_safe:
            async with self._condition:
                await self._condition.wait_for(
                    lambda: not self._unsafe_active and self._waiting_unsafe == 0
                )
                self._active_safe += 1
                acquired = True
        else:
            async with self._condition:
                self._waiting_unsafe += 1
                try:
                    await self._condition.wait_for(
                        lambda: not self._unsafe_active and self._active_safe == 0
                    )
                    self._unsafe_active = True
                    acquired = True
                finally:
                    self._waiting_unsafe -= 1
                    if not acquired:
                        self._condition.notify_all()

        try:
            yield
        finally:
            if acquired:
                async with self._condition:
                    if is_safe:
                        self._active_safe = max(0, self._active_safe - 1)
                    else:
                        self._unsafe_active = False
                    self._condition.notify_all()
