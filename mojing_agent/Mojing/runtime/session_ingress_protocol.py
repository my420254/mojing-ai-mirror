from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from Mojing.runtime.timing import now_ms as _now_ms

SessionIngressMessageType = Literal["user_message", "system_activation"]

SessionIngressPriority = Literal["high", "low"]

SessionIngressTurnKind = Literal["user_turn", "system_turn"]

SessionIngressDeliveryPolicy = Literal["must_run", "best_effort"]

SessionIngressPreemptPolicy = Literal[
    "keep",
    "drop_if_session_busy",
    "drop_if_user_arrives",
    "drop_if_session_busy_or_user_arrives",
]

SessionIngressStatus = Literal[
    "queued",
    "dispatching",
    "delivered",
    "dropped",
    "superseded",
    "expired",
    "failed",
]

SessionIngressDispatchStatus = Literal["delivered", "dropped"]


def make_ingress_id() -> str:
    from Mojing.infra.uuid_utils import new_uuid7_hex

    return new_uuid7_hex()


@dataclass(slots=True)
class SessionIngressItem:

    session_key: str
    message_type: SessionIngressMessageType
    payload_json: dict[str, Any]
    tenant_key: str | None = None
    priority: SessionIngressPriority = "high"
    turn_kind: SessionIngressTurnKind = "user_turn"
    delivery_policy: SessionIngressDeliveryPolicy = "must_run"
    preempt_policy: SessionIngressPreemptPolicy = "keep"
    source: str = "unknown"
    dedupe_key: str | None = None
    expires_at_ms: int | None = None
    status: SessionIngressStatus = "queued"
    summary: str | None = None
    error: str | None = None
    ingress_id: str = field(default_factory=make_ingress_id)
    created_at_ms: int = field(default_factory=_now_ms)
    updated_at_ms: int = field(default_factory=_now_ms)

    @classmethod
    def user_message(
        cls,
        *,
        session_key: str,
        tenant_key: str | None,
        content: str,
        source: str = "app",
        payload_json: dict[str, Any] | None = None,
    ) -> SessionIngressItem:
        payload = {"content": content}
        if payload_json:
            payload.update(payload_json)
        return cls(
            session_key=session_key,
            tenant_key=tenant_key,
            message_type="user_message",
            priority="high",
            turn_kind="user_turn",
            delivery_policy="must_run",
            preempt_policy="keep",
            source=source,
            payload_json=payload,
        )

    @classmethod
    def system_activation(
        cls,
        *,
        session_key: str,
        tenant_key: str | None,
        payload_json: dict[str, Any],
        source: str,
        priority: SessionIngressPriority = "low",
        delivery_policy: SessionIngressDeliveryPolicy = "best_effort",
        preempt_policy: SessionIngressPreemptPolicy = "drop_if_session_busy_or_user_arrives",
        dedupe_key: str | None = None,
        expires_at_ms: int | None = None,
        summary: str | None = None,
    ) -> SessionIngressItem:
        return cls(
            session_key=session_key,
            tenant_key=tenant_key,
            message_type="system_activation",
            priority=priority,
            turn_kind="system_turn",
            delivery_policy=delivery_policy,
            preempt_policy=preempt_policy,
            source=source,
            payload_json=dict(payload_json or {}),
            dedupe_key=dedupe_key,
            expires_at_ms=expires_at_ms,
            summary=summary,
        )

    def is_terminal(self) -> bool:
        return self.status in {
            "delivered",
            "dropped",
            "superseded",
            "expired",
            "failed",
        }

    def is_expired(self, now_ms: int | None = None) -> bool:
        if self.expires_at_ms is None:
            return False
        current = _now_ms() if now_ms is None else now_ms
        return current >= self.expires_at_ms

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SessionIngressDispatchResult:

    status: SessionIngressDispatchStatus
    summary: str | None = None

    @classmethod
    def delivered(cls, summary: str | None = None) -> SessionIngressDispatchResult:
        return cls(status="delivered", summary=summary)

    @classmethod
    def dropped(cls, summary: str | None = None) -> SessionIngressDispatchResult:
        return cls(status="dropped", summary=summary)


@dataclass(slots=True)
class SessionIngressReceipt:

    ingress_id: str
    session_key: str
    status: SessionIngressStatus
    message_type: SessionIngressMessageType
    turn_kind: SessionIngressTurnKind
    source: str = "unknown"
    summary: str | None = None
    error: str | None = None
    created_at_ms: int = 0
    updated_at_ms: int = 0

    @classmethod
    def from_item(cls, item: SessionIngressItem) -> SessionIngressReceipt:
        return cls(
            ingress_id=item.ingress_id,
            session_key=item.session_key,
            status=item.status,
            message_type=item.message_type,
            turn_kind=item.turn_kind,
            source=item.source,
            summary=item.summary,
            error=item.error,
            created_at_ms=item.created_at_ms,
            updated_at_ms=item.updated_at_ms,
        )
