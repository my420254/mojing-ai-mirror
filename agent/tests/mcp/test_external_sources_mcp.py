from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.context.types import ToolCall  # noqa: E402
from Mojing.tools.registry import ToolRegistry  # noqa: E402


class _FakeWeatherService:
    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.fail_with = fail_with
        self.calls: list[dict[str, str]] = []

    async def query(self, *, location: str, focus: str = "general", time_scope: str = "today") -> dict[str, Any]:
        await asyncio.sleep(0.005)
        self.calls.append({"location": location, "focus": focus, "time_scope": time_scope})
        if self.fail_with is not None:
            raise self.fail_with
        return {
            "ok": True,
            "location": location,
            "focus": focus,
            "time_scope": time_scope,
            "weather": "晴",
            "uv_index": 8,
            "summary": f"{location}今天晴，紫外线指数8，建议加强防晒。",
        }


class _FakeSkinVaultDB:
    def __init__(self, rows: list[dict[str, Any]], *, fail_with: Exception | None = None) -> None:
        self.rows = rows
        self.fail_with = fail_with

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        await asyncio.sleep(0.003)
        if self.fail_with is not None:
            raise self.fail_with
        if "WHERE category = $1" in sql and args:
            target_cat = str(args[0])
            return [r for r in self.rows if r.get("category") == target_cat]
        return list(self.rows)


class TestExternalSourcesMCP(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_server_metadata_and_annotations(self) -> None:
        from fastmcp import Client
        from Mojing.mcp.external_sources_server import create_external_sources_server

        server = create_external_sources_server(
            weather_service=_FakeWeatherService(),
            skinvault_db=_FakeSkinVaultDB([]),
        )
        async with Client(server) as client:
            tools = {t.name: t for t in await client.list_tools()}

        self.assertIn("mojing_weather_query", tools)
        self.assertIn("mojing_skinvault_search", tools)

        weather_ann = tools["mojing_weather_query"].annotations
        skin_ann = tools["mojing_skinvault_search"].annotations
        self.assertTrue(weather_ann.read_only_hint)
        self.assertFalse(weather_ann.destructive_hint)
        self.assertTrue(weather_ann.idempotent_hint)
        self.assertTrue(weather_ann.open_world_hint)

        self.assertTrue(skin_ann.read_only_hint)
        self.assertFalse(skin_ann.destructive_hint)
        self.assertTrue(skin_ann.idempotent_hint)
        self.assertFalse(skin_ann.open_world_hint)

    async def test_streamable_http_asgi_transport_e2e_and_trust_env_false(self) -> None:
        from Mojing.mcp.external_sources_server import create_external_sources_http_app
        from Mojing.mcp.hub import ExternalMCPHub
        from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
        from Mojing.tools.weather import QueryWeatherTool

        rows = [
            {
                "doc_id": "sv-001",
                "category": "ingredient_pharmacology",
                "title": "视黄醇（A醇）耐受与妊娠红线",
                "content": "视黄醇属于维A酸前体，孕期及备孕期严禁使用。" + ("机制说明与耐受策略。" * 30),
                "pregnancy_risk": True,
                "metadata_json": json.dumps({"risk": "high", "ingredients": ["视黄醇", "A醇"]}, ensure_ascii=False),
                "vec_score": 0.92,
            }
        ]
        weather_svc = _FakeWeatherService()
        skin_db = _FakeSkinVaultDB(rows)
        http_app = create_external_sources_http_app(weather_service=weather_svc, skinvault_db=skin_db)

        hub = ExternalMCPHub(
            url="http://mojing-mcp.local/mcp",
            asgi_app=http_app,
            timeout_s=3.0,
        )

        async def _fake_embed(q: str) -> list[float]:
            del q
            return [0.1, 0.2]

        with (
            patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}),
            patch("Mojing.rag.embedder.aembed_query", new=_fake_embed),
        ):
            async with http_app.router.lifespan_context(http_app):
                await hub.connect_all()
                try:
                    reg = ToolRegistry()
                    reg.register(QueryWeatherTool(mcp_hub=hub))
                    reg.register(SearchSkincareKnowledgeTool(mcp_hub=hub))

                    w_res = await reg.execute(
                        ToolCall(id="w1", name="query_weather", arguments={"location": "上海", "focus": "skincare"})
                    )
                    self.assertTrue(w_res.ok, w_res.content)
                    w_data = json.loads(w_res.content)
                    self.assertEqual(w_data["location"], "上海")
                    self.assertEqual(w_data["uv_index"], 8)

                    s_concise = await reg.execute(
                        ToolCall(
                            id="s1",
                            name="search_skincare_knowledge",
                            arguments={"query": "视黄醇", "response_format": "concise", "top_k": 3},
                        )
                    )
                    self.assertTrue(s_concise.ok, s_concise.content)
                    s_data = json.loads(s_concise.content)
                    self.assertEqual(s_data["count"], 1)
                    self.assertLessEqual(len(s_data["results"][0]["content"]), 160)
                    self.assertNotIn("score", s_data["results"][0])

                    s_miss = await reg.execute(
                        ToolCall(
                            id="s2",
                            name="search_skincare_knowledge",
                            arguments={
                                "query": "完全不存在的虚构成分xyz",
                                "category": "product_monograph",
                                "response_format": "detailed",
                            },
                        )
                    )
                    self.assertTrue(s_miss.ok, s_miss.content)
                    miss_data = json.loads(s_miss.content)
                    self.assertEqual(miss_data["count"], 0)
                    self.assertIn("next_step", miss_data)
                finally:
                    await hub.close()

    async def test_mcp_fail_closed_and_concurrent_isolation(self) -> None:
        from Mojing.mcp.external_sources_server import create_external_sources_server
        from Mojing.mcp.hub import ExternalMCPHub
        from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
        from Mojing.tools.weather import QueryWeatherTool

        # 1. Failing backend errors must surface as ok=False, never fabricated success
        failing_server = create_external_sources_server(
            weather_service=_FakeWeatherService(fail_with=TimeoutError("upstream timed out")),
            skinvault_db=_FakeSkinVaultDB([], fail_with=RuntimeError("pg connection lost")),
        )
        fail_hub = ExternalMCPHub(server=failing_server, timeout_s=2.0)
        await fail_hub.connect_all()
        try:
            w_fail = await QueryWeatherTool(mcp_hub=fail_hub).execute(location="北京")
            self.assertFalse(w_fail.ok)
            w_payload = json.loads(w_fail.content)
            self.assertFalse(w_payload["ok"])

            with patch("Mojing.rag.embedder.aembed_query", side_effect=RuntimeError("skip embedder")):
                s_fail = await SearchSkincareKnowledgeTool(mcp_hub=fail_hub).execute(query="烟酰胺")
            self.assertFalse(s_fail.ok)
            s_payload = json.loads(s_fail.content)
            self.assertFalse(s_payload["ok"])
        finally:
            await fail_hub.close()

        # 2. Unreachable HTTP MCP server fails closed cleanly without fallback fabrication
        dead_hub = ExternalMCPHub(url="http://127.0.0.1:1/mcp", timeout_s=0.5)
        w_dead = await QueryWeatherTool(mcp_hub=dead_hub).execute(location="广州")
        self.assertFalse(w_dead.ok)
        self.assertFalse(json.loads(w_dead.content)["ok"])

        # 3. 10-way concurrent queries return matching location per call
        ok_server = create_external_sources_server(
            weather_service=_FakeWeatherService(),
            skinvault_db=_FakeSkinVaultDB([]),
        )
        ok_hub = ExternalMCPHub(server=ok_server, timeout_s=3.0)
        await ok_hub.connect_all()
        try:
            tool = QueryWeatherTool(mcp_hub=ok_hub)
            cities = [f"城市_{i}" for i in range(10)]
            results = await asyncio.gather(*(tool.execute(location=c) for c in cities))
            for city, res in zip(cities, results):
                self.assertTrue(res.ok, res.content)
                self.assertEqual(json.loads(res.content)["location"], city)
        finally:
            await ok_hub.close()

    @settings(max_examples=25, deadline=None)
    @given(
        content_len=st.integers(min_value=1, max_value=600),
        response_format=st.sampled_from(["concise", "detailed"]),
    )
    def test_property_mcp_skinvault_format_bounds(self, content_len: int, response_format: str) -> None:
        from Mojing.mcp.external_sources_server import create_external_sources_server
        from Mojing.mcp.hub import ExternalMCPHub
        from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool

        async def _run() -> None:
            text = "视" * content_len
            row = {
                "doc_id": "sv-prop",
                "category": "ingredient_pharmacology",
                "title": "视黄醇机制",
                "content": text,
                "pregnancy_risk": False,
                "metadata_json": json.dumps({"ingredients": ["视黄醇"]}, ensure_ascii=False),
                "vec_score": 0.9,
            }
            server = create_external_sources_server(
                weather_service=_FakeWeatherService(),
                skinvault_db=_FakeSkinVaultDB([row]),
            )
            hub = ExternalMCPHub(server=server, timeout_s=3.0)
            with patch("Mojing.rag.embedder.aembed_query", return_value=[0.1, 0.2]):
                await hub.connect_all()
                try:
                    res = await SearchSkincareKnowledgeTool(mcp_hub=hub).execute(
                        query="视黄醇",
                        response_format=response_format,
                    )
                    self.assertTrue(res.ok, res.content)
                    data = json.loads(res.content)
                    item = data["results"][0]
                    if response_format == "concise":
                        self.assertLessEqual(len(item["content"]), 160)
                        self.assertNotIn("score", item)
                    else:
                        self.assertEqual(len(item["content"]), content_len)
                finally:
                    await hub.close()

        asyncio.run(_run())

    async def test_product_ingredient_lookup_readonly_grounded_and_fail_closed(self) -> None:
        from fastmcp import Client
        from Mojing.mcp.external_sources_server import create_external_sources_server
        from Mojing.mcp.hub import ExternalMCPHub

        rows = [
            {
                "doc_id": "pm-cerave-pm",
                "category": "product_monograph",
                "title": "CeraVe PM 乳 成分表",
                "content": "神经酰胺1/3/6-II、烟酰胺4%、透明质酸。",
                "pregnancy_risk": False,
                "metadata_json": json.dumps({"brand": "CeraVe", "ingredients": ["神经酰胺", "烟酰胺"]}, ensure_ascii=False),
                "vec_score": 0.88,
            },
            {
                "doc_id": "ip-retinol",
                "category": "ingredient_pharmacology",
                "title": "视黄醇",
                "content": "孕期禁用。",
                "pregnancy_risk": True,
                "metadata_json": "{}",
                "vec_score": 0.5,
            },
        ]
        server = create_external_sources_server(
            weather_service=_FakeWeatherService(),
            skinvault_db=_FakeSkinVaultDB(rows),
        )

        # 1. Annotations: strictly read-only, non-destructive, idempotent
        async with Client(server) as client:
            tools = {t.name: t for t in await client.list_tools()}
        self.assertIn("mojing_product_ingredient_lookup", tools)
        ann = tools["mojing_product_ingredient_lookup"].annotations
        self.assertTrue(ann.read_only_hint)
        self.assertFalse(ann.destructive_hint)
        self.assertTrue(ann.idempotent_hint)

        async def _fake_embed(q: str) -> list[float]:
            del q
            return [0.1, 0.2]

        # 2. Only product_monograph category is returned (never pharmacology rows)
        hub = ExternalMCPHub(server=server, timeout_s=3.0)
        with patch("Mojing.rag.embedder.aembed_query", new=_fake_embed):
            await hub.connect_all()
            try:
                res = await hub.call_tool(
                    "mojing_product_ingredient_lookup",
                    {"brand": "CeraVe", "product_name": "PM乳"},
                )
                self.assertTrue(res.ok, res.content)
                data = json.loads(res.content)
                self.assertEqual(data["brand"], "CeraVe")
                self.assertEqual(data["product_name"], "PM乳")
                self.assertGreaterEqual(data["count"], 1)
                self.assertTrue(all(r.get("category") == "product_monograph" for r in data["results"]))

                # 3. Blank inputs are rejected by schema (fail closed, no fabricated data)
                bad = await hub.call_tool("mojing_product_ingredient_lookup", {"brand": "  ", "product_name": "PM乳"})
                self.assertFalse(bad.ok)
            finally:
                await hub.close()

        # 4. Missing DB and DB failure both fail closed with ok=False
        no_db = ExternalMCPHub(server=create_external_sources_server(weather_service=None, skinvault_db=None), timeout_s=2.0)
        await no_db.connect_all()
        try:
            r = await no_db.call_tool("mojing_product_ingredient_lookup", {"brand": "A", "product_name": "B"})
            self.assertFalse(r.ok)
            self.assertEqual(json.loads(r.content)["code"], "skinvault_db_unconfigured")
        finally:
            await no_db.close()

        broken = ExternalMCPHub(
            server=create_external_sources_server(
                weather_service=None,
                skinvault_db=_FakeSkinVaultDB([], fail_with=RuntimeError("pg down")),
            ),
            timeout_s=2.0,
        )
        await broken.connect_all()
        try:
            with patch("Mojing.rag.embedder.aembed_query", new=_fake_embed):
                r2 = await broken.call_tool("mojing_product_ingredient_lookup", {"brand": "A", "product_name": "B"})
            self.assertFalse(r2.ok)
        finally:
            await broken.close()


if __name__ == "__main__":
    unittest.main()
