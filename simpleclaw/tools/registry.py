"""ToolRegistry —— Agent 的工具查找与分发层。

注册表有三项职责：

  1. schemas()        —— 返回所有工具的 JSON Schema，供 LLM 的 `tools` 参数使用
  2. execute(call)    —— 将 ToolCall 分发给对应工具并返回其 ToolResult
  3. needs_followup() —— 告知 Loop 某次调用是循环耦合还是循环解耦

ReactLoop 持有一个 ToolRegistry，从不直接操作单个 Tool 对象。
"""

from __future__ import annotations

from simpleclaw.core.messages import ToolCall
from simpleclaw.harness.lifecycle import ToolLifecycle
from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.execution_runtime import ToolExecutionRuntime

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simpleclaw.runtime.services import RuntimeServices
    from simpleclaw.tools.invocation import ToolInvocationStore


class ToolRegistry:
    """ReactLoop 会话中所有可用工具的注册表。"""

    def __init__(
        self,
        runtime_services: "RuntimeServices | None" = None,
        tool_lifecycle: ToolLifecycle | None = None,
        invocation_store: "ToolInvocationStore | None" = None,
    ) -> None:
        self._tools: dict[str, Tool] = {}
        self._execution_runtime = ToolExecutionRuntime(
            runtime_services=runtime_services,
            tool_lifecycle=tool_lifecycle,
            invocation_store=invocation_store,
        )

    @property
    def runtime_services(self) -> "RuntimeServices | None":
        return self._execution_runtime.runtime_services

    def set_runtime_services(self, runtime_services: "RuntimeServices | None") -> None:
        self._execution_runtime.set_runtime_services(runtime_services)

    @property
    def tool_lifecycle(self) -> ToolLifecycle | None:
        return self._execution_runtime.tool_lifecycle

    def set_tool_lifecycle(self, tool_lifecycle: ToolLifecycle | None) -> None:
        self._execution_runtime.set_tool_lifecycle(tool_lifecycle)

    @property
    def invocation_store(self) -> "ToolInvocationStore | None":
        return self._execution_runtime.invocation_store

    def set_invocation_store(self, invocation_store: "ToolInvocationStore | None") -> None:
        self._execution_runtime.set_invocation_store(invocation_store)

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools)

    @property
    def tools(self) -> list[Tool]:
        """Return registered tool instances.

        Callers may iterate this list to inject per-turn context. They should
        not mutate returned tools unless they own this registry for a single
        session/agent lane.
        """
        return list(self._tools.values())

    # ------------------------------------------------------------------
    # 注册
    # ------------------------------------------------------------------

    def register(self, tool: Tool) -> None:
        """添加工具。若同名工具已注册则抛出 ValueError。"""
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered")
        self._tools[tool.name] = tool

    # ------------------------------------------------------------------
    # Schema 导出（供 LLM 使用）
    # ------------------------------------------------------------------

    def schemas(self) -> list[dict]:
        """返回所有已注册工具的 OpenAI 格式 Schema 列表。

        该列表直接传递给 LLMProvider.stream(tools=...)。
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    # ------------------------------------------------------------------
    # 分发
    # ------------------------------------------------------------------

    async def execute(self, call: ToolCall) -> ToolResult:
        """将 ToolCall 分发给对应工具并返回其结果。

        若工具名未知，返回 ToolResult(ok=False) 而非抛出异常 ——
        Loop 随后可将错误信息作为工具结果注入到对话中。
        """
        tool = self._tools.get(call.name)
        return await self._execution_runtime.invoke(call, tool, self.tool_names)

    # ------------------------------------------------------------------
    # 循环耦合查询
    # ------------------------------------------------------------------

    def needs_followup(self, call: ToolCall) -> bool:
        """若此次调用的结果必须反馈给 LLM 则返回 True。

        对于未知工具默认返回 True（安全起见：将其视为循环耦合，
        以便错误信息能注入到对话中）。
        """
        tool = self._tools.get(call.name)
        return tool.needs_followup if tool is not None else True
