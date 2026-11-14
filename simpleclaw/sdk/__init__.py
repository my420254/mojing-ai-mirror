"""
【SimpleClaw 智能体运行时 SDK 装配层 (Agent Runtime SDK Assembly Layer)】

================================================================================
【设计背景与架构定位】
在构建工业级智能体平台时,底层的核心原语(如 `ReactLoop`、`ContextBuilder`、`ToolRegistry`、
`SessionIngressQueue`、`RedisTaskQueue`)非常灵活但参数繁琐。
如果让业务研发直接在业务 Controller 里手工拼装这些数十个复杂对象,会导致:
1. 学习门槛极高,业务代码充满样板代码(Boilerplate);
2. 容易漏配关键中间件(如漏配前缀缓存、漏配审计持久化、漏配工具审批风控);
3. 框架内部重构升级时,业务代码处处被破坏。

================================================================================
【SDK 层的四级推进模型】
SimpleClaw SDK 层构建在底层 Harness 原语之上,提供极简、声明式且类型安全的工程体验:
1. 「声明定义 (Definition)」:
   通过 `AgentDefinition` 声明智能体的名称、模型底座、静态法则、挂载工具、挂载技能与子智能体,
   纯声明式,不绑定任何特定会话或租户。
2. 「依赖打包 (Stores Bundle)」:
   通过 `RuntimeStoreBundle` 一站式管理任务队列、审计流水、会话历史、审批流的持久化存储。
3. 「流式构建 (Fluent Builder)」:
   通过 `AgentRuntimeBuilder` 采用构建者模式(`builder.add_agent(...).with_stores(...)`),
   一键组装出全局唯一的 `AgentRuntime` 运行时容器。
4. 「会话进入 (Session Entrypoint)」:
   通过 `runtime.session(tenant_key="...", session_key="...")` 获取 `AgentSession` 句柄,
   业务端仅需调用 `session.submit_user_message("你好")` 即可全自动流转执行!
"""

from simpleclaw.sdk.definition import AgentDefinition
from simpleclaw.sdk.assembler import AgentAssembler, AgentTurnContext, DefaultAgentAssembler
from simpleclaw.sdk.builder import AgentRuntimeBuilder
from simpleclaw.sdk.history import InMemorySessionHistoryStore, SessionHistorySnapshot, SessionHistoryStore
from simpleclaw.sdk.runtime import AgentRuntime
from simpleclaw.sdk.session import AgentSession
from simpleclaw.sdk.stores import RuntimeStoreBundle
from simpleclaw.sdk.turn_executor import DefaultSessionTurnExecutor
from simpleclaw.subagent.dispatch import SubagentDispatchRequest, SubagentDispatcher
from simpleclaw.subagent.definition import SubagentDefinition, SubagentToolPolicy
from simpleclaw.subagent.ephemeral import DefaultEphemeralSubagentRunner
from simpleclaw.subagent.execution import SubagentExecutionAdapter, SubagentExecutionRouter
from simpleclaw.subagent.registry import SubagentRegistry
from simpleclaw.runtime.session_ingress_protocol import SessionIngressReceipt
from simpleclaw.runtime.completion import (
    InMemoryRuntimeCompletionEventStore,
    RuntimeCompletionEvent,
    RuntimeCompletionEventStore,
    RuntimeCompletionRouter,
)
from simpleclaw.runtime.session_turn_result import (
    InMemorySessionTurnResultStore,
    SessionTurnResult,
    SessionTurnResultStore,
)

__all__ = [
    # 核心声明定义与运行时
    "AgentDefinition",
    "AgentAssembler",
    "AgentRuntime",
    "AgentRuntimeBuilder",
    "AgentSession",
    "AgentTurnContext",
    # 默认装配器与轮次执行器
    "DefaultAgentAssembler",
    "DefaultSessionTurnExecutor",
    "DefaultEphemeralSubagentRunner",
    # 内存级测试存储实现
    "InMemorySessionHistoryStore",
    "InMemorySessionTurnResultStore",
    "InMemoryRuntimeCompletionEventStore",
    # 依赖绑定包
    "RuntimeStoreBundle",
    # 运行时完成事件与路由
    "RuntimeCompletionEvent",
    "RuntimeCompletionEventStore",
    "RuntimeCompletionRouter",
    # 会话历史快照与存储契约
    "SessionHistorySnapshot",
    "SessionHistoryStore",
    # 会话准入回执与轮次结果
    "SessionIngressReceipt",
    "SessionTurnResult",
    "SessionTurnResultStore",
    # 子智能体分发与执行体系
    "SubagentDefinition",
    "SubagentDispatcher",
    "SubagentDispatchRequest",
    "SubagentExecutionAdapter",
    "SubagentExecutionRouter",
    "SubagentRegistry",
    "SubagentToolPolicy",
]
