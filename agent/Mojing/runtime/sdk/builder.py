"""
【AgentRuntimeBuilder 运行时组装构建者 (Agent Runtime Fluent Builder)】

================================================================================
【设计模式: 流式建造者模式 (Fluent Builder Pattern)】
在构建复杂的大型 Agent 系统时,组件之间的依赖错综复杂:
`AgentRuntime` 需要 `SessionIngressQueue`、`SessionTurnScheduler`、`RuntimeServices`、
`SubagentRegistry`、`SessionTurnExecutor` 等十几个关键服务。

`AgentRuntimeBuilder` 提供了链式调用的构建者模式:
```python
runtime = (
    AgentRuntimeBuilder()
    .add_agent(advisor_definition)
    .add_agent(researcher_definition)
    .with_task_queue(redis_queue)
    .with_stores(persistent_stores)
    .build()
)
```
【自愈与兜底策略 (Self-Healing Fallbacks)】:
在调用 `build()` 时,若研发人员未显式配置某个 Store(如未配置 `tool_approval_store` 或 `work_item_store`),
构建器会自动从 `fallback_stores = RuntimeStoreBundle.in_memory()` 借用轻量内存实现自动补齐,
确保即使在单测或极简场景下也不会因缺漏依赖而抛出空指针异常!
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from Mojing.runtime.sdk.assembly import build_subagent_registry
from Mojing.runtime.sdk.definition import AgentDefinition
from Mojing.runtime.sdk.runtime import AgentRuntime
from Mojing.runtime.sdk.stores import RuntimeStoreBundle
from Mojing.runtime.sdk.turn_executor import DefaultSessionTurnExecutor
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.session_ingress_queue import SessionIngressQueue
from Mojing.runtime.session_ingress_scheduler import SessionTurnExecutor

if TYPE_CHECKING:
    from Mojing.harness.approval import ToolApprovalStore
    from Mojing.runtime.completion import RuntimeCompletionEventStore
    from Mojing.runtime.sdk.assembler import AgentAssembler
    from Mojing.runtime.sdk.history import SessionHistoryStore
    from Mojing.runtime.task_queue import InMemoryTaskQueue, RedisTaskQueue
    from Mojing.runtime.task_state import RuntimeTaskStore
    from Mojing.subagent.execution import SubagentExecutionAdapter
    from Mojing.subagent.store import SubagentRunStore
    from Mojing.tools.invocation import ToolInvocationStore
    from Mojing.tools.state import ToolStateStore
    from Mojing.workitem.store import WorkItemStore


class AgentRuntimeBuilder:
    """AgentRuntime 建造者,收集声明定义与基础设施并组装运行时容器。"""

    def __init__(self) -> None:
        self._definitions: dict[str, AgentDefinition] = {}
        self._stores: RuntimeStoreBundle | None = None
        self._runtime_services: RuntimeServices | None = None
        self._turn_executor: SessionTurnExecutor | None = None
        self._agent_assembler: AgentAssembler | None = None
        self._subagent_execution_adapters: dict[
            str, list[SubagentExecutionAdapter]
        ] = {}

    def add_agent(self, definition: AgentDefinition) -> AgentRuntimeBuilder:
        """注册一个智能体角色声明定义。若名称重复抛出 ValueError。"""
        if definition.name in self._definitions:
            raise ValueError(f"duplicate agent definition: {definition.name}")
        self._definitions[definition.name] = definition
        return self

    def with_stores(self, stores: RuntimeStoreBundle) -> AgentRuntimeBuilder:
        """批量注入整套存储与队列依赖包。"""
        self._stores = stores
        return self

    def with_task_queue(
        self,
        task_queue: InMemoryTaskQueue | RedisTaskQueue,
        *,
        task_state_store: RuntimeTaskStore | None = None,
        action_usage_store: object | None = None,
    ) -> AgentRuntimeBuilder:
        """注入异步持久化任务队列(如 Redis 队列)与状态存储。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(
            current,
            task_queue=task_queue,
            task_state_store=task_state_store
            if task_state_store is not None
            else current.task_state_store,
            action_usage_store=action_usage_store
            if action_usage_store is not None
            else current.action_usage_store,
        )
        return self

    def with_runtime_services(self, services: RuntimeServices) -> AgentRuntimeBuilder:
        """注入底层运行时服务集合。"""
        self._runtime_services = services
        return self

    def with_invocation_store(
        self, store: ToolInvocationStore | None
    ) -> AgentRuntimeBuilder:
        """注入工具调用审计流水存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, invocation_store=store)
        return self

    def with_work_item_store(self, store: WorkItemStore | None) -> AgentRuntimeBuilder:
        """注入 WorkItem 任务治理存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, work_item_store=store)
        return self

    def with_session_history_store(
        self, store: SessionHistoryStore | None
    ) -> AgentRuntimeBuilder:
        """注入多轮对话历史存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, session_history_store=store)
        return self

    def with_subagent_run_store(
        self, store: SubagentRunStore | None
    ) -> AgentRuntimeBuilder:
        """注入子智能体运行状态记录存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, subagent_run_store=store)
        return self

    def with_completion_event_store(
        self,
        store: RuntimeCompletionEventStore | None,
    ) -> AgentRuntimeBuilder:
        """注入异步长任务完成事件存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, completion_event_store=store)
        return self

    def with_tool_state_store(
        self, store: ToolStateStore | None
    ) -> AgentRuntimeBuilder:
        """注入工具暴露状态(ToolExposureState)存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, tool_state_store=store)
        return self

    def with_tool_approval_store(
        self, store: ToolApprovalStore | None
    ) -> AgentRuntimeBuilder:
        """注入人机协同工具审批流存储库。"""
        current = self._stores or RuntimeStoreBundle.in_memory()
        self._stores = replace(current, tool_approval_store=store)
        return self

    def with_turn_executor(self, executor: SessionTurnExecutor) -> AgentRuntimeBuilder:
        """自定义整轮对话执行器(替换默认的 DefaultSessionTurnExecutor)。"""
        self._turn_executor = executor
        return self

    def with_agent_assembler(self, assembler: AgentAssembler) -> AgentRuntimeBuilder:
        """自定义每轮智能体动态装配器(决定 ContextBuilder 与 ToolRegistry 如何根据本轮状态生成)。"""
        self._agent_assembler = assembler
        return self

    def with_subagent_execution_adapter(
        self,
        agent: str,
        adapter: SubagentExecutionAdapter,
    ) -> AgentRuntimeBuilder:
        """为特定智能体注册子智能体专属执行适配器。"""
        key = str(agent or "").strip()
        if not key:
            raise ValueError("agent is required for subagent execution adapter")
        self._subagent_execution_adapters.setdefault(key, []).append(adapter)
        return self

    def build(self) -> AgentRuntime:
        """执行最终构件组装,产出全局唯一的 AgentRuntime 运行时容器。

        【执行动作】:
        1. 检查至少添加了一个 AgentDefinition;
        2. 补齐缺失的 Store 依赖(使用内存版保底兜底);
        3. 构造或复用 RuntimeServices;
        4. 实例化会话入口防穿透队列 `SessionIngressQueue`;
        5. 为每个智能体构建专属的子智能体能力注册表 `SubagentRegistry`;
        6. 装配统一轮次执行器与调度器。
        """
        if not self._definitions:
            raise ValueError(
                "AgentRuntimeBuilder requires at least one AgentDefinition"
            )

        stores = self._stores or RuntimeStoreBundle.in_memory()
        runtime_services = self._runtime_services or RuntimeServices(
            task_queue=stores.task_queue,
            task_state_store=stores.task_state_store,
            action_usage_store=stores.action_usage_store,
        )

        # 依赖自愈补齐机制: 任何未显式配置的 Store 自动从 in_memory 借用
        fallback_stores = RuntimeStoreBundle.in_memory()
        session_ingress_store = (
            stores.session_ingress_store or fallback_stores.session_ingress_store
        )
        if session_ingress_store is None:
            raise RuntimeError("session ingress store is not configured")
        session_history_store = (
            stores.session_history_store or fallback_stores.session_history_store
        )
        session_turn_result_store = (
            stores.session_turn_result_store
            or fallback_stores.session_turn_result_store
        )
        completion_event_store = (
            stores.completion_event_store or fallback_stores.completion_event_store
        )
        subagent_run_store = (
            stores.subagent_run_store or fallback_stores.subagent_run_store
        )
        tool_state_store = stores.tool_state_store or fallback_stores.tool_state_store
        tool_approval_store = (
            stores.tool_approval_store or fallback_stores.tool_approval_store
        )
        work_item_store = stores.work_item_store or fallback_stores.work_item_store

        stores = replace(
            stores,
            session_ingress_store=session_ingress_store,
            session_history_store=session_history_store,
            session_turn_result_store=session_turn_result_store,
            completion_event_store=completion_event_store,
            subagent_run_store=subagent_run_store,
            tool_state_store=tool_state_store,
            tool_approval_store=tool_approval_store,
            work_item_store=work_item_store,
        )

        # 构造轮次执行器
        turn_executor = self._turn_executor or DefaultSessionTurnExecutor(
            definitions=self._definitions,
            stores=stores,
            runtime_services=runtime_services,
            assembler=self._agent_assembler,
        )

        # 批量为每个 Agent 生成其子智能体能力清单
        subagent_registries = {
            name: build_subagent_registry(definition)
            for name, definition in self._definitions.items()
        }

        # 最终交付完整的 AgentRuntime 实例
        return AgentRuntime(
            definitions=dict(self._definitions),
            stores=stores,
            runtime_services=runtime_services,
            ingress_queue=SessionIngressQueue(session_ingress_store),
            subagent_registries=subagent_registries,
            subagent_execution_adapters=self._subagent_execution_adapters,
            turn_executor=turn_executor,
        )
