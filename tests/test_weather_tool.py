from __future__ import annotations

import json
import unittest

import httpx

from Mojing.services.weather import extract_city_from_user_profile
from Mojing.tools.weather import QueryWeatherTool


class WeatherToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_api_key_returns_user_visible_failure(self) -> None:
        tool = QueryWeatherTool(api_url="https://search.example.com/v1", api_key="")

        result = await tool.execute(location="北京市")
        payload = json.loads(result.content)

        self.assertFalse(result.ok)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "missing_api_key")
        self.assertIn("VOLCENGINE_SEARCH_API_KEY", payload["error"])

    async def test_location_query_returns_compact_weather_payload(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json=_sample_payload())

        tool = QueryWeatherTool(
            api_url="https://search.example.com/v1",
            api_key="test-ak",
            transport=httpx.MockTransport(handler),
        )

        params = tool.cast_params({"location": "北京市", "focus": "outing", "city": "ignored"})
        result = await tool.execute(**params)
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["location_query"], "北京市")
        self.assertEqual(payload["time_scope"], "today")
        self.assertNotIn("query", payload)
        self.assertNotIn("now", payload)
        self.assertNotIn("forecasts", payload)
        self.assertNotIn("indexes", payload)
        self.assertIn("北京市东城", payload["user_visible_summary"])
        self.assertIn("今天预报", payload["user_visible_summary"])
        self.assertNotIn("2026-06-02", payload["user_visible_summary"])
        self.assertNotIn("sunscreen_products", payload)
        self.assertIn("明确追问防晒产品", payload["message_focus"])
        self.assertIn("今日护肤计划", payload["message_focus"])
        self.assertEqual(requests[0].headers.get("Authorization"), "Bearer test-ak")
        req_body = json.loads(requests[0].content.decode("utf-8"))
        self.assertIn("北京市", req_body.get("Query", ""))

    async def test_skincare_focus_keeps_weather_only_guidance(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(200, json=_sample_payload())

        tool = QueryWeatherTool(
            api_url="https://search.example.com/v1",
            api_key="test-ak",
            transport=httpx.MockTransport(handler),
        )

        result = await tool.execute(location="北京市", focus="skincare")
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertIn("湿度偏低", payload["user_visible_summary"])
        self.assertIn("防晒", payload["message_focus"])

    async def test_next_days_scope_includes_multiple_forecast_days(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(200, json=_sample_payload())

        tool = QueryWeatherTool(
            api_url="https://search.example.com/v1",
            api_key="test-ak",
            transport=httpx.MockTransport(handler),
        )

        result = await tool.execute(location="北京市", time_scope="next_days")
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["time_scope"], "next_days")
        self.assertIn("未来几天预报", payload["user_visible_summary"])
        self.assertIn("2026-06-01", payload["user_visible_summary"])
        self.assertIn("2026-06-02", payload["user_visible_summary"])

    async def test_baidu_error_is_normalized(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(
                200,
                json={"ResponseMetadata": {"Error": {"Code": "401", "Message": "ak不合法"}}},
            )

        tool = QueryWeatherTool(
            api_url="https://search.example.com/v1",
            api_key="bad-ak",
            transport=httpx.MockTransport(handler),
        )

        result = await tool.execute(location="北京市")
        payload = json.loads(result.content)

        self.assertFalse(result.ok)
        self.assertEqual(payload["status"], "weather_error")
        self.assertIn("ak不合法", payload["error"])

    async def test_extract_city_from_user_profile_is_conservative(self) -> None:
        self.assertEqual(extract_city_from_user_profile("当前城市：广州\n"), "广州")
        self.assertEqual(extract_city_from_user_profile("- 今天在深圳\n"), "深圳")
        self.assertEqual(extract_city_from_user_profile("我喜欢广州的天气"), "")


def _sample_payload() -> dict:
    return {
        "Result": {
            "CardResults": [
                {
                    "CardType": "weather",
                    "WeatherCard": {
                        "City": {
                            "ParentNames": "北京市",
                            "Name": "东城",
                        },
                        "Condition": {
                            "Temp": 28,
                            "RealFeelNum": 30,
                            "Humidity": 35,
                            "WindLevel": "2级",
                            "WindDir": "东风",
                            "Condition": "晴",
                            "Uvi": "强",
                        },
                        "Aqi": {
                            "Aqi": 80,
                        },
                        "LiveIndex": [
                            {
                                "IndexType": "紫外线指数",
                                "IndexLevelDesc": "强",
                            }
                        ],
                        "SevenForecastData": [
                            {
                                "PredictDate": "2026-06-01",
                                "TempHigh": 31,
                                "TempLow": 22,
                                "WeatherDay": "晴",
                                "WeatherNight": "多云",
                            },
                            {
                                "PredictDate": "2026-06-02",
                                "TempHigh": 32,
                                "TempLow": 23,
                                "WeatherDay": "多云",
                                "WeatherNight": "阵雨",
                            },
                        ],
                    },
                }
            ]
        }
    }
