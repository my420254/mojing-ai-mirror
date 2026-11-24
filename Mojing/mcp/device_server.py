"""对外暴露魔镜硬件设备控制与状态查询工具的 FastMCP 服务端。

架构原则（对标标准业务 MCP 分层）：
- MCP 层作为 Go 业务网关（/internal/agent/device-commands、/internal/agent/device-status）的薄适配层，
  不绕过 Go 网关直连 MQTT，保留属主鉴权、指令审计落库、幂等去重与超时状态机；
- 服务端与工具名采用小写蛇形带服务前缀（''mojing_device_control_mcp''、
  ''mojing_device_command''、''mojing_device_status''）；
- 租户与设备归属校验仍由调用方运行时通过 InjectedToolArg 在服务端注入，不向 LLM 暴露任意 device_id；
- 传输层强制 ''trust_env=False''（直连国内/本机网关），严格 Fail-Closed 返回结构化 JSON。
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

import httpx
from fastmcp import FastMCP
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from Mojing.config import (
    make_backend_agent_projection_token,
    make_device_command_timeout_s,
    make_device_command_url,
    make_device_status_timeout_s,
    make_device_status_url,
)


class DeviceCommandMCPInput(BaseModel):
    """通过 Go 网关向魔镜硬件下发控制指令的 MCP 输入模型。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    device_id: str = Field(..., min_length=1, max_length=128)
    command: str = Field(..., min_length=1, max_length=64)
    command_id: str = Field(..., min_length=1, max_length=128)
    params: dict[str, Any] = Field(default_factory=dict)
    session_key: str = Field(default="", max_length=256)
    origin_session_key: str = Field(default="", max_length=256)
    origin_channel: str = Field(default="app", max_length=32)
    trace_id: str = Field(default="", max_length=128)


class DeviceStatusMCPInput(BaseModel):
    """通过 Go 网关只读查询魔镜硬件最新状态的 MCP 输入模型。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    device_id: str = Field(default="", max_length=128)
    device_code: str = Field(default="", max_length=128)
    field: str = Field(default="", max_length=64)


def _fail_envelope(error_kind: str, message: str, *, code: str = "MCP_DEVICE_ERROR") -> str:
    return json.dumps(
        {
            "ok": False,
            "code": code,
            "error_kind": error_kind,
            "message": message,
        },
        ensure_ascii=False,
    )


def create_device_control_server(
    *,
    command_api_url: str | None = None,
    status_api_url: str | None = None,
    token: str | None = None,
    command_timeout_s: float | None = None,
    status_timeout_s: float | None = None,
) -> FastMCP:
    """创建暴露魔镜设备控制与状态查询的 FastMCP 服务端实例。"""
    cmd_url = (command_api_url or make_device_command_url()).strip()
    st_url = (status_api_url or make_device_status_url()).strip()
    auth_token = (
        token.strip() if token is not None else make_backend_agent_projection_token()
    )
    cmd_timeout = max(1.0, float(command_timeout_s or make_device_command_timeout_s()))
    st_timeout = max(1.0, float(status_timeout_s or make_device_status_timeout_s()))
    headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else None

    mcp = FastMCP(
        name="mojing_device_control_mcp",
        instructions=(
            "Mojing hardware mirror MCP server proxying authenticated device control "
            "and read-only device status queries through the Go business gateway."
        ),
        strict_input_validation=True,
    )

    @mcp.tool(
        name="mojing_device_command",
        annotations={
            "title": "Mojing Device Command",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
    async def mojing_device_command(
        device_id: str,
        command: str,
        command_id: str,
        params: dict[str, Any] | None = None,
        session_key: str = "",
        origin_session_key: str = "",
        origin_channel: str = "app",
        trace_id: str = "",
    ) -> str:
        """通过 Go 网关向绑定魔镜下发 MQTT 控制指令并等待硬件 ACK。"""
        if not cmd_url:
            return _fail_envelope(
                "unconfigured",
                "设备控制网关地址未配置。",
                code="DEVICE_COMMAND_UNCONFIGURED",
            )
        parsed = DeviceCommandMCPInput(
            device_id=device_id,
            command=command,
            command_id=command_id,
            params=dict(params or {}),
            session_key=session_key,
            origin_session_key=origin_session_key or session_key,
            origin_channel=origin_channel or "app",
            trace_id=trace_id,
        )
        body: dict[str, Any] = {
            "device_id": parsed.device_id,
            "command_id": parsed.command_id,
            "command": parsed.command,
            "params": parsed.params,
            "session_key": parsed.session_key,
            "origin_session_key": parsed.origin_session_key,
            "origin_channel": parsed.origin_channel,
        }
        req_headers = dict(headers or {})
        if parsed.trace_id:
            body["trace_id"] = parsed.trace_id
            req_headers["X-Trace-Id"] = parsed.trace_id
        try:
            async with httpx.AsyncClient(
                timeout=cmd_timeout, trust_env=False
            ) as client:
                res = await client.post(cmd_url, json=body, headers=req_headers or None)
                if res.status_code >= 500:
                    return _fail_envelope(
                        "http_error",
                        f"设备控制网关返回 HTTP {res.status_code}。",
                        code=f"HTTP_{res.status_code}",
                    )
                try:
                    payload = res.json()
                except ValueError:
                    return _fail_envelope(
                        "invalid_response",
                        f"设备控制网关返回非 JSON（HTTP {res.status_code}）。",
                    )
                if isinstance(payload, dict):
                    return json.dumps(payload, ensure_ascii=False)
                return _fail_envelope("invalid_response", "设备控制网关响应格式异常。")
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            logger.warning("mojing_device_command connect failed: {}", exc)
            return _fail_envelope(
                "connect_error",
                f"无法连接到设备控制网关：{exc}",
                code="DEVICE_CONNECT_ERROR",
            )
        except httpx.TimeoutException as exc:
            logger.warning("mojing_device_command timeout: {}", exc)
            return _fail_envelope(
                "timeout",
                f"设备控制请求超时，指令可能已发出：{exc}",
                code="WRITE_TOOL_TIMEOUT_NO_RETRY",
            )
        except httpx.RequestError as exc:
            logger.warning("mojing_device_command request error: {}", exc)
            return _fail_envelope(
                "connection_lost",
                f"设备控制连接中断：{exc}",
                code="WRITE_TOOL_TIMEOUT_NO_RETRY",
            )

    @mcp.tool(
        name="mojing_device_status",
        annotations={
            "title": "Mojing Device Status",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
    async def mojing_device_status(
        device_id: str = "",
        device_code: str = "",
        field: str = "",
    ) -> str:
        """通过 Go 网关只读查询绑定魔镜的电量、在线态、亮度、色温与音量状态。"""
        if not st_url:
            return _fail_envelope(
                "unconfigured",
                "设备状态查询网关地址未配置。",
                code="DEVICE_STATUS_UNCONFIGURED",
            )
        parsed = DeviceStatusMCPInput(
            device_id=device_id, device_code=device_code, field=field
        )
        if not parsed.device_id and not parsed.device_code:
            return _fail_envelope(
                "missing_device", "缺少 device_id 或 device_code。", code="MISSING_DEVICE"
            )
        body: dict[str, Any] = {}
        if parsed.device_id:
            body["deviceId"] = parsed.device_id
        if parsed.device_code:
            body["deviceCode"] = parsed.device_code
        if parsed.field:
            body["field"] = parsed.field
        try:
            async with httpx.AsyncClient(
                timeout=st_timeout, trust_env=False
            ) as client:
                res = await client.post(st_url, json=body, headers=headers)
                res.raise_for_status()
                payload = res.json()
                if isinstance(payload, dict):
                    return json.dumps(payload, ensure_ascii=False)
                return _fail_envelope("invalid_response", "设备状态网关响应格式异常。")
        except (
            httpx.TimeoutException,
            httpx.RequestError,
            httpx.HTTPStatusError,
            ValueError,
        ) as exc:
            logger.warning("mojing_device_status failed: {}", exc)
            return _fail_envelope(
                "device_unreachable",
                f"查询魔镜设备状态失败：{exc}",
                code="DEVICE_STATUS_UNREACHABLE",
            )

    return mcp


def create_device_control_http_app(
    *,
    path: str = "/mcp",
    command_api_url: str | None = None,
    status_api_url: str | None = None,
    token: str | None = None,
) -> Any:
    """返回可挂载到 ASGI 服务器的无状态 Streamable HTTP MCP 应用。"""
    mcp = create_device_control_server(
        command_api_url=command_api_url,
        status_api_url=status_api_url,
        token=token,
    )
    return mcp.http_app(path=path, stateless_http=True)


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Mojing device control FastMCP server")
    parser.add_argument(
        "--transport",
        choices=("streamable-http", "stdio"),
        default="streamable-http",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8016)
    parser.add_argument("--path", default="/mcp")
    args = parser.parse_args()

    async def _run() -> None:
        mcp = create_device_control_server()
        if args.transport == "stdio":
            await mcp.run_async(transport="stdio")
        else:
            await mcp.run_async(
                transport="streamable-http",
                host=args.host,
                port=args.port,
                path=args.path,
                stateless_http=True,
            )

    asyncio.run(_run())


if __name__ == "__main__":
    _cli()
