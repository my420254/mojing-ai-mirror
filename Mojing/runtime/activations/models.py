from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ActivationRequest:
    session_key: str
    tenant_key: str
    activation_kind: str
    task_id: str
    summary: str
    reminder_text: str
    source_session_key: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    expires_at_ms: int | None = None
    dedupe_key: str | None = None
