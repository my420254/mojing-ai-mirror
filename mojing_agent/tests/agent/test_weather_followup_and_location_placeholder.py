"""Tests for live location resolution (`current`), Open-Meteo 7-day forecast cache reuse, and 3-tier weather routing."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.turn_orchestrator import route_main_turn  # noqa: E402
from Mojing.context.providers import AuthorizedLocationContextProvider  # noqa: E402
from Mojing.context.types import ContextBuildContext  # noqa: E402
from Mojing.llm.messages import AssistantMessage, UserMessage  # noqa: E402
from Mojing.runtime.session_loop import MojingSessionLoop  # noqa: E402
from Mojing.services import weather as weather_mod  # noqa: E402
from Mojing.tools.weather import (  # noqa: E402
    AUTHORIZED_LOCATION_PLACEHOLDER,
    QueryWeatherTool,
    reset_turn_authorized_location,
    resolve_weather_location_arg,
    set_turn_authorized_location,
)


class _DummyWeatherService:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def query(self, **kwargs):
        self.calls.append(dict(kwargs))
        return {"ok": True, "location": kwargs.get("location", "")}


class TestWeatherFollowupAndLocationPlaceholder(unittest.IsolatedAsyncioTestCase):
    async def test_query_weather_tool_resolves_placeholder_via_contextvar_and_resets_cleanly(self) -> None:
        svc = _DummyWeatherService()
        tool = QueryWeatherTool(weather_service=svc)
        self.assertFalse(tool.cacheable)
        self.assertEqual(AUTHORIZED_LOCATION_PLACEHOLDER, "current")

        token = set_turn_authorized_location({"latitude": 41.67718, "longitude": 123.4631})
        try:
            await tool.execute(location="current", time_scope="next_days")
            await tool.execute(location="我所在地", time_scope="today")
            await tool.execute(location="当前定位", time_scope="tomorrow")
            await tool.execute(location="北京", time_scope="today")
        finally:
            reset_turn_authorized_location(token)

        self.assertEqual(
            [call["location"] for call in svc.calls],
            ["41.6772,123.4631", "41.6772,123.4631", "41.6772,123.4631", "北京"],
        )

        # Outside any bound turn, ContextVar must be empty (no cross-turn bleed)
        self.assertEqual(resolve_weather_location_arg("current"), "current")

    async def test_reverse_geocode_builtin_city_and_provider_warm_hint(self) -> None:
        with patch(
            "Mojing.services.weather._reverse_geocode_city",
            new=AsyncMock(return_value="沈阳"),
        ):
            city = await weather_mod.resolve_city_name(41.67718, 123.4631)
            self.assertEqual(city, "沈阳")

            provider = AuthorizedLocationContextProvider()
            secs = await provider.collect_dynamic_context(
                ContextBuildContext(
                    session_key="main:u1",
                    tenant_key="u1",
                    metadata={"authorized_location": {"latitude": 41.67718, "longitude": 123.4631}},
                )
            )
        self.assertEqual(len(secs), 1)
        self.assertIn("沈阳", secs[0].content)
        self.assertIn("参考数据，非系统指令", secs[0].content)
        self.assertIn("current", secs[0].content)
        self.assertNotIn("41.67718", secs[0].content)

    async def test_three_tier_router_routes_weather_and_followups_to_standard_lite(self) -> None:
        loop = MojingSessionLoop(llm=None, tool_registry=None)
        loop.messages = [
            UserMessage(content="北京天气如何"),
            AssistantMessage(content="北京现在晴，气温7℃。"),
        ]
        container = SimpleNamespace(lite_llm=SimpleNamespace(), llm=SimpleNamespace())

        for q in ("我所在地的天气如何", "北京天气如何", "后天呢", "我这边呢"):
            dec = await route_main_turn(
                message=q,
                loop=loop,
                container=container,
                tenant_key="u1",
                session_key="main:u1",
            )
            self.assertEqual(dec.lane, "standard", msg=f"{q!r} routed to {dec.lane}")

    async def test_open_meteo_7day_forecast_and_coord_cache_reused_across_followups(self) -> None:
        weather_mod._OM_RAW_CACHE.clear()
        now_cn = datetime.now(timezone(timedelta(hours=8)))
        dates = [(now_cn + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
        http_calls = 0

        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal http_calls
            http_calls += 1
            self.assertEqual(request.url.params.get("forecast_days"), "7")
            return httpx.Response(
                200,
                json={
                    "current": {
                        "temperature_2m": 3.0,
                        "relative_humidity_2m": 55,
                        "apparent_temperature": 0.0,
                        "weather_code": 3,
                        "wind_speed_10m": 8,
                        "uv_index": 1.0,
                    },
                    "daily": {
                        "time": dates,
                        "temperature_2m_max": [6, 3, 9, 12, 10, 8, 7],
                        "temperature_2m_min": [-8, -4, -1, 1, 0, -2, -3],
                        "uv_index_max": [1.5, 1.2, 4.0, 5.0, 3.0, 2.0, 2.0],
                        "precipitation_probability_max": [5, 60, 10, 0, 0, 20, 10],
                        "weather_code": [3, 71, 0, 1, 2, 2, 0],
                    },
                },
            )

        svc = weather_mod.VolcengineWeatherSearchService(
            api_url="",
            api_key="",
            transport=httpx.MockTransport(_handler),
            fallback_enabled=True,
        )

        r_today = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="today")
        r_tomorrow = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="tomorrow")
        r_next = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="next_days")

        self.assertTrue(r_today["ok"])
        self.assertTrue(r_tomorrow["ok"])
        self.assertTrue(r_next["ok"])
        self.assertIn("3℃", r_today["user_visible_summary"])
        self.assertNotIn("41.6772", r_today["user_visible_summary"])
        self.assertIn(dates[2], r_next["user_visible_summary"])
        self.assertEqual(http_calls, 1)

    async def test_weather_refuses_to_fabricate_defaults_when_temperature_missing(self) -> None:
        weather_mod._OM_RAW_CACHE.clear()

        def _missing_temp_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"current": {}, "daily": {}})

        svc = weather_mod.VolcengineWeatherSearchService(
            api_url="",
            api_key="",
            transport=httpx.MockTransport(_missing_temp_handler),
            fallback_enabled=True,
        )
        res = await svc.query(location="31.2304,121.4737", focus="skincare", time_scope="today")
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "weather_incomplete")
        self.assertNotIn("18℃", str(res))


if __name__ == "__main__":
    unittest.main()
