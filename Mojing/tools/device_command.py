"""Device command tool for Mojing hardware control."""

from __future__ import annotations

import json
import logging
from typing import Any

try:
    from loguru import logger
except ImportError:  # pragma: no cover - local fallback for minimal test environments
    class _FallbackLogger:
        _logger = logging.getLogger(__name__)

        def info(self, message: str, *args: Any) -> None:
            self._logger.info(message.format(*args))

        def warning(self, message: str, *args: Any) -> None:
            self._logger.warning(message.format(*args))

    logger = _FallbackLogger()

from simpleclaw.tools.base import Tool, ToolResult


ERROR_CODE_HINTS: dict[int, str] = {
    1_001_009_001: "deviceId 和 deviceCode 至少需要传一个，请检查设备参数",
    1_001_009_002: "不支持的指令，请换用其他指令",
    1_001_000_001: "设备不存在，请确认设备 ID 或编码是否正确",
    1_001_000_004: "设备离线，请告诉用户稍后再试",
    1_001_001_001: "设备服务暂时不可用（MQTT 未连接），请告诉用户稍后再试",
    1_015_002_001: "设备正在拍照中，请告诉用户等约 30 秒再试",
    1_001_001_002: "设备服务暂时不可用（MQTT 发布失败），请告诉用户稍后再试",
}

SUPPORTED_COMMANDS = frozenset(
    {
        "volume_up",
        "volume_down",
        "volume_set",
        "capture_photo",
        "light_color_temp",
        "light_brightness_up",
        "light_brightness_down",
        "light_brightness_set",
        "light_preset_mode",
        "notification",
    }
)


class DeviceCommandTool(Tool):
    """向魔镜设备发送硬件控制指令。"""

    name = "device_command"
    description = (
        "向魔镜设备发送硬件控制指令（音量、灯光、拍照、通知等）。"
        "只提供 command 和可选 params；不要填写设备 ID 或设备编码。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "enum": sorted(SUPPORTED_COMMANDS),
                "description": "指令代码，例如 volume_up、capture_photo、light_brightness_set",
            },
            "params": {
                "type": "object",
                "description": "可选参数；例如 volume_set 的 {'volume': 50}",
            },
        },
        "required": ["command"],
    }
    needs_followup = True
    tool_category = "sync_write"

    def __init__(self, *, api_url: str, timeout_s: float = 10.0) -> None:
        self._api_url = api_url.strip()
        self._timeout_s = max(1.0, float(timeout_s))
        self._device_id: int | None = None
        self._device_code: str | None = None

    def set_context(
        self,
        *,
        device_id: int | str | None = None,
        device_code: str | None = None,
        **_: Any,
    ) -> None:
        self._device_id = _coerce_device_id(device_id)
        dc = str(device_code or "").strip()
        self._device_code = dc or None

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        command = str(params.get("command") or "").strip()
        if not command:
            return ["command is required"]
        if command not in SUPPORTED_COMMANDS:
            return [f"unsupported command: {command}"]
        opt_params = params.get("params")
        if opt_params is not None and not isinstance(opt_params, dict):
            return ["params must be an object when provided"]
        return []

    async def execute(self, command: str = "", params: dict[str, Any] | None = None) -> ToolResult:
        command = str(command or "").strip()
        if not self._device_id and not self._device_code:
            return _failure_result(
                "missing_device",
                "缺少设备信息，没法确认要控制哪台魔镜设备。",
                message_focus="没有拿到设备信息。请自然告诉用户这次没能找到设备，让她稍后再试。",
            )

        body: dict[str, Any] = {"command": command}
        if self._device_id is not None:
            body["deviceId"] = self._device_id
        if self._device_code:
            body["deviceCode"] = self._device_code
        if params:
            body["params"] = params

        logger.info(
            "device_command POST {} command={} deviceId={} deviceCode={!r}",
            self._api_url,
            command,
            body.get("deviceId"),
            body.get("deviceCode"),
        )

        try:
            import httpx
        except ImportError:
            return _failure_result(
                "dependency_missing",
                "设备控制工具缺少 httpx 依赖。",
                message_focus="设备控制工具缺少运行依赖。请告诉用户这次设备指令没有真正发出去。",
            )

        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                response = await client.post(self._api_url, json=body)
        except httpx.TimeoutException:
            return _failure_result(
                "timeout",
                "设备控制服务请求超时。",
                message_focus="设备指令超时了。请告诉用户设备可能没及时响应，可以稍后再试。",
            )
        except httpx.RequestError as exc:
            logger.warning("device_command request failed: {}", exc)
            return _failure_result(
                "request_error",
                "无法连接到设备控制服务。",
                message_focus="这次没连上设备控制服务。请用轻松一点的语气告诉用户稍后再试。",
            )

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            return _failure_result(
                "http_error",
                f"设备控制服务返回 HTTP {exc.response.status_code}。",
                message_focus="设备控制服务返回错误。请告诉用户这次指令没有成功，让她稍后再试。",
            )

        try:
            result = response.json()
        except json.JSONDecodeError:
            return _failure_result(
                "invalid_response",
                "设备控制服务响应不是有效 JSON。",
                message_focus="设备控制服务返回内容异常。请告诉用户这次没有确认执行成功。",
            )

        code = int(result.get("code", -1))
        if code == 0:
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": True,
                        "action": "executed",
                        "command": command,
                        "message_focus": "设备指令已经执行成功。请用自然简短的话告诉用户已经弄好了。",
                    },
                    ensure_ascii=False,
                )
            )

        hint = ERROR_CODE_HINTS.get(code, f"未知错误（code={code}）")
        msg = str(result.get("msg") or "").strip()
        detail = f"{hint}，详情：{msg}" if msg else hint
        return _failure_result(
            "device_error",
            detail,
            code=code,
            message_focus=f"设备指令没有执行成功：{hint}。请用朋友口吻告诉用户，不要暴露技术细节。",
        )


def _coerce_device_id(value: int | str | None) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _failure_result(
    status: str,
    error: str,
    *,
    message_focus: str,
    code: int | None = None,
) -> ToolResult:
    payload: dict[str, Any] = {
        "ok": False,
        "action": "error",
        "status": status,
        "error": error,
        "message_focus": message_focus,
    }
    if code is not None:
        payload["code"] = code
    return ToolResult(content=json.dumps(payload, ensure_ascii=False), ok=False)
