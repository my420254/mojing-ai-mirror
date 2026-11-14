"""
【SimpleClaw 声明定义至运行时原语装配映射模块 (Assembly Helpers)】

================================================================================
【核心设计难题: 多租户并发下的状态隔离 (Concurrency & Multi-Tenancy)】
在很多初级 Agent 框架中,工具实例(Tool)是全局单例的。
当用户 A(tenant_A, session_1)与用户 B(tenant_B, session_2)几乎同时发请求时:
如果直接在工具对象上调用 `tool.tenant_key = "tenant_A"`,紧接着另一个协程将其覆写为
`tool.tenant_key = "tenant_B"`,最终用户 A 的工具调用就会使用用户 B 的数据库密钥,
造成毁灭性的跨租户越权漏洞与数据污染!

【SimpleClaw 的优雅解法 (bind_tool_for_context & shallow clone)】:
- `AgentDefinition.tools` 保存的是无状态的基础模板工具实例;
- 每当一个特定会话需要调用工具时,装配器绝不直接污染原始实例,而是调用 `clone_tool_for_context(tool)`
  进行极速浅拷贝(Shallow Copy);
- 客户端长连接、连接池、配置信息在多个浅拷贝之间零开销共享,
  而 `_tenant_key`、`_session_key`、`_context_builder` 动态上下文属性则严格私有于当前请求会话,
  彻底根治并发竞态条件(Race Condition)!
"""

from __future__ import annotations

import copy
import inspect
from typing import TYPE_CHECKING

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.context.providers import MemoryDynamicContextProvider
from simpleclaw.runtime.completion import RuntimeCompletionAttentionProvider
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.subagent.registry import SubagentRegistry
from simpleclaw.tools.base import Tool
from simpleclaw.tools.builtin import ToolSearchTool, register_tool_search, register_work_item_tools
from simpleclaw.tools.registry import ToolRegistry
from simpleclaw.workitem import WorkItemAttentionProvider, WorkItemPromptProvider

from simpleclaw.sdk.definition import AgentDefinition

if TYPE_CHECKING:
    from simpleclaw.harness.approval import ToolApprovalStore
    from simpleclaw.memory.base import Memory
    from simpleclaw.runtime.completion import RuntimeCompletionEventStore
    from simpleclaw.tools.catalog import ToolAvailabilityState, ToolExposureState
    from simpleclaw.tools.invocation import ToolInvocationStore
    from simpleclaw.workitem.store import WorkItemStore


def build_context_builder(
    definition: AgentDefinition,
    *,
    tenant_key: str,
    session_key: str,
    work_item_store: "WorkItemStore | None" = None,
    completion_event_store: "RuntimeCompletionEventStore | None" = None,
) -> ContextBuilder:
    """根据 AgentDefinition 与会话标识组装专属于当前会话的 ContextBuilder。

    【装配管线】:
    1. 收集静态文本片段与静态提供者列表;
    2. 若开启了 WorkItem 治理,注入 WorkItemPromptProvider 与 WorkItemAttentionProvider;
    3. 若开启了后台完成通知,注入 RuntimeCompletionAttentionProvider;
    4. 调用 memory_factory 动态构建该租户该会话的长效记忆提供者;
    5. 若挂载了 MCP Hub,注入 MCP 动态外部资源提供者。
    """
    stable_prompt_providers = list(definition.stable_prompt_providers)
    dynamic_providers = list(definition.dynamic_context_providers)
    attention_providers = list(definition.attention_providers)

    # 1. 注入 WorkItem 治理切片
    effective_work_item_store = _effective_work_item_store(definition, work_item_store)
    if effective_work_item_store is not None:
        stable_prompt_providers.append(WorkItemPromptProvider())
        attention_providers.append(WorkItemAttentionProvider(effective_work_item_store))

    # 2. 注入异步任务完结通知包
    if definition.enable_runtime_completions and completion_event_store is not None:
        attention_providers.append(RuntimeCompletionAttentionProvider(
            store=completion_event_store,
            renderer=definition.runtime_completion_renderer,
        ))

    # 3. 动态延迟构建租户长效记忆
    memory_provider = _build_memory_provider(
        definition,
        tenant_key=tenant_key,
        session_key=session_key,
    )
    if memory_provider is not None:
        dynamic_providers.append(memory_provider)

    # 交付包含租户与泳道隔离的 ContextBuilder 实例
    return ContextBuilder(
        stable_sections=list(definition.stable_sections),
        stable_prompt_providers=stable_prompt_providers,
        dynamic_context_providers=dynamic_providers,
        attention_providers=attention_providers,
        attention_emission_store=definition.attention_emission_store,
        skill_registry=definition.skill_registry,
        include_skill_index=definition.include_skill_index,
        tenant_key=tenant_key,
        cache_lane=definition.effective_cache_lane,
        cache_session_key=session_key,
    )


def build_subagent_registry(definition: AgentDefinition) -> SubagentRegistry:
    """构建智能体的子智能体能力注册表。"""
    return SubagentRegistry(definition.subagents)


def _build_memory_provider(
    definition: AgentDefinition,
    *,
    tenant_key: str,
    session_key: str,
) -> MemoryDynamicContextProvider | None:
    """调用 memory_factory 构建租户级长效记忆提供者。"""
    factory = definition.memory_factory
    if factory is None:
        return None
    memory = _call_memory_factory(
        factory,
        tenant_key=tenant_key,
        session_key=session_key,
        agent_name=definition.name,
        cache_lane=definition.effective_cache_lane,
    )
    if memory is None:
        return None
    return MemoryDynamicContextProvider(
        memory=memory,
        top_k=definition.memory_top_k,
        source=definition.memory_context_source,
    )


def _call_memory_factory(factory, **kwargs) -> "Memory | None":
    """反射兼容调用记忆工厂函数,支持关键字参数与老旧位置参数兼容回退。"""
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(**kwargs)

    params = list(signature.parameters.values())
    if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params):
        return factory(**kwargs)

    accepted = {
        param.name
        for param in params
        if param.kind in {
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        }
    }
    call_kwargs = {key: value for key, value in kwargs.items() if key in accepted}

    missing_required_positionals = [
        param
        for param in params
        if param.kind in {
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        }
        and param.default is inspect.Parameter.empty
        and param.name not in call_kwargs
    ]
    if missing_required_positionals:
        fallback_values = [
            kwargs["tenant_key"],
            kwargs["session_key"],
            kwargs["agent_name"],
            kwargs["cache_lane"],
        ]
        args = fallback_values[:len(missing_required_positionals)]
        return factory(*args, **call_kwargs)

    return factory(**call_kwargs)


def build_tool_registry(
    definition: AgentDefinition,
    *,
    runtime_services: RuntimeServices | None,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
    invocation_store: "ToolInvocationStore | None" = None,
    work_item_store: "WorkItemStore | None" = None,
    exposure_state: "ToolExposureState | None" = None,
    availability_state: "ToolAvailabilityState | None" = None,
    approval_store: "ToolApprovalStore | None" = None,
) -> ToolRegistry:
    """构建绑定了当轮环境上下文与隔离状态的 ToolRegistry。

    【执行步骤】:
    1. 实例化 ToolRegistry 并注入风控策略、审批流与状态机;
    2. 遍历 definition.tools,通过 `bind_tool_for_context` 浅拷贝绑定租户信息并注册;
    3. 注册 MCP 外部工具;
    4. 注册 WorkItem 任务治理内置工具;
    5. 若开启工具延迟搜索,按需动态注册 `tool_search` 工具。
    """
    registry = ToolRegistry(
        runtime_services=runtime_services,
        tool_lifecycle=definition.tool_lifecycle,
        permission_policy=definition.tool_permission_policy,
        approval_store=approval_store,
        invocation_store=definition.invocation_store or invocation_store,
        exposure_state=exposure_state,
        availability_state=availability_state,
    )

    # 1. 注册核心基础工具(使用浅拷贝绑定租户会话上下文)
    for tool in definition.tools:
        if definition.enable_tool_search and isinstance(tool, ToolSearchTool):
            continue
        bound_tool = bind_tool_for_context(
            tool,
            agent_name=definition.name,
            tenant_key=tenant_key,
            session_key=session_key,
            context_builder=context_builder,
            origin_session_key=origin_session_key or session_key,
        )
        registry.register(bound_tool)

    # 3. 注册 WorkItem 治理工具
    effective_work_item_store = _effective_work_item_store(definition, work_item_store)
    if effective_work_item_store is not None:
        register_work_item_tools(registry, effective_work_item_store)
        for tool in registry.tools:
            if getattr(tool, "tool_category", "") == "runtime_governance":
                bind_tool_context(
                    tool,
                    agent_name=definition.name,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    context_builder=context_builder,
                    origin_session_key=origin_session_key or session_key,
                )

    # 4. 注册工具动态检索器 (tool_search)
    if definition.enable_tool_search:
        register_turn_tool_search(
            registry,
            agent_name=definition.name,
            tenant_key=tenant_key,
            session_key=session_key,
            context_builder=context_builder,
            origin_session_key=origin_session_key or session_key,
        )
    return registry


def register_turn_tool_search(
    registry: ToolRegistry,
    *,
    agent_name: str,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
) -> None:
    """动态将 tool_search 工具挂载到当前轮次的注册表中。"""
    exposure_state = registry.exposure_state
    if exposure_state is None or "tool_search" in registry.tool_names:
        return
    eligible = set(registry.eligible_tool_names())
    has_deferred = any(
        descriptor.should_defer and descriptor.name in eligible
        for descriptor in registry.catalog.descriptors()
    )
    if not has_deferred:
        return
    register_tool_search(registry, exposure_state)
    tool = registry.catalog.get("tool_search")
    if tool is not None:
        bind_tool_context(
            tool,
            agent_name=agent_name,
            tenant_key=tenant_key,
            session_key=session_key,
            context_builder=context_builder,
            origin_session_key=origin_session_key or session_key,
        )


def _effective_work_item_store(
    definition: AgentDefinition,
    store: "WorkItemStore | None",
) -> "WorkItemStore | None":
    """获取优先且生效的 WorkItem 存储库。"""
    if definition.work_item_store is not None:
        return definition.work_item_store
    if definition.enable_work_items:
        return store
    return None


def bind_tool_for_context(
    tool: Tool,
    *,
    agent_name: str | None = None,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
) -> Tool:
    """对工具进行浅拷贝克隆,并在浅拷贝上安全绑定租户与会话事实。

    【核心防竞态原则】:
    通过浅拷贝,底层共享的只读配置与长连接不受影响,
    而动态的租户状态变成了单次请求所独占,彻底消除了并发数据竞争!
    """
    bound = clone_tool_for_context(tool)
    bind_tool_context(
        bound,
        agent_name=agent_name,
        tenant_key=tenant_key,
        session_key=session_key,
        context_builder=context_builder,
        origin_session_key=origin_session_key,
    )
    return bound


def clone_tool_for_context(tool: Tool) -> Tool:
    """执行工具实例浅拷贝。优先调用工具自实现的 `clone_for_context`,其次调用标准 `copy.copy`。"""
    cloner = getattr(tool, "clone_for_context", None)
    if callable(cloner):
        cloned = cloner()
    else:
        cloned = copy.copy(tool)
    if cloned is tool:
        raise RuntimeError(f"Tool '{tool.name}' clone_for_context returned the original instance")
    return cloned


def bind_tool_context(
    tool: Tool,
    *,
    agent_name: str | None = None,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
) -> None:
    """将租户与会话事实打在工具实例的内部私有属性上,并触发其 `set_context` 回调方法。"""
    setattr(tool, "_agent_name", agent_name)
    setattr(tool, "_tenant_key", tenant_key)
    setattr(tool, "_session_key", session_key)
    setattr(tool, "_origin_session_key", origin_session_key or session_key)
    if context_builder is not None:
        setattr(tool, "_context_builder", context_builder)

    setter = getattr(tool, "set_context", None)
    if not callable(setter):
        return

    kwargs = {
        "agent_name": agent_name,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": origin_session_key or session_key,
        "context_builder": context_builder,
    }
    try:
        signature = inspect.signature(setter)
        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values()):
            accepted = set(kwargs)
        else:
            accepted = {
                name
                for name in signature.parameters
                if name != "self"
            }
    except (TypeError, ValueError):
        accepted = set(kwargs)
    try:
        setter(**{key: value for key, value in kwargs.items() if key in accepted})
    except TypeError:
        return
