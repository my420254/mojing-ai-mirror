"""
【AgentRuntime 智能体总运行时容器 (Assembled Agent Runtime Container)】

================================================================================
【设计职责与中枢定位】
`AgentRuntime` 是系统装配完成后的「总指挥中枢 (Master Runtime Hub)」:
1. 「会话生命周期入口」:
   通过 `runtime.session(agent=..., tenant_key=..., session_key=...)` 创建会话操作句柄;
2. 「子智能体执行与路由」:
   - `subagent_dispatcher(agent)`: 负责子智能体任务的派发与排队;
   - `subagent_executor(agent)`: 负责子智能体运行消费与结果路由(支持临时沙箱子智能体 `ephemeral`);
3. 「异步长任务完成事件路由 (RuntimeCompletionRouter)」:
   当后台 Worker 跑完耗时任务(如面部测肤、深度检索报告)后,路由器负责判断当前会话是否处于忙碌状态,
   若处于空闲状态则将完成事件封装为 `SystemActivationRequest` 唤醒会话,通知大模型;
4. 「MCP 集线器生命周期纳管」:
   `start()` 异步启动所有绑定的 Model Context Protocol (MCP) Hub 连接;
   `close()` 优雅关闭所有外部连接与 Socket 管道。
"""

from __future__ import annotations

from collections.abc import Iterable

from Mojing.runtime.completion import (
    RuntimeCompletionActivationTerminalHandler,
    RuntimeCompletionRoutePolicy,
    RuntimeCompletionRouter,
)
from Mojing.runtime.sdk.definition import AgentDefinition
from Mojing.runtime.sdk.session import AgentSession
from Mojing.runtime.sdk.stores import RuntimeStoreBundle
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.session_ingress_queue import SessionIngressQueue
from Mojing.runtime.session_ingress_scheduler import (
    SessionTurnExecutor,
    SessionTurnScheduler,
)
from Mojing.runtime.system_activation import SystemActivationRequest
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.subagent.dispatch import SubagentDispatcher
from Mojing.subagent.ephemeral import DefaultEphemeralSubagentRunner
from Mojing.subagent.execution import (
    SubagentExecutionAdapter,
    SubagentExecutionRouter,
    UnsupportedSubagentExecutionAdapter,
)
from Mojing.subagent.executor import SubagentRunExecutor
from Mojing.subagent.registry import SubagentRegistry


class AgentRuntime:
    """由 AgentDefinition 与基础设施服务组装而成的总运行时容器。"""

    def __init__(
        self,
        *,
        definitions: dict[str, AgentDefinition],
        stores: RuntimeStoreBundle,
        runtime_services: RuntimeServices,
        ingress_queue: SessionIngressQueue,
        subagent_registries: dict[str, SubagentRegistry] | None = None,
        subagent_execution_adapters: dict[str, list[SubagentExecutionAdapter]]
        | None = None,
        turn_executor: SessionTurnExecutor | None = None,
    ) -> None:
        """初始化运行时容器。"""
        self._definitions = definitions
        self._subagent_registries = dict(subagent_registries or {})
        self._subagent_execution_adapters = {
            name: list(adapters)
            for name, adapters in dict(subagent_execution_adapters or {}).items()
        }
        self._stores = stores
        self._runtime_services = runtime_services
        self._ingress_queue = ingress_queue
        # 初始化会话轮次调度器 (SessionTurnScheduler)
        self._scheduler = (
            SessionTurnScheduler(
                ingress_queue,
                turn_executor,
                on_terminal=(
                    RuntimeCompletionActivationTerminalHandler(
                        stores.completion_event_store
                    )
                    if stores.completion_event_store is not None
                    else None
                ),
                result_store=stores.session_turn_result_store,
            )
            if turn_executor is not None
            else None
        )

    @property
    def runtime_services(self) -> RuntimeServices:
        """获取底层任务派发与状态运行时服务。"""
        return self._runtime_services

    @property
    def ingress_queue(self) -> SessionIngressQueue:
        """获取会话入口防并发穿透队列。"""
        return self._ingress_queue

    @property
    def scheduler(self) -> SessionTurnScheduler | None:
        """获取轮次并发调度器。"""
        return self._scheduler

    @property
    def stores(self) -> RuntimeStoreBundle:
        """获取全套存储依赖清单。"""
        return self._stores

    def agent_names(self) -> list[str]:
        """获取当前运行时注册的所有智能体角色名称列表(字母排序)。"""
        return sorted(self._definitions)

    def get_agent(self, name: str) -> AgentDefinition:
        """根据名称获取对应的 AgentDefinition。若不存在抛出 KeyError。"""
        key = str(name or "").strip()
        try:
            return self._definitions[key]
        except KeyError as exc:
            raise KeyError(f"unknown agent definition: {key}") from exc

    def subagent_registry(self, agent: str) -> SubagentRegistry:
        """获取指定智能体挂载的子智能体注册表。"""
        key = str(agent or "").strip()
        if key not in self._definitions:
            raise KeyError(f"unknown agent definition: {key}")
        return self._subagent_registries.get(key, SubagentRegistry())

    def subagent_dispatcher(self, agent: str) -> SubagentDispatcher:
        """构建并获取子智能体任务派发器 (SubagentDispatcher)。"""
        store = self._stores.subagent_run_store
        if store is None:
            raise RuntimeError("subagent run store is not configured")
        return SubagentDispatcher(
            registry=self.subagent_registry(agent),
            store=store,
        )

    def subagent_executor(self, agent: str) -> SubagentRunExecutor:
        """构建并获取子智能体运行消费执行器。

        【多适配器路由模式 (Multi-Adapter Router)】:
        支持派发到:
        - 临时内联轻量沙箱 (DefaultEphemeralSubagentRunner)
        - 自定义远程分布式执行体
        - 未接线模式优雅报错防护 (UnsupportedSubagentExecutionAdapter)
        """
        store = self._stores.subagent_run_store
        history_store = self._stores.session_history_store
        if store is None:
            raise RuntimeError("subagent run store is not configured")
        if history_store is None:
            raise RuntimeError("session history store is not configured")
        key = str(agent or "").strip()
        ephemeral_adapter = DefaultEphemeralSubagentRunner(
            parent_definition=self.get_agent(key),
            registry=self.subagent_registry(key),
            history_store=history_store,
            runtime_services=self._runtime_services,
            invocation_store=self._stores.invocation_store,
            work_item_store=self._stores.work_item_store,
            tool_state_store=self._stores.tool_state_store,
            approval_store=self._stores.tool_approval_store,
        )
        router = SubagentExecutionRouter(
            registry=self.subagent_registry(key),
            adapters=[
                *self._subagent_execution_adapters.get(key, []),
                ephemeral_adapter,
                UnsupportedSubagentExecutionAdapter(
                    kind="persistent",
                    summary="persistent subagent execution is not wired in this runtime",
                ),
                UnsupportedSubagentExecutionAdapter(
                    kind="external",
                    summary="external subagent execution is not wired in this runtime",
                ),
            ],
        )
        return SubagentRunExecutor(store=store, runner=router)

    def completion_router(
        self,
        *,
        policy: RuntimeCompletionRoutePolicy | None = None,
    ) -> RuntimeCompletionRouter:
        """构建异步任务完成事件路由器 (RuntimeCompletionRouter)。"""
        store = self._stores.completion_event_store
        if store is None:
            raise RuntimeError("completion event store is not configured")
        return RuntimeCompletionRouter(
            store=store,
            session_state=_RuntimeSessionStateReader(self),
            activation_sink=_RuntimeSystemActivationSink(self),
            policy=policy,
        )

    def session(
        self,
        *,
        agent: str,
        tenant_key: str,
        session_key: str,
    ) -> AgentSession:
        """获取特定租户与会话的 AgentSession 操作门面句柄。"""
        return AgentSession(
            runtime=self,
            definition=self.get_agent(agent),
            tenant_key=tenant_key,
            session_key=session_key,
        )

    async def start(self) -> None:
        """异步启动所有定义中配置的 MCP (Model Context Protocol) 外部客户端集线器。"""
        for hub in self._iter_mcp_hubs():
            await hub.connect_all()

    async def close(self) -> None:
        """优雅关闭所有外部长连接。"""
        for hub in self._iter_mcp_hubs():
            await hub.close()

    async def submit_task(
        self,
        task: TaskEnvelope,
        *,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> str:
        """直接向分布式运行时投递异步持久化任务信封。"""
        return await self._runtime_services.submit_task(
            task,
            tool_name=tool_name,
            summary=summary,
        )

    async def submit_system_activation(self, request: SystemActivationRequest):
        """派发系统级主动激活唤醒请求。"""
        session = self.session(
            agent=_agent_from_activation(request, self.agent_names()),
            tenant_key=request.tenant_key,
            session_key=request.session_key,
        )
        return await session.submit_system_activation(request)

    def _iter_mcp_hubs(self) -> Iterable:
        """去重遍历当前所有智能体配置中引用的 MCP Hub 对象。"""
        seen: set[int] = set()
        for definition in self._definitions.values():
            hub = definition.mcp_hub
            if hub is None or id(hub) in seen:
                continue
            seen.add(id(hub))
            yield hub


def _agent_from_activation(request: SystemActivationRequest, names: list[str]) -> str:
    """从激活请求载荷中解析智能体名称。若全局只有一个智能体则缺省匹配。"""
    raw = str(
        request.payload_json.get("agent")
        or request.payload_json.get("agent_name")
        or ""
    ).strip()
    if raw:
        return raw
    if len(names) == 1:
        return names[0]
    raise ValueError(
        "system activation must include payload_json.agent when runtime has multiple agents"
    )


class _RuntimeSessionStateReader:
    """辅助适配器: 供完成路由器读取会话是否处于忙碌状态。"""

    def __init__(self, runtime: AgentRuntime) -> None:
        self._runtime = runtime

    async def is_busy(self, session_key: str) -> bool:
        scheduler = self._runtime.scheduler
        if scheduler is None:
            return False
        return await scheduler.is_busy(session_key)


class _RuntimeSystemActivationSink:
    """辅助适配器: 供完成路由器向下游注入系统主动激活事件。"""

    def __init__(self, runtime: AgentRuntime) -> None:
        self._runtime = runtime

    async def enqueue(self, request: SystemActivationRequest) -> str | None:
        session = self._runtime.session(
            agent=_agent_from_activation(request, self._runtime.agent_names()),
            tenant_key=request.tenant_key,
            session_key=request.session_key,
        )
        receipt = await session.submit_system_activation(request, drain=False)
        return getattr(receipt, "ingress_id", None)
