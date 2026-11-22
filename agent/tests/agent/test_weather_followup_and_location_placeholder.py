from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.turn_orchestrator import (  # noqa: E402
    _infer_weather_time_scope,
    _is_pure_cabinet_list_query,
    _is_weather_followup_query,
    _run_cabinet_list_lane,
    _run_weather_lane,
    route_main_turn,
)
from Mojing.llm.messages import AssistantMessage, AssistantMessageChunk, UserMessage  # noqa: E402
from Mojing.tools.weather import (  # noqa: E402
    AUTHORIZED_LOCATION_PLACEHOLDER,
    QueryWeatherTool,
    reset_turn_authorized_location,
    resolve_weather_location_arg,
    set_turn_authorized_location,
)


class _DummyMcpHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, args: dict):
        self.calls.append((name, args))
        return SimpleNamespace(ok=True, content='{"ok": true}')


class _DummyWeatherService:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def query(self, *, location: str, focus: str = "general", time_scope: str = "today"):
        self.calls.append({"location": location, "focus": focus, "time_scope": time_scope})
        return {
            "ok": True,
            "user_visible_summary": f"海淀区 {time_scope} 晴 10℃",
        }


class _DummyMiniLlm:
    def __init__(self) -> None:
        self.seen_messages: list[list] = []

    async def astream(self, msgs):
        self.seen_messages.append(list(msgs))
        yield AssistantMessageChunk(content="后天天气晴，最低5℃，最高12℃。")


class _DummyTelemetry:
    def __init__(self) -> None:
        self.spans: list[dict] = []

    def trace_tool_call(self, trace, *, tool_name: str, arguments: dict | None, result, duration_ms: float | None = None):
        self.spans.append(
            {
                "trace": trace,
                "tool_name": tool_name,
                "arguments": arguments,
                "result": result,
                "duration_ms": duration_ms,
            }
        )


class TestWeatherFollowupAndLocationPlaceholder(unittest.IsolatedAsyncioTestCase):
    async def test_query_weather_tool_resolves_placeholder_via_contextvar_and_resets_cleanly(self) -> None:
        hub = _DummyMcpHub()
        tool = QueryWeatherTool(mcp_hub=hub)

        token = set_turn_authorized_location({"latitude": 31.2304, "longitude": 121.4737})
        try:
            await tool.execute(location=AUTHORIZED_LOCATION_PLACEHOLDER, time_scope="next_days")
            await tool.execute(location="[已脱敏坐标]", time_scope="today")
            await tool.execute(location="当前定位", time_scope="tomorrow")
            await tool.execute(location="上海", time_scope="today")
        finally:
            reset_turn_authorized_location(token)

        self.assertEqual(
            [args["location"] for _, args in hub.calls],
            ["31.2304,121.4737", "31.2304,121.4737", "31.2304,121.4737", "上海"],
        )

        # Administrative city takes precedence when provided alongside lat/lon
        token2 = set_turn_authorized_location(
            {"province": "上海市", "city": "上海市", "district": "静安区", "latitude": 31.23, "longitude": 121.47}
        )
        try:
            self.assertEqual(resolve_weather_location_arg("current_location"), "上海市静安区")
        finally:
            reset_turn_authorized_location(token2)

        # Outside any bound turn, ContextVar must be empty (no bleed)
        self.assertEqual(resolve_weather_location_arg("current_location"), "current_location")

    def test_time_scope_and_followup_detection_boundaries(self) -> None:
        self.assertEqual(_infer_weather_time_scope("今天天气如何"), "today")
        self.assertEqual(_infer_weather_time_scope("明天天气如何？"), "tomorrow")
        self.assertEqual(_infer_weather_time_scope("后天呢"), "next_days")
        self.assertEqual(_infer_weather_time_scope("大后天怎么样"), "next_days")
        self.assertEqual(_infer_weather_time_scope("周末会下雨吗"), "next_days")

        weather_hist = [
            UserMessage(content="明天天气如何？"),
            AssistantMessage(content="我是根据你提供的定位查询的哦，明天会有小雪，气温在-4到3℃之间。"),
        ]
        chat_hist = [
            UserMessage(content="你好"),
            AssistantMessage(content="哈喽呀~今天有没有什么想聊的呀"),
        ]
        self.assertTrue(_is_weather_followup_query("后天呢", weather_hist))
        self.assertTrue(_is_weather_followup_query("大后天呢", weather_hist))
        self.assertFalse(_is_weather_followup_query("后天呢", chat_hist))
        self.assertFalse(_is_weather_followup_query("后天涂什么护肤产品", weather_hist))

    async def test_route_main_turn_routes_weather_followup_only_after_weather_context(self) -> None:
        container = SimpleNamespace(weather_service=_DummyWeatherService())
        loc = {"latitude": 39.9042, "longitude": 116.4074}

        weather_loop = SimpleNamespace(
            messages=[
                UserMessage(content="明天天气如何？"),
                AssistantMessage(content="明天会有小雪，气温在-4到3℃之间。"),
            ],
            context_builder=None,
            tool_registry=None,
        )
        dec = await route_main_turn(
            message="后天呢",
            loop=weather_loop,
            container=container,
            tenant_key="u1",
            session_key="main:s1",
            authorized_location=loc,
        )
        self.assertEqual(dec.lane, "weather")
        self.assertEqual(dec.weather_location, "39.9042,116.4074")

        greeting_loop = SimpleNamespace(
            messages=[
                UserMessage(content="你好"),
                AssistantMessage(content="哈喽呀~今天有没有什么想聊的呀"),
            ],
            context_builder=None,
            tool_registry=None,
        )
        dec_non_weather = await route_main_turn(
            message="后天呢",
            loop=greeting_loop,
            container=container,
            tenant_key="u1",
            session_key="main:s1",
            authorized_location=loc,
        )
        self.assertNotEqual(dec_non_weather.lane, "weather")

    async def test_run_weather_lane_next_days_zero_llm_and_emits_langfuse_tool_span(self) -> None:
        from datetime import datetime, timedelta, timezone

        weather_svc = _DummyWeatherService()
        day_after = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=2)).strftime("%Y-%m-%d")
        today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

        async def _rich_query(*, location: str, focus: str = "general", time_scope: str = "today"):
            weather_svc.calls.append({"location": location, "focus": focus, "time_scope": time_scope})
            return {
                "ok": True,
                "user_visible_summary": (
                    f"海淀区当前晴，10℃。\n"
                    f"未来几天预报：{today} 阴 1~6℃；{day_after} 晴 2~11℃\n"
                    f"指数：紫外线指数最高 2.0，较弱\n"
                    f"建议：户外时间长就按紫外线情况补涂防晒。"
                ),
            }

        weather_svc.query = _rich_query
        mini_llm = _DummyMiniLlm()
        telemetry = _DummyTelemetry()
        loop = SimpleNamespace(messages=[])
        container = SimpleNamespace(
            weather_service=weather_svc,
            redis_client=None,
            tool_cache=None,
            _langgraph_mini_chat_models={(120, 0.3): mini_llm},
        )
        tokens: list[str] = []
        done_replies: list[str] = []

        async def _on_token(tok: str) -> None:
            tokens.append(tok)

        async def _flush() -> None:
            return None

        turn_ctx = {
            "container": container,
            "loop": loop,
            "media": None,
            "on_lane_token": _on_token,
            "flush_product_gate": _flush,
            "reply_parts": tokens,
            "telemetry": telemetry,
            "langfuse_trace": "trace_123",
            "mark_simple_done": lambda text: done_replies.append(text),
        }

        await _run_weather_lane(
            message="后天呢",
            tenant_key="u1",
            weather_loc="39.9042,116.4074",
            turn_ctx=turn_ctx,
        )

        self.assertEqual(weather_svc.calls[0]["time_scope"], "next_days")
        self.assertEqual(weather_svc.calls[0]["location"], "39.9042,116.4074")
        self.assertEqual(len(telemetry.spans), 1)
        span = telemetry.spans[0]
        self.assertEqual(span["trace"], "trace_123")
        self.assertEqual(span["tool_name"], "query_weather")
        self.assertEqual(span["arguments"]["time_scope"], "next_days")
        self.assertEqual(span["arguments"]["location"], "[local_gps]")
        self.assertTrue(span["arguments"]["fast_path"])

        # Zero LLM calls must be made in weather fast-path!
        self.assertEqual(len(mini_llm.seen_messages), 0)
        reply_text = "".join(tokens)
        self.assertIn(f"后天（{day_after}）预报", reply_text)
        self.assertIn("2~11℃", reply_text)
        self.assertNotIn("39.9042", reply_text)
        self.assertEqual(done_replies, [reply_text])

    async def test_open_meteo_7day_forecast_and_coord_cache_reused_across_followups(self) -> None:
        from datetime import datetime, timedelta, timezone
        import httpx
        from Mojing.services import weather as weather_mod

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

        transport = httpx.MockTransport(_handler)
        svc = weather_mod.VolcengineWeatherSearchService(
            api_url="",
            api_key="",
            transport=transport,
            fallback_enabled=True,
        )

        r_today = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="today")
        r_tomorrow = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="tomorrow")
        r_next = await svc.query(location="41.6772,123.4631", focus="skincare", time_scope="next_days")

        self.assertTrue(r_today["ok"])
        self.assertTrue(r_tomorrow["ok"])
        self.assertTrue(r_next["ok"])
        self.assertIn(dates[2], r_next["user_visible_summary"])
        self.assertIn(dates[3], r_next["user_visible_summary"])
        # Only 1 Open-Meteo HTTP call across today + tomorrow + next_days!
        self.assertEqual(http_calls, 1)

    async def test_cabinet_list_matches_cosmetic_cabinet_typo_and_runs_zero_llm(self) -> None:
        import json
        from Mojing.tools.base import Tool, ToolResult
        from Mojing.tools.execution_runtime import ToolExecutionRuntime

        self.assertTrue(_is_pure_cabinet_list_query("我的化妆柜有什么东西？"))
        self.assertTrue(_is_pure_cabinet_list_query("我化妆贵有什么东西"))
        self.assertTrue(_is_pure_cabinet_list_query("看看我的化妆柜"))
        self.assertFalse(_is_pure_cabinet_list_query("我化妆柜里的防晒过期了吗"))
        self.assertFalse(_is_pure_cabinet_list_query("我化妆柜里的B5有什么成分"))

        class _DummyCabinetTool(Tool):
            name = "list_skincare_cabinet_products"
            description = "list cabinet"

            async def execute(self, **_kwargs) -> ToolResult:
                return ToolResult(
                    ok=True,
                    content=json.dumps(
                        {
                            "ok": True,
                            "items": [
                                {"brand": "珂润", "product_name": "洁面泡沫"},
                                {"brand": "理肤泉", "product_name": "B5修复霜"},
                            ],
                        },
                        ensure_ascii=False,
                    ),
                )

        mini_llm = _DummyMiniLlm()
        tool = _DummyCabinetTool()
        loop = SimpleNamespace(
            messages=[],
            tool_registry=SimpleNamespace(_tools={tool.name: tool}),
        )
        container = SimpleNamespace(
            weather_service=None,
            runtime=ToolExecutionRuntime(),
            _langgraph_mini_chat_models={(220, 0.3): mini_llm},
        )
        tokens: list[str] = []
        done_replies: list[str] = []

        async def _on_tok(tok: str) -> None:
            tokens.append(tok)

        async def _flush() -> None:
            return None

        dec = await route_main_turn(
            message="我化妆贵有什么东西",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
        )
        self.assertEqual(dec.lane, "cabinet_list")

        await _run_cabinet_list_lane(
            message="我化妆贵有什么东西",
            tenant_key="u1",
            session_key="main:u1",
            turn_ctx={
                "container": container,
                "loop": loop,
                "on_lane_token": _on_tok,
                "flush_product_gate": _flush,
                "reply_parts": tokens,
                "tool_result_events": [],
                "mark_simple_done": lambda text: done_replies.append(text),
            },
        )
        self.assertEqual(len(mini_llm.seen_messages), 0)
        reply = "".join(tokens)
        self.assertIn("共有 2 款产品", reply)
        self.assertIn("珂润 洁面泡沫", reply)
        self.assertIn("理肤泉 B5修复霜", reply)
        self.assertEqual(done_replies, [reply])


if __name__ == "__main__":
    unittest.main()
