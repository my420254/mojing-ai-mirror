from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from loguru import logger

from Mojing.tools.base import ToolResult


def _extract_text_content(call_result: Any) -> str:
    parts: list[str] = []
    for block in getattr(call_result, "content", None) or ():
        txt = getattr(block, "text", None)
        if txt is not None:
            parts.append(str(txt))
    if parts:
        return "\n".join(parts)
    data = getattr(call_result, "data", None)
    if data is not None:
        return (
            data
            if isinstance(data, str)
            else json.dumps(data, ensure_ascii=False, default=str)
        )
    return ""


def _parse_ok_flag(text: str, *, is_error: bool) -> bool:
    if is_error:
        return False
    stripped = str(text or "").strip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
            if isinstance(payload, dict) and isinstance(payload.get("ok"), bool):
                return payload["ok"]
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.debug("ExternalMCPHub ok-flag JSON parse skipped: {}", exc)
            return True
    return True


class ExternalMCPHub:

    def __init__(
        self,
        *,
        server: FastMCP | None = None,
        url: str = "",
        asgi_app: Any | None = None,
        timeout_s: float = 5.0,
        headers: dict[str, str] | None = None,
    ) -> None:
        if server is None and not str(url or "").strip():
            raise ValueError("ExternalMCPHub requires either 'server' or 'url'")
        self._server = server
        self._url = str(url or "").strip()
        self._asgi_app = asgi_app
        self._timeout_s = max(0.2, float(timeout_s or 5.0))
        self._headers = dict(headers or {})
        self._client: Client | None = None
        self._connect_lock = asyncio.Lock()

    def _build_client(self) -> Client:
        if self._server is not None:
            return Client(self._server, timeout=self._timeout_s)

        asgi_app = self._asgi_app

        def _client_factory(
            headers: dict[str, str] | None = None,
            timeout: httpx2.Timeout | None = None,
            auth: httpx2.Auth | None = None,
            follow_redirects: bool = True,
            **extra: Any,
        ) -> httpx2.AsyncClient:
            kwargs: dict[str, Any] = {
                **extra,
                "trust_env": False,
                "headers": headers or {},
                "timeout": timeout
                if timeout is not None
                else httpx2.Timeout(self._timeout_s),
                "follow_redirects": follow_redirects,
            }
            if auth is not None:
                kwargs["auth"] = auth
            if asgi_app is not None:
                kwargs["transport"] = httpx2.ASGITransport(app=asgi_app)
            return httpx2.AsyncClient(**kwargs)

        transport = StreamableHttpTransport(
            url=self._url,
            headers=self._headers or None,
            httpx_client_factory=_client_factory,
        )
        return Client(transport, timeout=self._timeout_s, init_timeout=self._timeout_s)

    async def connect_all(self) -> None:
        async with self._connect_lock:
            if self._client is not None:
                return
            client = self._build_client()
            await client.__aenter__()
            self._client = client

    async def close(self) -> None:
        async with self._connect_lock:
            client = self._client
            self._client = None
            if client is not None:
                try:
                    await client.__aexit__(None, None, None)
                except Exception as exc:
                    logger.warning("ExternalMCPHub close failed: {}", exc)

    async def _ensure_client(self) -> Client:
        if self._client is not None:
            return self._client
        await self.connect_all()
        assert self._client is not None
        return self._client

    async def list_tools(self) -> list[Any]:
        client = await self._ensure_client()
        return list(await client.list_tools())

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> ToolResult:
        try:
            client = await self._ensure_client()
            res = await client.call_tool(
                name,
                arguments or {},
                timeout=self._timeout_s,
                raise_on_error=False,
            )
        except Exception as exc:
            logger.warning("ExternalMCPHub call failed tool={} err={}", name, exc)
            err_payload = {
                "ok": False,
                "error": "mcp_call_failed",
                "tool": name,
                "detail": str(exc),
                "next_step": "外部 MCP 数据源暂时不可用，请如实告知用户稍后重试，不要编造结果。",
            }
            return ToolResult(
                ok=False, content=json.dumps(err_payload, ensure_ascii=False)
            )

        text = _extract_text_content(res)
        is_error = bool(getattr(res, "is_error", False))
        ok = _parse_ok_flag(text, is_error=is_error)
        if not ok and not text.strip().startswith("{"):
            text = json.dumps(
                {
                    "ok": False,
                    "error": "mcp_tool_error",
                    "tool": name,
                    "detail": text,
                },
                ensure_ascii=False,
            )
        return ToolResult(ok=ok, content=text)
