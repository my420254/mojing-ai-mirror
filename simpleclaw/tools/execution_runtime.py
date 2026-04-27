"""
让 ReactLoop 保持简单，把 guard / 派发 / 归一化都集中在这一处

JSON 协议：工具如果在 ToolResult.content 里塞 JSON，runtime 会读这些字段判定成败
"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from simpleclaw.core.messages import ToolCall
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

    def __init__(self, runtime_services: RuntimeServices | None = None) -> None:
        self._runtime_services = runtime_services

    @property
    def runtime_services(self) -> RuntimeServices | None:
        return self._runtime_services

    def set_runtime_services(self, runtime_services: RuntimeServices | None) -> None:
        self._runtime_services = runtime_services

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

        if tool.execution_mode == "durable":
            return await self._invoke_durable(tool, params)
        return await self._invoke_inline(tool, params)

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
