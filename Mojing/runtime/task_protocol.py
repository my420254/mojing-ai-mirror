from __future__ import annotations

import json
import socket
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from Mojing.runtime.timing import now_ms as _now_ms

BaseTaskStream = Literal["background", "dead-letter"]
BACKGROUND_STREAM: BaseTaskStream = "background"
DEAD_LETTER_STREAM: BaseTaskStream = "dead-letter"
TaskStream = str

TaskStatus = Literal["succeeded", "failed", "noop", "wait_external"]

RuntimeTaskStatus = Literal[
    "queued",
    "running",
    "wait_external",
    "succeeded",
    "failed",
    "cancelled",
]


def make_trace_id() -> str:
    from Mojing.runtime.snowflake import next_uuidv7_trace_id

    return next_uuidv7_trace_id()


def make_consumer_name(role: str) -> str:
    return f"{role}:{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


@dataclass(slots=True)
class TaskEnvelope:

    task_type: str
    payload: dict[str, Any]
    stream: TaskStream
    tenant_key: str | None = None
    session_key: str | None = None
    scope_key: str | None = None
    trace_id: str = field(default_factory=make_trace_id)
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    attempt: int = 0
    max_attempts: int = 3
    created_at_ms: int = field(default_factory=_now_ms)
    service_role: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TaskEnvelope:
        return cls(
            task_type=str(d["task_type"]),
            payload=dict(d.get("payload") or {}),
            stream=str(d["stream"]),
            tenant_key=d.get("tenant_key"),
            session_key=d.get("session_key"),
            scope_key=d.get("scope_key"),
            trace_id=str(d.get("trace_id") or make_trace_id()),
            task_id=str(d.get("task_id") or uuid.uuid4().hex),
            attempt=int(d.get("attempt") or 0),
            max_attempts=int(d.get("max_attempts") or 3),
            created_at_ms=int(d.get("created_at_ms") or _now_ms()),
            service_role=d.get("service_role"),
        )

    @classmethod
    def from_json(cls, s: str) -> TaskEnvelope:
        return cls.from_dict(json.loads(s))


@dataclass(slots=True)
class RuntimeEvidence:

    evidence_type: str
    task_id: str | None = None
    trace_id: str | None = None
    tenant_key: str | None = None
    session_key: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    summary: str | None = None
    payload: dict[str, Any] | None = None
    evidence_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at_ms: int = field(default_factory=_now_ms)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RuntimeTaskRecord:

    task_id: str
    task_type: str
    status: RuntimeTaskStatus
    tenant_key: str | None = None
    session_key: str | None = None
    trace_id: str | None = None
    tool_name: str | None = None
    queue_message_id: str | None = (
        None
    )
    external_job_id: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    summary: str | None = None
    error: str | None = None
    attempt: int = 1
    max_attempts: int = 3
    claimed_by: str | None = None
    input_json: dict[str, Any] | None = None
    output_json: dict[str, Any] | None = None
    created_at_ms: int = field(default_factory=_now_ms)
    updated_at_ms: int = field(default_factory=_now_ms)

    @classmethod
    def from_envelope(
        cls,
        task: TaskEnvelope,
        *,
        status: RuntimeTaskStatus = "queued",
        tool_name: str | None = None,
        queue_message_id: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord:
        now = _now_ms()
        return cls(
            task_id=task.task_id,
            task_type=task.task_type,
            status=status,
            tenant_key=task.tenant_key,
            session_key=task.session_key,
            trace_id=task.trace_id,
            tool_name=tool_name,
            queue_message_id=queue_message_id,
            summary=summary,
            attempt=int(task.attempt or 1),
            max_attempts=int(task.max_attempts or 3),
            claimed_by=None,
            input_json=dict(task.payload or {}),
            created_at_ms=task.created_at_ms or now,
            updated_at_ms=now,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TaskExecutionResult:

    status: TaskStatus
    summary: str | None = None
    error: str | None = None
    details: dict[str, Any] | None = None
    evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None

    @classmethod
    def succeeded(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status="succeeded", summary=summary, details=details, evidence=evidence
        )

    @classmethod
    def noop(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(status="noop", summary=summary, details=details, evidence=evidence)

    @classmethod
    def triggered(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status="wait_external", summary=summary, details=details, evidence=evidence
        )

    @classmethod
    def wait_external(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status="wait_external", summary=summary, details=details, evidence=evidence
        )

    @classmethod
    def waiting_external(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status="wait_external",
            summary=summary,
            details=details,
            evidence=evidence,
        )

    @classmethod
    def failed(
        cls,
        error: str,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status="failed",
            summary=summary,
            error=error,
            details=details,
            evidence=evidence,
        )
