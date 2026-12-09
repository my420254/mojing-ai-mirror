from __future__ import annotations

import json
import re
from contextvars import ContextVar, Token
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, field_validator

from Mojing.services.weather import QWeatherService, _clean_city_label
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult

AUTHORIZED_LOCATION_PLACEHOLDER = "current"
_LOCATION_PLACEHOLDERS = frozenset(
    {
        "current",
        "current_location",
        "[已脱敏坐标]",
        "当前定位",
        "当前位置",
        "本地定位",
        "我的位置",
        "我所在地",
        "所在地",
        "当前城市",
    }
)
_CURRENT_AUTHORIZED_LOCATION: ContextVar[dict[str, Any] | None] = ContextVar(
    "mojing_current_authorized_location", default=None
)
_CURRENT_TURN_USER_MESSAGE: ContextVar[str | None] = ContextVar(
    "mojing_current_turn_user_message", default=None
)


def set_turn_authorized_location(
    location: dict[str, Any] | None,
) -> Token[dict[str, Any] | None]:
    return _CURRENT_AUTHORIZED_LOCATION.set(location)


def reset_turn_authorized_location(token: Token[dict[str, Any] | None]) -> None:
    _CURRENT_AUTHORIZED_LOCATION.reset(token)


def set_turn_user_message(message: str | None) -> Token[str | None]:
    return _CURRENT_TURN_USER_MESSAGE.set(message)


def reset_turn_user_message(token: Token[str | None]) -> None:
    _CURRENT_TURN_USER_MESSAGE.reset(token)


def resolve_weather_location_arg(
    location: str,
    authorized_location: dict[str, Any] | None = None,
) -> str:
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
        description="用户明确点名的城市/区县名，或（仅当上下文已有【用户授权的位置】时）传“current”；严禁猜测城市。",
    )
    focus: Literal["general", "outing", "skincare"] = Field(
        default="general",
        description="general=普通；outing=出行；skincare=护肤防护。",
    )
    time_scope: Literal["today", "tomorrow", "next_days"] = Field(
        default="today",
        description="today=今天；tomorrow=明天；next_days=未来几天。",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")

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

    name = "query_weather"
    description = (
        "查询国内指定地区实时天气与预报。"
        "仅当用户明确点名城市或上下文已有【用户授权的位置】时调用；否则直接温和询问城市。"
    )
    args_schema = QueryWeatherArgs
    needs_followup = True
    tool_category = "sync_read"
    read_only = True
    cacheable = False
    risk_level = "low"

    def __init__(
        self,
        *,
        timeout_s: float = 4.0,
        transport: Any | None = None,
        weather_service: QWeatherService | None = None,
    ) -> None:
        self._weather_service = weather_service or QWeatherService(
            timeout_s=timeout_s,
            transport=transport,
        )

    async def execute(
        self,
        location: str = "",
        focus: str = "general",
        time_scope: str = "today",
        tenant_key: str = "",
        **_: Any,
    ) -> ToolResult:
        raw_loc = str(location or "").strip()
        resolved_location = resolve_weather_location_arg(raw_loc)
        auth_loc = _CURRENT_AUTHORIZED_LOCATION.get()
        turn_msg = _CURRENT_TURN_USER_MESSAGE.get()
        # 提取最细粒度行政区划名（如 "广东省深圳市" -> "深圳"），防止合法省市全称被误拦截
        loc_parts = [p for p in re.split(r"[省市自治区特别行政区县,\s]+", resolved_location) if p]
        loc_stem = (loc_parts[-1] if loc_parts else resolved_location).strip()
        guessed_city_without_mention = (
            auth_loc is None
            and isinstance(turn_msg, str)
            and bool(turn_msg.strip())
            and bool(loc_stem)
            and loc_stem.lower() not in turn_msg.lower()
        )
        if (
            not raw_loc
            or guessed_city_without_mention
            or (
                (raw_loc.lower() in _LOCATION_PLACEHOLDERS or "[已脱敏坐标]" in raw_loc)
                and resolved_location == raw_loc
            )
        ):
            return ToolResult(
                content=json.dumps(
                    {
                        "ok": False,
                        "action": "need_location",
                        "reason": "no_authorized_location",
                        "message_focus": "状态：缺少城市名与定位授权，需先询问用户目标城市。",
                    },
                    ensure_ascii=False,
                ),
                ok=False,
            )
        payload = await self._weather_service.query(
            location=resolved_location,
            focus=focus,
            time_scope=time_scope,
        )
        redis_cli = getattr(self._weather_service, "_redis", None)
        clean_t = str(tenant_key or "").strip()
        if payload.get("ok") and clean_t and redis_cli is not None and hasattr(redis_cli, "set"):
            city_to_save = _clean_city_label(payload.get("location_query") or resolved_location)
            if city_to_save:
                try:
                    await redis_cli.set(
                        f"mojing:weather_last_city:v1:{clean_t}",
                        city_to_save,
                        ex=7 * 86400,
                    )
                except Exception as exc:
                    logger.debug("QueryWeatherTool save last_city skipped: {}", exc)
        return ToolResult(
            content=json.dumps(payload, ensure_ascii=False, default=str),
            ok=bool(payload.get("ok")),
        )
