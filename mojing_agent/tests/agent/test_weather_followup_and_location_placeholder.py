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

    async def test_qweather_7day_multi_scope_redis_and_stale_cache_without_scrapers(self) -> None:
        self.assertFalse(hasattr(weather_mod, "VolcengineWeatherSearchService"))
        self.assertFalse(hasattr(weather_mod, "_query_wttr_fallback"))
        weather_mod._QWEATHER_LOC_ID_CACHE.clear()
        now_cn = datetime.now(timezone(timedelta(hours=8)))
        dates = [(now_cn + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
        http_calls = {"geo": 0, "now": 0, "daily": 0, "indices": 0}
        redis_mem: dict[str, str] = {}

        class _FakeRedis:
            async def get(self, key: str):
                return redis_mem.get(key)

            async def set(self, key: str, value: str, ex: int | None = None):
                del ex
                redis_mem[key] = value

        def _handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/geo/v2/city/lookup"):
                http_calls["geo"] += 1
                return httpx.Response(
                    200,
                    json={"code": "200", "location": [{"id": "101070101", "name": "沈阳", "adm2": "沈阳"}]},
                )
            if path.endswith("/v7/weather/now"):
                http_calls["now"] += 1
                return httpx.Response(
                    200,
                    json={
                        "code": "200",
                        "now": {
                            "temp": "3",
                            "feelsLike": "0",
                            "text": "阴",
                            "humidity": "55",
                            "windDir": "北风",
                            "windScale": "3",
                        },
                    },
                )
            if path.endswith("/v7/weather/7d"):
                http_calls["daily"] += 1
                return httpx.Response(
                    200,
                    json={
                        "code": "200",
                        "daily": [
                            {
                                "fxDate": dates[i],
                                "tempMax": str([6, 3, 9, 12, 10, 8, 7][i]),
                                "tempMin": str([-8, -4, -1, 1, 0, -2, -3][i]),
                                "textDay": ["阴", "小雪", "晴", "晴", "多云", "多云", "晴"][i],
                                "textNight": ["阴", "小雪", "晴", "晴", "多云", "多云", "晴"][i],
                                "uvIndex": str([2, 1, 4, 5, 3, 2, 2][i]),
                            }
                            for i in range(7)
                        ],
                    },
                )
            if path.endswith("/v7/indices/1d"):
                http_calls["indices"] += 1
                return httpx.Response(
                    200,
                    json={"code": "200", "daily": [{"name": "紫外线指数", "category": "最弱"}]},
                )
            return httpx.Response(404)

        fake_redis = _FakeRedis()
        svc = weather_mod.QWeatherService(
            transport=httpx.MockTransport(_handler),
            redis_client=fake_redis,
        )

        r_today = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="today")
        r_tomorrow = await svc.query(location="沈阳", focus="skincare", time_scope="tomorrow")
        r_next = await svc.query(location="沈阳", focus="skincare", time_scope="next_days")

        self.assertTrue(r_today["ok"])
        self.assertEqual(r_today["provider"], "qweather")
        self.assertTrue(r_tomorrow["ok"])
        self.assertTrue(r_next["ok"])
        self.assertIn("3℃", r_today["user_visible_summary"])
        self.assertNotIn("41.6772", r_today["user_visible_summary"])
        self.assertIn(dates[2], r_next["user_visible_summary"])
        # Multi-scope write populated today/tomorrow/next_days in 1 QWeather round!
        self.assertEqual(http_calls["now"], 1)
        self.assertEqual(http_calls["daily"], 1)

        # Simulate primary Redis key expiry -> must serve from :stale key honestly!
        for k in list(redis_mem):
            if not k.endswith(":stale") and "weather_data:v1:" in k:
                redis_mem.pop(k)
        r_stale = await svc.query(location="沈阳", focus="skincare", time_scope="today")
        self.assertTrue(r_stale["ok"])
        self.assertIn("3℃", r_stale["user_visible_summary"])

    async def test_weather_refuses_to_fabricate_defaults_when_temperature_missing(self) -> None:
        weather_mod._QWEATHER_LOC_ID_CACHE.clear()

        def _missing_temp_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/geo/v2/city/lookup"):
                return httpx.Response(
                    200,
                    json={"code": "200", "location": [{"id": "101020100", "name": "上海"}]},
                )
            return httpx.Response(200, json={"code": "200", "now": {}, "daily": []})

        svc = weather_mod.QWeatherService(
            transport=httpx.MockTransport(_missing_temp_handler),
        )
        res = await svc.query(location="31.2304,121.4737", focus="skincare", time_scope="today")
        self.assertFalse(res["ok"])
        self.assertIn(res["status"], {"weather_incomplete", "weather_unavailable"})
        self.assertNotIn("18℃", str(res))


if __name__ == "__main__":
    unittest.main()
