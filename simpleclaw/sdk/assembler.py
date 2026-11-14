"""
【AgentAssembler 智能体轮次动态装配扩展点 (Agent Assembler Protocol)】

================================================================================
【设计背景: 动态装配与静态声明的解耦】
`AgentDefinition` 是静态的全局蓝图,但在真正的企业级业务中:
- 每一个用户提问到来的这一轮(Turn),其环境事实可能千差万别:
  例如 VIP 用户可以使用专属的高级分析工具,普通用户只能用基础工具;
  或者上一轮模型通过 `tool_search` 动态检索出并临时激活了某个偏门工具。
- 这些每轮都在变动的上下文,绝不能污染全局静态定义!

本模块确立了「轮次级装配扩展点」:
1. `AgentTurnContext`: 纯数据载体,记录本轮对话的租户、会话、消息 ID、渠道来源与动态 Metadata;
2. `AgentAssembler`: 面向接口的装配协议,允许应用层自定义如何根据当前轮次动态生成
   `ContextBuilder` 与 `ToolRegistry`;
3. `DefaultAgentAssembler`: 开箱即用的默认实现,自动处理长效记忆拉取、MCP 资源组装、
   工具暴露状态恢复(`load_tool_exposure_state`)与可用性策略计算(`resolve_tool_availability_state`)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, Sequence

from simpleclaw.sdk.assembly import build_context_builder, build_tool_registry
from simpleclaw.tools.catalog import ToolAvailabilityState, ToolExposureState
from simpleclaw.tools.state import DefaultToolAvailabilityPolicy

if TYPE_CHECKING:
    from simpleclaw.context.builder import ContextBuilder
    from simpleclaw.runtime.completion import RuntimeCompletionEventStore
    from simpleclaw.runtime.services import RuntimeServices
    from simpleclaw.runtime.session_ingress_protocol import SessionIngressItem
    from simpleclaw.sdk.definition import AgentDefinition
    from simpleclaw.tools.invocation import ToolInvocationStore
    from simpleclaw.tools.base import Tool
    from simpleclaw.harness.approval import ToolApprovalStore
    from simpleclaw.tools.state import ToolStateStore
    from simpleclaw.tools.registry import ToolRegistry
    from simpleclaw.workitem.store import WorkItemStore


@dataclass(frozen=True, slots=True)
class AgentTurnContext:
    """单轮对话执行时的只读事实上下文容器 (Turn Context Facts)。

    【不可变设计 (frozen=True)】:
    一旦根据用户的消息输入生成,在整轮 ReAct 循环中不可被意外篡改,保障审计基线绝对可靠。

    【属性详解】:
        agent_name (str): 目标智能体名称。
        tenant_key (str): 租户隔离标识。
        session_key (str): 会话隔离标识。
        ingress_id (str): 本次触发入口消息的全局唯一 ID。
        message_type (str): 消息类型("user_message", "system_activation" 等)。
        turn_kind (str): 轮次类型。
        source (str): 发起来源("sdk", "web_chat", "wechat_bot" 等)。
        payload_json (dict[str, Any]): 携带的原始结构化负载。
        metadata (dict[str, Any]): 聚合后的元数据字典。
    """

    agent_name: str
    tenant_key: str
    session_key: str
    ingress_id: str
    message_type: str
    turn_kind: str
    source: str
    payload_json: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_ingress(
        cls,
        item: "SessionIngressItem",
        *,
        definition: "AgentDefinition",
    ) -> "AgentTurnContext":
        """工厂方法: 从入口消息实例与智能体定义中快速构造轮次上下文。"""
        tenant_key = str(item.tenant_key or "")
        payload = dict(item.payload_json or {})
        payload_metadata = payload.get("metadata")
        # 深度合并各层元数据: 智能体定义级元数据 + 消息入参级元数据
        metadata = {
            "agent": definition.name,
            "tenant_key": tenant_key,
            "session_key": item.session_key,
            "ingress_id": item.ingress_id,
            "message_type": item.message_type,
            "turn_kind": item.turn_kind,
            "source": item.source,
            **dict(definition.metadata or {}),
            **(dict(payload_metadata) if isinstance(payload_metadata, dict) else {}),
        }
        return cls(
            agent_name=definition.name,
            tenant_key=tenant_key,
            session_key=item.session_key,
            ingress_id=item.ingress_id,
            message_type=item.message_type,
            turn_kind=item.turn_kind,
            source=item.source,
            payload_json=payload,
            metadata=metadata,
        )


class AgentAssembler(Protocol):
    """为特定智能体装配当轮运行时原语(ContextBuilder 与 ToolRegistry)的协议契约。"""

    async def build_context_builder(
        self,
        definition: "AgentDefinition",
        turn_context: AgentTurnContext,
        *,
        work_item_store: "WorkItemStore | None" = None,
        completion_event_store: "RuntimeCompletionEventStore | None" = None,
    ) -> "ContextBuilder":
        """构建针对本轮对话的 ContextBuilder 实例。"""
        ...

    async def build_tool_registry(
        self,
        definition: "AgentDefinition",
        turn_context: AgentTurnContext,
        *,
        runtime_services: "RuntimeServices | None",
        context_builder: "ContextBuilder | None" = None,
        invocation_store: "ToolInvocationStore | None" = None,
        work_item_store: "WorkItemStore | None" = None,
        tool_state_store: "ToolStateStore | None" = None,
        approval_store: "ToolApprovalStore | None" = None,
    ) -> "ToolRegistry":
        """构建针对本轮对话的 ToolRegistry 工具注册表。"""
        ...


class DefaultAgentAssembler:
    """SDK 默认提供的智能体装配器实现。"""

    async def build_context_builder(
        self,
        definition: "AgentDefinition",
        turn_context: AgentTurnContext,
        *,
        work_item_store: "WorkItemStore | None" = None,
        completion_event_store: "RuntimeCompletionEventStore | None" = None,
    ) -> "ContextBuilder":
        """调用底座 assembly 方法,为本轮装配 ContextBuilder。"""
        return build_context_builder(
            definition,
            tenant_key=turn_context.tenant_key,
            session_key=turn_context.session_key,
            work_item_store=work_item_store,
            completion_event_store=completion_event_store,
        )

    async def build_tool_registry(
        self,
        definition: "AgentDefinition",
        turn_context: AgentTurnContext,
        *,
        runtime_services: "RuntimeServices | None",
        context_builder: "ContextBuilder | None" = None,
        invocation_store: "ToolInvocationStore | None" = None,
        work_item_store: "WorkItemStore | None" = None,
        tool_state_store: "ToolStateStore | None" = None,
        approval_store: "ToolApprovalStore | None" = None,
    ) -> "ToolRegistry":
        """全流程装配工具注册表。

        【执行动作】:
        1. 从 Store 加载上一轮历史固化的工具曝光状态(`ToolExposureState`);
        2. 调用可见性策略(`resolve_tool_availability_state`)计算可用工具列表;
        3. 组装具备工具搜索、权限拦截与审批控制的完整 `ToolRegistry`。
        """
        origin_session_key = _optional_str(turn_context.payload_json.get("origin_session_key"))
        exposure_state = await load_tool_exposure_state(
            definition,
            turn_context,
            tool_state_store=tool_state_store,
        )
        availability_state = await resolve_tool_availability_state(definition, turn_context)
        return build_tool_registry(
            definition,
            runtime_services=runtime_services,
            tenant_key=turn_context.tenant_key,
            session_key=turn_context.session_key,
            context_builder=context_builder,
            origin_session_key=origin_session_key or turn_context.session_key,
            invocation_store=invocation_store,
            work_item_store=work_item_store,
            exposure_state=exposure_state,
            availability_state=availability_state,
            approval_store=approval_store,
        )


def _optional_str(value: object) -> str:
    """安全字符串清洗。"""
    return str(value).strip() if value is not None else ""


async def load_tool_exposure_state(
    definition: "AgentDefinition",
    turn_context: AgentTurnContext,
    *,
    tool_state_store: "ToolStateStore | None",
    state_agent_name: str | None = None,
) -> ToolExposureState:
    """加载本会话当前已暴露的工具集合,并确保静态指定的初始暴露工具始终处于激活状态。"""
    state = None
    if tool_state_store is not None:
        state = await tool_state_store.load_exposure(
            tenant_key=turn_context.tenant_key,
            session_key=turn_context.session_key,
            agent_name=state_agent_name or definition.name,
        )
    if state is None:
        state = ToolExposureState()
    # 强制将定义中的 initial_exposed_tools 暴露出来
    state.expose(*definition.initial_exposed_tools)
    return state


async def resolve_tool_availability_state(
    definition: "AgentDefinition",
    turn_context: AgentTurnContext,
    *,
    tools: "Sequence[Tool] | None" = None,
) -> ToolAvailabilityState:
    """执行工具可用性策略判断,并硬性禁用定义在黑名单 disabled_tools 中的工具。"""
    policy = definition.tool_availability_policy or DefaultToolAvailabilityPolicy()
    state = await policy.resolve(
        turn_context,
        definition.tools if tools is None else tools,
    )
    if not isinstance(state, ToolAvailabilityState):
        raise TypeError("tool availability policy must return ToolAvailabilityState")
    # 叠加硬性禁用黑名单
    state.disable(*definition.disabled_tools)
    return state
