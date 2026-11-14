"""Inline weather query tool."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.services.weather import VolcengineWeatherSearchService


class QueryWeatherArgs(BaseModel):
    location: str = Field(
        ...,
        description=(
            "城市/区县/地区名。只能填写当前用户原文明确提供的地点、"
            "USER.md 中已记录的用户所在地，或系统注入的已授权位置；未知时不要调用本工具，先询问用户所在城市。"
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
    """Query current domestic weather with a tiny model-facing surface."""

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
    ) -> None:
        self._weather_service = weather_service or VolcengineWeatherSearchService(
            api_url=api_url,
            api_key=api_key,
            timeout_s=timeout_s,
            transport=transport,
        )

    async def execute(self, location: str = "", focus: str = "general", time_scope: str = "today") -> ToolResult:
        payload = await self._weather_service.query(
            location=location,
            focus=focus,
            time_scope=time_scope,
        )
        return ToolResult(
            content=json.dumps(payload, ensure_ascii=False, default=str),
            ok=bool(payload.get("ok")),
        )
