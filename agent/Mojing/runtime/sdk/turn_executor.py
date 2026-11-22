"""
【DefaultSessionTurnExecutor 默认会话轮次执行器 (Default Session Turn Executor)】

================================================================================
【设计职责与轮次生命周期编排】
`DefaultSessionTurnExecutor` 是整个 SDK 消费入口消息、驱动单轮 ReAct 对话的核心业务流水线:
1. 「路由定位智能体」:
   从 `SessionIngressItem` 的负载中解析出目标智能体名称(`agent_name`),在多智能体实例中精准路由。
2. 「历史重放与状态恢复」:
   从 `SessionHistoryStore` 加载本会话的历史消息滑动窗口(`SessionHistorySnapshot`),
   恢复 `history_offset` 与历史消息序列。
3. 「上下文与工具动态装配」:
   调用 `AgentAssembler` 结合本轮状态(`AgentTurnContext`),动态生成包含最新用户画像、
   记忆与可用工具列表的 `ContextBuilder` 与 `ToolRegistry`。
4. 「驱动 ReAct 循环」:
   实例化 `ReactLoop` 并调用 `loop.run()` 消费执行,捕获所有事件流与潜在错误。
5. 「历史增量追加与状态固化」:
   通过 `loop.messages_since_absolute(before_abs)` 精确计算出本轮新增的消息增量(Delta),
   追加落盘至 `SessionHistoryStore`,并同步持久化工具动态暴露状态(`ToolExposureState`)。
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping

from Mojing.runtime.sdk.assembler import (
    AgentAssembler,
    AgentTurnContext,
    DefaultAgentAssembler,
)
from Mojing.runtime.sdk.definition import AgentDefinition
from Mojing.runtime.sdk.stores import RuntimeStoreBundle
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.session_ingress_protocol import SessionIngressItem
from Mojing.runtime.session_loop import (
    ErrorEvent,
)
from Mojing.runtime.session_loop import MojingSessionLoop as ReactLoop
from Mojing.runtime.session_turn_result import SessionTurnResult


class DefaultSessionTurnExecutor:
    """业务中立的默认会话轮次执行器。"""

    def __init__(
        self,
        *,
        definitions: Mapping[str, AgentDefinition],
        stores: RuntimeStoreBundle,
        runtime_services: RuntimeServices,
        assembler: AgentAssembler | None = None,
    ) -> None:
        """初始化轮次执行器。

        【参数】:
            definitions (Mapping[str, AgentDefinition]): 可用智能体定义映射字典。
            stores (RuntimeStoreBundle): 全套存储依赖包。
            runtime_services (RuntimeServices): 运行时基础服务。
            assembler (AgentAssembler | None): 智能体动态装配器(默认 DefaultAgentAssembler)。
        """
        self._definitions = dict(definitions)
        self._stores = stores
        self._runtime_services = runtime_services
        self._assembler = assembler or DefaultAgentAssembler()

    async def __call__(self, item: SessionIngressItem) -> SessionTurnResult:
        """执行单轮对话的主调度入口。

        【全流程步骤详解】:
        1. 识别目标 AgentDefinition 并构造轻量不可变的 AgentTurnContext;
        2. 从 SessionHistoryStore 读取历史滑动窗口快照;
        3. 构建针对本轮的 ContextBuilder 与 ToolRegistry;
        4. 组装 ReactLoop,注入历史消息与滑窗偏移量;
        5. 运行 loop.run(),消费事件流并捕获错误;
        6. 落盘工具动态曝光状态;
        7. 抽取本轮新增的消息增量(message_delta),追加写入历史存储;
        8. 返回带有 delivered 或 failed 终态的 SessionTurnResult。
        """
        definition = self._resolve_definition(item)
        tenant_key = str(item.tenant_key or "")
        session_key = item.session_key
        turn_context = AgentTurnContext.from_ingress(item, definition=definition)
        history_store = self._stores.session_history_store
        if history_store is None:
            raise RuntimeError("session history store is not configured")

        # 1. 加载历史消息快照
        snapshot = await history_store.load_messages(
            tenant_key=tenant_key,
            session_key=session_key,
        )

        # 2. 动态装配上下文构建器
        context_builder = await self._assembler.build_context_builder(
            definition,
            work_item_store=self._stores.work_item_store,
            completion_event_store=self._stores.completion_event_store,
            turn_context=turn_context,
        )

        # 3. 动态装配工具注册表
        tool_registry = await _build_turn_tool_registry(
            self._assembler,
            definition,
            turn_context,
            runtime_services=self._runtime_services,
            context_builder=context_builder,
            invocation_store=self._stores.invocation_store,
            work_item_store=self._stores.work_item_store,
            tool_state_store=self._stores.tool_state_store,
            approval_store=self._stores.tool_approval_store,
        )

        # 4. 组装 ReAct 核心循环
        loop = ReactLoop(
            llm=definition.llm,
            tool_registry=tool_registry,
            max_iterations=definition.max_iterations,
            context_builder=context_builder,
            compressor=definition.compressor,
        )
        loop.messages = list(snapshot.messages)
        loop.history_offset = snapshot.history_offset
        loop.consolidated_from = snapshot.consolidated_from
        before_abs = (
            loop.absolute_message_count
        )  # 记录开始前的绝对消息序号,便于精准切分增量

        # 5. 提取用户输入并驱动推理
        user_input = _input_from_item(item)
        error: str | None = None
        async for event in loop.run(
            user_input,
            query=_optional_str(item.payload_json.get("query")) or user_input,
            media=_string_list(item.payload_json.get("media")),
            model_media=_string_list(item.payload_json.get("model_media")) or None,
            persist_user_input=True,
            context_metadata=dict(turn_context.metadata),
        ):
            if isinstance(event, ErrorEvent):
                error = event.message

        # 6. 持久化工具动态暴露状态
        if (
            self._stores.tool_state_store is not None
            and tool_registry.exposure_state is not None
        ):
            await self._stores.tool_state_store.save_exposure(
                tenant_key=tenant_key,
                session_key=session_key,
                agent_name=definition.name,
                state=tool_registry.exposure_state,
            )

        # 7. 提取本轮增量消息并追加到持久化历史表
        new_messages = loop.messages_since_absolute(before_abs)
        await history_store.append_messages(
            tenant_key=tenant_key,
            session_key=session_key,
            messages=new_messages,
            start_seq=before_abs,
            history_offset=loop.history_offset,
        )

        # 8. 构造并返回终态
        if error:
            return SessionTurnResult(
                ingress_id=item.ingress_id,
                status="failed",
                message_delta=new_messages,
                error=error,
            )
        return SessionTurnResult(
            ingress_id=item.ingress_id,
            status="delivered",
            message_delta=new_messages,
        )

    def _resolve_definition(self, item: SessionIngressItem) -> AgentDefinition:
        """从入口消息中解析并获取对应的 AgentDefinition。若系统只定义了一个 Agent 则自动缺省匹配。"""
        raw = str(
            item.payload_json.get("agent") or item.payload_json.get("agent_name") or ""
        ).strip()
        if raw:
            try:
                return self._definitions[raw]
            except KeyError as exc:
                raise KeyError(f"unknown agent definition: {raw}") from exc
        if len(self._definitions) == 1:
            return next(iter(self._definitions.values()))
        raise ValueError(
            "session ingress payload must include agent when runtime has multiple agents"
        )


def _input_from_item(item: SessionIngressItem) -> str:
    """多级降级抽取用户自然语言输入文本。"""
    payload = item.payload_json or {}
    for key in ("content", "message", "text", "prompt", "reminder_text"):
        value = _optional_str(payload.get(key))
        if value:
            return value
    return str(item.summary or "").strip()


def _optional_str(value: object) -> str:
    """安全字符串清洗。"""
    return str(value).strip() if value is not None else ""


def _string_list(value: object) -> list[str]:
    """将松散的入参统一清洗为字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item or "").strip()]
    return []


async def _build_turn_tool_registry(
    assembler: AgentAssembler,
    definition: AgentDefinition,
    turn_context: AgentTurnContext,
    **kwargs,
):
    """反射检查装配器方法签名,保证向后兼容老版本自定义适配器。"""
    method = assembler.build_tool_registry
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return await method(definition, turn_context, **kwargs)

    # 仅传递目标方法支持的形参,防止引发 unexpected keyword argument 异常
    if any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in signature.parameters.values()
    ):
        accepted = kwargs
    else:
        accepted = {
            key: value for key, value in kwargs.items() if key in signature.parameters
        }
    return await method(definition, turn_context, **accepted)
