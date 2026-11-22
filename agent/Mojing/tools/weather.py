"""内联实时天气查询工具。"""

from __future__ import annotations

import json
from contextvars import ContextVar, Token
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, field_validator

from Mojing.services.weather import VolcengineWeatherSearchService
from Mojing.tools.base import Tool, ToolResult

AUTHORIZED_LOCATION_PLACEHOLDER = "current_location"
_LOCATION_PLACEHOLDERS = frozenset(
    {
        "current_location",
        "[已脱敏坐标]",
        "当前定位",
        "当前位置",
        "本地定位",
        "我的位置",
        "当前城市",
    }
)
_CURRENT_AUTHORIZED_LOCATION: ContextVar[dict[str, Any] | None] = ContextVar(
    "mojing_current_authorized_location", default=None
)


def set_turn_authorized_location(
    location: dict[str, Any] | None,
) -> Token[dict[str, Any] | None]:
    """为当前异步请求回合绑定用户授权的位置上下文，供工具在本地安全回填真实定位。"""
    return _CURRENT_AUTHORIZED_LOCATION.set(location)


def reset_turn_authorized_location(token: Token[dict[str, Any] | None]) -> None:
    """在当前请求回合结束时恢复定位 ContextVar，避免跨请求串扰。"""
    _CURRENT_AUTHORIZED_LOCATION.reset(token)


def resolve_weather_location_arg(
    location: str,
    authorized_location: dict[str, Any] | None = None,
) -> str:
    """将模型传入的隐私安全定位占位符在本地解析为真实城市名或经纬度坐标。"""
    raw = str(location or "").strip()
    if raw.lower() not in _LOCATION_PLACEHOLDERS and "[已脱敏坐标]" not in raw:
        return raw
    loc = (
        authorized_location
        if authorized_location is not None
        else _CURRENT_AUTHORIZED_LOCATION.get()
    )
    if not isinstance(loc, dict):
        return raw
    parts = [
        str(loc.get(k) or "").strip()
        for k in ("province", "city", "district")
        if str(loc.get(k) or "").strip()
    ]
    admin_name = "".join(dict.fromkeys(parts))
    if admin_name:
        return admin_name
    lat = loc.get("latitude")
    lon = loc.get("longitude")
    if lat is not None and lon is not None:
        try:
            return f"{float(lat):.4f},{float(lon):.4f}"
        except (TypeError, ValueError) as exc:
            logger.debug("weather coordinate format skipped lat={} lon={}: {}", lat, lon, exc)
    return raw


class QueryWeatherArgs(BaseModel):
    location: str = Field(
        ...,
        description=(
            "城市/区县/地区名，或系统注入的定位占位符“current_location”。"
            "只能填写当前用户原文明确提供的地点、USER.md 中已记录的用户所在地，"
            "或系统注入的已授权位置/“current_location”；未知时不要调用本工具，先询问用户所在城市。"
            "不要从示例、当前时间时区或常见城市中选择地点。"
        ),
    )
    focus: Literal["general", "outing", "skincare"] = Field(
        default="general",
        description="general=普通天气；outing=出门/出去玩；skincare=防晒/保湿/护肤影响。",
    )
    time_scope: Literal["today", "tomorrow", "next_days"] = Field(
        default="today",
        description="today=今天/当前；tomorrow=明天；next_days=未来几天。",
    )

    @field_validator("location", mode="before")
    @classmethod
    def _clean_location(cls, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("location is required")
        return text

    @field_validator("focus", "time_scope", mode="before")
    @classmethod
    def _clean_lower(cls, value: Any) -> str:
        return str(value or "").strip().lower() or "general"


class QueryWeatherTool(Tool):
    """以极简的大模型参数暴露面查询国内指定地区当前实时天气与护肤环境指数。"""

    name = "query_weather"
    description = (
        "查询用户所在地区的实时天气和基础预报。"
        "用于用户明确问天气、出门/出去玩安排、紫外线、防晒、天气对护肤的影响时。"
        "调用前先确认当前用户原文、USER.md 或系统注入的已授权位置是否已经表明查询地点；"
        "不知道用户所在地时，先询问用户所在城市，不要猜测或使用默认城市。"
    )
    args_schema = QueryWeatherArgs
    needs_followup = True
    tool_category = "sync_read"
    read_only = True
    cacheable = True
    risk_level = "low"

    def __init__(
        self,
        *,
        api_url: str = "",
        api_key: str = "",
        timeout_s: float = 3.0,
        transport: Any | None = None,
        weather_service: VolcengineWeatherSearchService | None = None,
        mcp_hub: Any | None = None,
    ) -> None:
        self._mcp_hub = mcp_hub
        self._weather_service = weather_service or VolcengineWeatherSearchService(
            api_url=api_url,
            api_key=api_key,
            timeout_s=timeout_s,
            transport=transport,
        )

    async def execute(
        self, location: str = "", focus: str = "general", time_scope: str = "today"
    ) -> ToolResult:
        resolved_location = resolve_weather_location_arg(location)
        if self._mcp_hub is not None:
            return await self._mcp_hub.call_tool(
                "mojing_weather_query",
                {"location": resolved_location, "focus": focus, "time_scope": time_scope},
            )
        payload = await self._weather_service.query(
            location=resolved_location,
            focus=focus,
            time_scope=time_scope,
        )
        return ToolResult(
            content=json.dumps(payload, ensure_ascii=False, default=str),
            ok=bool(payload.get("ok")),
        )
