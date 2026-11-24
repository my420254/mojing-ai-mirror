"""子智能体运行时治理核心协议模型。

本模块不负责实际执行子智能体，而是定义框架层将一次子智能体运行视作“受治理运行时事件”
所需记录的契约要素：为何触发、归属哪个租户与父会话、权限作用域及产出了何种持久化产物。
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from Mojing.runtime.session_ingress_protocol import SessionIngressDeliveryPolicy
from Mojing.runtime.task_protocol import make_trace_id
from Mojing.runtime.timing import now_ms

SubagentRunMode = Literal["chat", "handoff", "background", "dream"]
SubagentRunStatus = Literal[
    "candidate",
    "admitted",
    "running",
    "completed",
    "failed",
    "skipped",
    "cancelled",
    "superseded",
]
SubagentRunOwnerType = Literal[
    "runtime_task",
    "memory_ledger",
    "dream_job",
    "system_activation",
    "session_ingress",
    "manual",
    "external",
]
SubagentPermission = Literal[
    "read_memory",
    "read_memory_ledger",
    "read_runtime_task",
    "read_tool_invocation",
    "read_document_version",
    "read_session_messages",
    "write_artifact",
    "validate_artifact",
    "apply_memory",
    "apply_document",
    "notify_user",
    "call_business_tool",
]
SubagentArtifactStatus = Literal["draft", "validated", "applied", "rejected", "expired"]


def make_subagent_run_id() -> str:
    return f"subrun_{uuid.uuid4().hex}"


def make_subagent_artifact_id() -> str:
    return f"subart_{uuid.uuid4().hex}"


def subagent_run_scope_key(
    *,
    tenant_key: str,
    subagent_name: str,
    session_key: str | None = None,
    owner_type: str | None = None,
    owner_id: str | None = None,
) -> str:
    """生成用于去重校验与按作用域串行互斥锁控制的稳定 ''scope_key''。"""

    tenant = str(tenant_key or "").strip() or "__default__"
    agent = str(subagent_name or "").strip() or "__subagent__"
    session = str(session_key or "").strip() or "__global__"
    owner = f"{str(owner_type or '').strip()}:{str(owner_id or '').strip()}".strip(":")
    owner = owner or "__unowned__"
    return f"subagent:{tenant}:{session}:{agent}:{owner}"


@dataclass(slots=True)
class SubagentRunRequest:
    """经规范化、受运行时统一治理调度的子智能体运行请求对象。"""

    tenant_key: str
    session_key: str
    subagent_name: str
    objective: str
    run_mode: SubagentRunMode = "handoff"
    owner_type: SubagentRunOwnerType = "manual"
    owner_id: str | None = None
    trace_id: str = field(default_factory=make_trace_id)
    run_id: str = field(default_factory=make_subagent_run_id)
    status: SubagentRunStatus = "candidate"
    input_refs: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    permission_profile: list[SubagentPermission] = field(default_factory=list)
    expected_artifacts: list[str] = field(default_factory=list)
    delivery_policy: SessionIngressDeliveryPolicy = "best_effort"
    dedupe_key: str | None = None
    created_at_ms: int = field(default_factory=now_ms)

    @property
    def scope_key(self) -> str:
        return subagent_run_scope_key(
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            subagent_name=self.subagent_name,
            owner_type=self.owner_type,
            owner_id=self.owner_id,
        )

    @property
    def effective_dedupe_key(self) -> str:
        if self.dedupe_key:
            return self.dedupe_key
        cursor = self.input_refs.get("cursor") or self.input_refs.get("input_cursor")
        source = cursor or self.owner_id or self.objective
        return f"{self.scope_key}:{self.run_mode}:{source}"

    def allows(self, permission: SubagentPermission) -> bool:
        return permission in set(self.permission_profile)

    def admitted(self) -> SubagentRunRequest:
        return self.with_status("admitted")

    def with_status(self, status: SubagentRunStatus) -> SubagentRunRequest:
        return replace(self, status=status)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SubagentArtifact:
    """由受治理子智能体单次运行产生的可持久化结构化输出产物(Artifact)。"""

    run_id: str
    artifact_type: str
    content: str
    owner_type: SubagentRunOwnerType = "manual"
    owner_id: str | None = None
    key: str | None = None
    status: SubagentArtifactStatus = "draft"
    metadata: dict[str, Any] = field(default_factory=dict)
    source_refs: dict[str, Any] = field(default_factory=dict)
    artifact_id: str = field(default_factory=make_subagent_artifact_id)
    created_at_ms: int = field(default_factory=now_ms)
    updated_at_ms: int = field(default_factory=now_ms)

    def with_status(self, status: SubagentArtifactStatus) -> SubagentArtifact:
        return replace(self, status=status, updated_at_ms=now_ms())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SubagentRunResult:
    """受治理子智能体运行的统一返回结果信封。

    对话交互型子智能体可以仅填充面向用户的 ''reply_text''；后台无头子智能体则应
    优先通过结构化 ''artifacts'' 与元信息交付结果，而非直接拼接对客文本。
    """

    run_id: str
    status: SubagentRunStatus
    summary: str = ""
    reply_text: str = ""
    artifacts: list[SubagentArtifact] = field(default_factory=list)
    read_refs: dict[str, Any] = field(default_factory=dict)
    write_refs: dict[str, Any] = field(default_factory=dict)
    tool_invocations: list[dict[str, Any]] = field(default_factory=list)
    side_effects: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    completed_at_ms: int = field(default_factory=now_ms)

    @property
    def ok(self) -> bool:
        return self.status in {"completed", "skipped"}

    @classmethod
    def completed(
        cls,
        run_id: str,
        *,
        summary: str = "",
        reply_text: str = "",
        artifacts: list[SubagentArtifact] | None = None,
        read_refs: dict[str, Any] | None = None,
        write_refs: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SubagentRunResult:
        return cls(
            run_id=run_id,
            status="completed",
            summary=summary,
            reply_text=reply_text,
            artifacts=list(artifacts or []),
            read_refs=dict(read_refs or {}),
            write_refs=dict(write_refs or {}),
            metadata=dict(metadata or {}),
        )

    @classmethod
    def skipped(cls, run_id: str, *, summary: str = "") -> SubagentRunResult:
        return cls(run_id=run_id, status="skipped", summary=summary)

    @classmethod
    def failed(cls, run_id: str, error: str, *, summary: str = "") -> SubagentRunResult:
        return cls(
            run_id=run_id,
            status="failed",
            summary=summary or error,
            last_error=error,
        )

    @classmethod
    def cancelled(cls, run_id: str, *, summary: str = "") -> SubagentRunResult:
        return cls(run_id=run_id, status="cancelled", summary=summary)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
