"""
让 ReactLoop 保持简单，把 guard / 派发 / 归一化都集中在这一处

JSON 协议：工具如果在 ToolResult.content 里塞 JSON，runtime 会读这些字段判定成败
"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from simpleclaw.core.messages import ToolCall
from simpleclaw.harness.lifecycle import ToolGateDecision, ToolInvocationContext, ToolLifecycle
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult


class ToolExecutionRuntime:
    """Execute one ToolCall through guard, policy, dispatch, and normalization."""

    _ERROR_HINT = "\n\n[Analyze the error above and try a different approach.]"
    _SUCCESS_ACTIONS = {
        "executed",
        "queued",
        "triggered",
        "accepted",
        "noop",
        "deduped",
        "deferred",
    }
    _SUCCESS_STATUSES = {
        "executed",
        "queued",
        "triggered",
        "triggered_async",
        "already_triggered_in_turn",
        "accepted",
        "noop",
        "deduped",
        "deferred",
    }

    def __init__(
        self,
        runtime_services: RuntimeServices | None = None,
        tool_lifecycle: ToolLifecycle | None = None,
    ) -> None:
        self._runtime_services = runtime_services
        self._tool_lifecycle = tool_lifecycle

    @property
    def runtime_services(self) -> RuntimeServices | None:
        return self._runtime_services

    def set_runtime_services(self, runtime_services: RuntimeServices | None) -> None:
        self._runtime_services = runtime_services

    @property
    def tool_lifecycle(self) -> ToolLifecycle | None:
        return self._tool_lifecycle

    def set_tool_lifecycle(self, tool_lifecycle: ToolLifecycle | None) -> None:
        self._tool_lifecycle = tool_lifecycle

    async def invoke(self, call: ToolCall, tool: Tool | None, available_tools: list[str]) -> ToolResult:
        if tool is None:
            available = ", ".join(available_tools)
            return self._error_result(f"Unknown tool: '{call.name}'. Available: {available}")

        try:
            params = tool.cast_params(dict(call.arguments or {}))
        except Exception as exc:
            logger.warning("tool cast_params failed: tool={} err={}", call.name, exc)
            return self._error_result(f"Failed to normalize parameters for '{call.name}': {self._stringify(exc)}")

        try:
            errors = tool.validate_params(params)
        except Exception as exc:
            logger.warning("tool validate_params failed: tool={} err={}", call.name, exc)
            return self._error_result(f"Validator failed for '{call.name}': {self._stringify(exc)}")

        if errors:
            return self._error_result(
                f"Invalid parameters for tool '{call.name}': " + "; ".join(str(e) for e in errors)
            )

        gated = await self._invoke_before_tool(call, tool, params, available_tools)
        if gated is not None:
            return gated

        if tool.execution_mode == "durable":
            return await self._invoke_durable(tool, params)
        return await self._invoke_inline(tool, params)

    async def _invoke_before_tool(
        self,
        call: ToolCall,
        tool: Tool,
        params: dict[str, Any],
        available_tools: list[str],
    ) -> ToolResult | None:
        if self._tool_lifecycle is None:
            return None
        ctx = self._build_invocation_context(call, tool, params, available_tools)
        try:
            decision = await self._tool_lifecycle.before_tool(ctx)
        except Exception as exc:
            logger.warning("tool before_tool failed: tool={} err={}", call.name, exc)
            return self._error_result(f"Tool '{call.name}' before_tool check failed: {self._stringify(exc)}")
        if decision is None or decision.allowed:
            return None
        return self.normalize_result(self._gate_result(call.name, decision))

    @staticmethod
    def _build_invocation_context(
        call: ToolCall,
        tool: Tool,
        params: dict[str, Any],
        available_tools: list[str],
    ) -> ToolInvocationContext:
        metadata: dict[str, Any] = {}
        for attr in (
            "_tenant_key",
            "_session_key",
            "_origin_session_key",
            "_query",
            "_media",
            "_message_id",
        ):
            value = getattr(tool, attr, None)
            if value not in (None, ""):
                metadata[attr.removeprefix("_")] = value

        return ToolInvocationContext(
            call=call,
            tool=tool,
            tool_name=call.name,
            params=params,
            available_tools=list(available_tools),
            tenant_key=_clean_optional_str(getattr(tool, "_tenant_key", None)),
            session_key=_clean_optional_str(getattr(tool, "_session_key", None)),
            origin_session_key=_clean_optional_str(getattr(tool, "_origin_session_key", None)),
            user_message=_clean_optional_str(getattr(tool, "_query", None)),
            metadata=metadata,
        )

    async def _invoke_inline(self, tool: Tool, params: dict[str, Any]) -> ToolResult:
        try:
            result = await tool.execute(**params)
        except Exception as exc:
            logger.warning("tool execute failed: tool={} err={}", tool.name, exc)
            return self._error_result(f"Tool '{tool.name}' raised: {self._stringify(exc)}")
        return self.normalize_result(result)

    async def _invoke_durable(self, tool: Tool, params: dict[str, Any]) -> ToolResult:
        if self._runtime_services is None:
            return self._error_result(f"Tool '{tool.name}' requires runtime services for durable execution")

        try:
            prepared = await tool.prepare_task(**params)
        except Exception as exc:
            logger.warning("tool prepare_task failed: tool={} err={}", tool.name, exc)
            return self._error_result(f"Tool '{tool.name}' failed to prepare task: {self._stringify(exc)}")

        if isinstance(prepared, ToolResult):
            return self.normalize_result(prepared)
        if not isinstance(prepared, TaskEnvelope):
            return self._error_result(f"Tool '{tool.name}' returned invalid durable task")

        try:
            queue_id = await self._runtime_services.submit_task(prepared)
        except Exception as exc:
            logger.warning("tool durable submit failed: tool={} err={}", tool.name, exc)
            return self._error_result(f"Tool '{tool.name}' failed to submit task: {self._stringify(exc)}")

        try:
            await tool.on_task_submitted(prepared, queue_id)
        except Exception as exc:
            logger.warning("tool on_task_submitted failed: tool={} err={}", tool.name, exc)

        return self.normalize_result(tool.durable_result(prepared, queue_id))

    def normalize_result(self, result: ToolResult) -> ToolResult:
        payload = self._parse_payload(result.content)
        if payload is None:
            if result.ok:
                return result
            return ToolResult(content=self._with_error_hint(result.content), ok=False)

        ok = self._payload_indicates_success(payload)
        if ok:
            return ToolResult(content=result.content, ok=True)

        error = payload.get("error")
        if error is not None:
            return self._error_result(str(error))
        if result.ok:
            return result
        return ToolResult(content=self._with_error_hint(result.content), ok=False)

    @classmethod
    def _payload_indicates_success(cls, payload: dict[str, Any]) -> bool:
        explicit_ok = payload.get("ok")
        if isinstance(explicit_ok, bool):
            return explicit_ok
        action = str(payload.get("action") or "").strip().lower()
        status = str(payload.get("status") or "").strip().lower()
        if action in cls._SUCCESS_ACTIONS or status in cls._SUCCESS_STATUSES:
            return True
        if bool(payload.get("created_new_job")) or bool(payload.get("deduped")):
            return True
        return False

    @staticmethod
    def _parse_payload(content: str) -> dict[str, Any] | None:
        try:
            value = json.loads(content)
        except Exception:
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _stringify(exc: Exception) -> str:
        return str(exc).strip() or exc.__class__.__name__

    @classmethod
    def _with_error_hint(cls, text: str) -> str:
        if not text:
            text = "Tool execution failed"
        return text if text.endswith(cls._ERROR_HINT) else text + cls._ERROR_HINT

    @classmethod
    def _error_result(cls, error: str) -> ToolResult:
        if not error.startswith("Error"):
            error = f"Error: {error}"
        return ToolResult(content=cls._with_error_hint(error), ok=False)

    @staticmethod
    def _gate_result(tool_name: str, decision: ToolGateDecision) -> ToolResult:
        return ToolResult(
            content=json.dumps(decision.to_payload(tool_name=tool_name), ensure_ascii=False),
            ok=decision.ok,
        )


def _clean_optional_str(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None
