"""子智能体任务派发边界协议。

``Dispatch`` 位于“调用方请求使用某项子智能体能力”与“运行时生成一条受治理的
``SubagentRunRequest`` 记录”之间的边界；本模块不负责实际执行子智能体，执行权始终
归属于 ``SubagentRunExecutor`` 或具体业务应用处理器。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from Mojing.runtime.session_ingress_protocol import SessionIngressDeliveryPolicy
from Mojing.runtime.task_protocol import make_trace_id
from Mojing.runtime.timing import now_ms as _now_ms
from Mojing.subagent.definition import SubagentDefinition
from Mojing.subagent.registry import SubagentRegistry
from Mojing.subagent.runtime import (
    SubagentRunMode,
    SubagentRunOwnerType,
    SubagentRunRequest,
)
from Mojing.subagent.store import SubagentRunStore


@dataclass(slots=True)
class SubagentDispatchRequest:
    """面向调用方的子智能体能力启用请求载体。"""

    tenant_key: str
    parent_session_key: str
    subagent_name: str
    objective: str
    target_session_key: str | None = None
    run_mode: SubagentRunMode | None = None
    owner_type: SubagentRunOwnerType = "manual"
    owner_id: str | None = None
    source: str = "unknown"
    input_refs: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    delivery_policy: SessionIngressDeliveryPolicy | None = None
    dedupe_key: str | None = None
    trace_id: str = field(default_factory=make_trace_id)
    created_at_ms: int = field(default_factory=_now_ms)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SubagentDispatcher:
    """将各类派发请求标准化转换为受运行时治理的子智能体运行单（SubagentRunRequest）。"""

    def __init__(
        self,
        *,
        registry: SubagentRegistry,
        store: SubagentRunStore,
    ) -> None:
        self._registry = registry
        self._store = store

    async def dispatch(
        self,
        request: SubagentDispatchRequest,
        *,
        admit: bool = True,
    ) -> SubagentRunRequest:
        definition = self._registry.require(request.subagent_name)
        run = build_subagent_run_request(request, definition)
        if admit:
            run = run.admitted()
        await self._store.save_run(run)
        return run


def build_subagent_run_request(
    request: SubagentDispatchRequest,
    definition: SubagentDefinition,
) -> SubagentRunRequest:
    """为单次受治理的子智能体运行构建结构化运行时追踪事实。"""

    target_session_key = _resolve_target_session_key(request, definition)
    run_mode = request.run_mode or definition.default_run_mode
    delivery_policy = request.delivery_policy or _default_delivery_policy(definition, run_mode)

    input_refs = {
        "parent_session_key": request.parent_session_key,
        "context_policy": definition.context_policy,
        "result_contract": definition.result_contract,
        **dict(request.input_refs or {}),
    }
    payload = {
        "dispatch_source": request.source,
        "subagent_kind": definition.kind,
        "context_policy": definition.context_policy,
        "result_contract": definition.result_contract,
        "definition": definition.to_descriptor(),
        **dict(request.payload or {}),
    }

    return SubagentRunRequest(
        tenant_key=request.tenant_key,
        session_key=target_session_key,
        subagent_name=definition.name,
        objective=request.objective,
        run_mode=run_mode,
        owner_type=request.owner_type,
        owner_id=request.owner_id,
        trace_id=request.trace_id,
        input_refs=input_refs,
        payload=payload,
        permission_profile=list(definition.permission_profile),
        expected_artifacts=_expected_artifacts(definition),
        delivery_policy=delivery_policy,
        dedupe_key=request.dedupe_key,
    )


def _resolve_target_session_key(
    request: SubagentDispatchRequest,
    definition: SubagentDefinition,
) -> str:
    if request.target_session_key:
        return request.target_session_key
    if definition.kind == "persistent":
        session_key = definition.session_key_for(request.tenant_key)
        if session_key:
            return session_key
    return request.parent_session_key


def _default_delivery_policy(
    definition: SubagentDefinition,
    run_mode: SubagentRunMode,
) -> SessionIngressDeliveryPolicy:
    if definition.kind == "ephemeral" or run_mode == "background":
        return "best_effort"
    return "must_run"


def _expected_artifacts(definition: SubagentDefinition) -> list[str]:
    if definition.result_contract == "artifact_summary":
        return ["summary"]
    if definition.result_contract == "attention_packet":
        return ["attention_packet"]
    if definition.result_contract == "system_activation":
        return ["system_activation"]
    return []

