"""主动消息跨端投递所需的核心业务领域模型与投影枚举定义。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ProjectionRequest:
    user_id: str
    session_id: str
    content: str
    idempotency_key: str
    source_type: str = "system_activation"
    source_id: str | None = None
    trace_id: str | None = None
    card: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    session_id: str
    message_id: str
    message_seq: int
    created: bool
    raw_response: dict[str, Any]
