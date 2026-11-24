"""向 Go Backend 推送主动 Agent 消息的异步 HTTP 客户端。"""

from __future__ import annotations

from typing import Any

from Mojing.api.request_link import format_traceparent
from Mojing.delivery.backend.contract import (
    build_backend_message_payload,
    parse_backend_message_response,
)
from Mojing.delivery.models import ProjectionRequest, ProjectionResult


class BackendAgentMessageClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_s: float = 5.0,
        transport: Any | None = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._token = str(token or "").strip()
        self._timeout_s = max(1.0, float(timeout_s or 5.0))
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self._base_url and self._token)

    async def send(self, request: ProjectionRequest) -> ProjectionResult:
        if not self.enabled:
            raise RuntimeError("Backend agent message projection is not configured")

        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError(
                "httpx is required for Backend message projection"
            ) from exc

        client_kwargs: dict[str, Any] = {
            "timeout": self._timeout_s,
            "trust_env": False,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        if request.trace_id:
            headers["X-Trace-Id"] = request.trace_id
            tp = format_traceparent(request.trace_id)
            if tp:
                headers["traceparent"] = tp
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.post(
                f"{self._base_url}/internal/agent/chat-messages",
                headers=headers,
                json=build_backend_message_payload(request),
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError("Backend returned invalid JSON") from exc
        return parse_backend_message_response(payload)
