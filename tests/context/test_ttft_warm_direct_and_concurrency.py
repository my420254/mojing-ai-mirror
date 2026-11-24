"""TTFT 优化 TDD 测试：WARM 权威直答注入、定位实时天气并发预注入、Provider 并发收集与 6k 紧缩窗口。"""

from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import AsyncMock

from Mojing.context.assembler import ContextBudgetPolicy, ContextBuilder
from Mojing.context.providers import (
    AuthorizedLocationContextProvider,
    SkincareCabinetContextProvider,
)
from Mojing.context.types import ContextSection


class _FakeCabinetRepo:
    async def list_by_cabinet_scope(self, *, user_id: str, scope: str = "in_cabinet", limit: int = 25):
        del user_id, scope, limit
        return [
            {
                "product_id": "p1",
                "brand": "理肤泉",
                "product_name": "B5多效修护霜",
                "category": "面霜",
                "usage_status": "using",
                "efficacy_tags": ["舒缓修护", "屏障维稳"],
                "core_ingredients": ["维生素B5", "积雪草苷"],
            }
        ]


class _FakeWeatherService:
    def __init__(self, *, ok: bool = True) -> None:
        self._ok = ok
        self.calls: list[dict] = []

    async def query(self, *, location: str, focus: str = "general", time_scope: str = "today"):
        self.calls.append({"location": location, "focus": focus, "time_scope": time_scope})
        if not self._ok:
            return {"ok": False, "error_code": "upstream_down"}
        return {
            "ok": True,
            "location": "沈阳",
            "user_visible_summary": "沈阳现在晴，气温-3℃（体感-9℃），湿度37%，微风。\n今天小阵雪，-4~4℃，紫外线偏弱。",
        }


class TTFTWarmDirectAndConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_skincare_cabinet_provider_includes_efficacy_and_direct_answer_directive(self) -> None:
        prov = SkincareCabinetContextProvider(skincare_cabinet_repo=_FakeCabinetRepo())
        from Mojing.context.types import ContextBuildContext

        ctx = ContextBuildContext(tenant_key="u_ttft", session_key="s_ttft", query="我化妆柜有什么")
        secs = await prov.collect_dynamic_context(ctx)
        self.assertEqual(len(secs), 1)
        txt = secs[0].content
        self.assertIn("理肤泉 B5多效修护霜", txt)
        self.assertIn("舒缓修护", txt)
        self.assertIn("无需再调用 list_skincare_cabinet_products", txt)

    async def test_authorized_location_provider_renders_location_for_query_weather_tool(self) -> None:
        from Mojing.context.types import ContextBuildContext

        ws_ok = _FakeWeatherService(ok=True)
        prov_ok = AuthorizedLocationContextProvider(redis_client=None, weather_service=ws_ok)
        ctx = ContextBuildContext(
            tenant_key="u_ttft",
            session_key="s_ttft",
            query="今天天气如何",
            metadata={"authorized_location": {"city": "沈阳市", "latitude": 41.67718, "longitude": 123.4631}},
        )
        secs = await prov_ok.collect_dynamic_context(ctx)
        self.assertEqual(len(secs), 1)
        self.assertIn("沈阳市", secs[0].content)
        self.assertIn("调用 query_weather 工具", secs[0].content)
        self.assertEqual(len(ws_ok.calls), 0)

    async def test_context_builder_runs_providers_concurrently_and_records_build_ms(self) -> None:
        class _SlowDynamicProvider:
            def __init__(self, idx: int) -> None:
                self.idx = idx

            async def collect_dynamic_context(self, ctx):
                del ctx
                await asyncio.sleep(0.08)
                return [ContextSection(content=f"sec_{self.idx}", source=f"dyn_{self.idx}")]

        builder = ContextBuilder(
            stable_sections=["sys"],
            dynamic_context_providers=[_SlowDynamicProvider(i) for i in range(4)],
        )
        obs_meta: dict = {}
        t0 = time.perf_counter()
        msgs = await builder.build_runtime_items(
            [],
            query="hello",
            context_metadata={"turn_obs_meta": obs_meta},
        )
        elapsed = time.perf_counter() - t0
        # 4 * 0.08s 并发应在 ~0.08-0.16s 完成，若串行会 >= 0.32s
        self.assertLess(elapsed, 0.22, f"Providers executed sequentially ({elapsed:.3f}s)")
        dyn_texts = [m.content for m in msgs if (m.additional_kwargs or {}).get("cache_scope") == "dynamic_tail"]
        self.assertEqual(len(dyn_texts), 1)
        for i in range(4):
            self.assertIn(f"sec_{i}", dyn_texts[0])
        self.assertIn("context_build_ms", obs_meta)

    def test_compact_history_budget_defaults(self) -> None:
        policy = ContextBudgetPolicy()
        self.assertEqual(policy.max_history_tokens, 6000)
        self.assertLessEqual(policy.max_total_tokens, 12000)

    def test_select_standard_lane_llm_splits_fast_mini_and_scene_lite(self) -> None:
        from types import SimpleNamespace
        from Mojing.agent.turn_orchestrator import _select_standard_lane_llm

        mini_obj = object()
        lite_obj = object()
        pro_obj = object()
        container = SimpleNamespace(mini_llm=mini_obj, lite_llm=lite_obj, llm=pro_obj)
        empty_loop = SimpleNamespace(context_builder=SimpleNamespace(loaded_skill_names=[]))

        # 常规快问快答与跨城天气/成分问答 -> mini_llm
        self.assertIs(
            _select_standard_lane_llm(message="北京明天天气如何", loop=empty_loop, container=container),
            mini_obj,
        )
        self.assertIs(
            _select_standard_lane_llm(message="果酸和A醇能同一晚叠加用吗？", loop=empty_loop, container=container),
            mini_obj,
        )

        # 已激活多轮场景 skill -> lite_llm
        active_skill_loop = SimpleNamespace(
            context_builder=SimpleNamespace(active_skill_names=["skincare_cabinet"])
        )
        self.assertIs(
            _select_standard_lane_llm(message="是赫莲娜那款", loop=active_skill_loop, container=container),
            lite_obj,
        )

    def test_memory_extract_deserialize_messages_handles_tool_calls_without_type_error(self) -> None:
        from Mojing.memory.memory_extract import _deserialize_messages

        msgs = _deserialize_messages(
            [
                {"role": "user", "content": "查一下天气"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "call_1", "name": "query_weather", "arguments": '{"location": "沈阳"}'},
                        {"id": "call_2", "name": "remember", "args": {"fact": "敏感肌"}},
                    ],
                },
                {"role": "tool", "call_id": "call_1", "content": '{"ok": true}'},
            ]
        )
        self.assertEqual(len(msgs), 3)
        self.assertEqual(len(msgs[1].tool_calls), 2)
        self.assertEqual(msgs[1].tool_calls[0]["name"], "query_weather")
        self.assertEqual(msgs[1].tool_calls[0]["args"], {"location": "沈阳"})

    def test_pure_greeting_after_assistant_question_stays_in_chat_lane(self) -> None:
        from Mojing.agent.router import RouteLane, classify_turn_intent_detailed

        d_greet = classify_turn_intent_detailed(
            "你好啊",
            last_assistant_reply="你好呀，今天过得怎么样？",
        )
        self.assertEqual(d_greet.lane, RouteLane.CHAT)

        d_ack = classify_turn_intent_detailed(
            "好的",
            last_assistant_reply="需要帮您把这瓶乳液加入护肤柜吗？",
        )
        self.assertEqual(d_ack.lane, RouteLane.STANDARD)
        self.assertEqual(d_ack.source, "l0_followup_to_standard")


if __name__ == "__main__":
    unittest.main()
