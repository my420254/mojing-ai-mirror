"""Mojing Agent HTTP 接口 Pydantic v2 请求与响应模型定义(''Mojing.api.schemas'')。

遵循接口规范与向后兼容原则：
1. 使用 Pydantic v2 校验入口与会话边界请求体(通过 ''ConfigDict(extra="allow")''
   兼容历史及扩展字段)；
2. 提供统一的结构化错误信封(''code''、''error''、''message''、''trace_id'')。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DeliverySpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    mode: str = Field(default="sse")
    format: str = Field(default="mojing")


class AgentIngressPayload(BaseModel):
    """''POST /agent/ingress'' 统一入口的 Pydantic v2 请求校验模型。"""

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
        """导出包含所有额外扩展字段的完整字典，供下游上下文解析使用。"""
        return self.model_dump(exclude_none=True)


class SessionBoundaryPayload(BaseModel):
    """''POST /agent/sessions/{session_id}/boundary'' 会话边界标记接口的 Pydantic v2 请求模型。"""

    model_config = ConfigDict(extra="allow")

    session_id: str | None = Field(default=None)
    session_key: str | None = Field(default=None)
    tenant_key: str | None = Field(default=None)


def make_error_payload(
    error_message: str,
    *,
    code: str = "BAD_REQUEST",
    trace_id: str | None = None,
) -> dict[str, Any]:
    """构造兼顾旧版兼容字段(''ok''、''error'')的标准化结构化错误响应字典。"""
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
