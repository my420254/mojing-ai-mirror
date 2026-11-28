from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class DeliverySpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    mode: str = Field(default="sse")
    format: str = Field(default="mojing")


class AgentIngressPayload(BaseModel):

    model_config = ConfigDict(extra="allow")

    message_type: str = Field(default="user_message")
    source: str | None = Field(default=None)
    prompt_surface: str | None = Field(default=None)
    tenant_key: str | None = Field(default=None)
    tenantKey: str | None = Field(default=None)
    user_id: str | None = Field(default=None)
    userId: str | None = Field(default=None)
    session_id: str | None = Field(default=None)
    session_key: str | None = Field(default=None)
    origin_session_id: str | None = Field(default=None)
    origin_session_key: str | None = Field(default=None)
    device_id: str | None = Field(default=None)
    device_code: str | None = Field(default=None)
    message: str | list[Any] | dict[str, Any] | None = Field(default=None)
    query: str | None = Field(default=None)
    message_id: str | None = Field(default=None)
    media: list[str] | None = Field(default=None)
    delivery: DeliverySpec | dict[str, Any] | None = Field(default=None)
    metadata: dict[str, Any] | None = Field(default=None)
    location: dict[str, Any] | None = Field(default=None)
    report_id: str | None = Field(default=None)
    capture_photo_enabled: bool | None = Field(default=None)

    def to_raw_dict(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class SessionBoundaryPayload(BaseModel):

    model_config = ConfigDict(extra="allow")

    session_id: str | None = Field(default=None)
    session_key: str | None = Field(default=None)
    tenant_key: str | None = Field(default=None)


class AgentFeedbackPayload(BaseModel):

    model_config = ConfigDict(extra="allow")

    trace_id: str = Field(min_length=1)
    session_id: str = Field(default="")
    message_id: str = Field(default="")
    rating: Literal["up", "down"]
    comment: str = Field(default="")
    ab_variants: dict[str, str] | None = Field(default=None)
    user_id: str | None = Field(default=None)


def make_error_payload(
    error_message: str,
    *,
    code: str = "BAD_REQUEST",
    trace_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "code": code,
        "error": error_message,
        "message": error_message,
    }
    if trace_id:
        payload["trace_id"] = trace_id
        payload["request_id"] = trace_id
    return payload
