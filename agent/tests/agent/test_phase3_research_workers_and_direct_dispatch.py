from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class _InMemoryTaskRowStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    async def load_step_state(self, task_id: str) -> dict | None:
        return self.rows.get(task_id)

    async def save_step_state(self, task_id: str, state: dict) -> None:
        self.rows[task_id] = dict(state)


class Phase3ResearchWorkersAndDirectDispatchTests(unittest.IsolatedAsyncioTestCase):
    def test_main_agent_registers_direct_outbox_tools_without_handoff_tools(self) -> None:
        from Mojing.api.composition.agents import build_agents

        infra = MagicMock()
        infra.redis_client = None
        infra.action_usage_repo = None
        infra.db = None
        bundle = build_agents(infra)
        registry = bundle.main_agent.make_tool_registry(tenant_key="u1")
        tool_names = set(registry.tool_names)
        self.assertIn("generate_skin_diary", tool_names)
        self.assertIn("deep_research", tool_names)
        self.assertNotIn("notify_skin_diary_chat", tool_names)
        self.assertNotIn("deep_report_chat", tool_names)

    async def test_deep_research_4step_task_row_resume_without_langgraph(self) -> None:
        from Mojing.subagent.deep_report.pipeline import (
            DeepReportStructured,
            ResearchPlan,
            SimulatedWorkerCrashError,
            run_deep_research_pipeline,
        )

        store = _InMemoryTaskRowStore()
        task_id = "dr_task_row_1"

        async def _fake_invoke_structured(model, schema_cls, messages):
            del model, messages
            if schema_cls is ResearchPlan:
                return ResearchPlan(sub_questions=["屏障修护核心诱因"], safety_constraints=[])
            return DeepReportStructured(
                title="屏障修护深度报告",
                summary="温和精简修护方案",
                overallScore=86,
                signalNames=["屏障修护"],
                bannerText="先维稳后修护",
                radarDimensions=[
                    {"dimensionCode": "tone_evenness", "name": "肤色均匀", "score": 82, "level": "良好", "status": "稳定", "coreMetric": "82", "imageDesc": "均匀"},
                    {"dimensionCode": "oil_water_balance", "name": "水油平衡", "score": 80, "level": "良好", "status": "稳定", "coreMetric": "80", "imageDesc": "平衡"},
                    {"dimensionCode": "texture_smoothness", "name": "细腻度", "score": 85, "level": "良好", "status": "稳定", "coreMetric": "85", "imageDesc": "细腻"},
                    {"dimensionCode": "firmness_antiaging", "name": "紧致度", "score": 84, "level": "良好", "status": "稳定", "coreMetric": "84", "imageDesc": "紧致"},
                    {"dimensionCode": "barrier_health", "name": "屏障健康", "score": 78, "level": "关注", "status": "修护中", "coreMetric": "78", "imageDesc": "偏薄"},
                ],
                signals=[{"name": "屏障修护", "areas": ["面颊"]}],
                contentMarkdown="## 屏障修护方案\n温和修护。",
            )

        with (
            patch("Mojing.subagent.deep_report.pipeline.build_deep_research_graph", side_effect=AssertionError("must not invoke LangGraph")),
            patch("Mojing.subagent.deep_report.pipeline._invoke_structured", side_effect=_fake_invoke_structured),
        ):
            with self.assertRaises(SimulatedWorkerCrashError):
                await run_deep_research_pipeline(
                    task_id=task_id,
                    user_id="00000000-0000-0000-0000-000000000001",
                    topic="屏障修护",
                    user_md="不能耐受高浓度酒精，晚间精简2步以内",
                    db=None,
                    llm=object(),
                    task_row_store=store,
                    crash_before_step="write_tabs",
                )

            saved = await store.load_step_state(task_id)
            self.assertIsNotNone(saved)
            self.assertIn("conflict_check", saved["executed_steps"])

            resumed = await run_deep_research_pipeline(
                task_id=task_id,
                user_id="00000000-0000-0000-0000-000000000001",
                topic="屏障修护",
                user_md="不能耐受高浓度酒精，晚间精简2步以内",
                db=None,
                llm=object(),
                task_row_store=store,
                crash_before_step=None,
            )
        self.assertEqual(resumed["executed_steps"][-1], "write_tabs")
        page_data = resumed["report_data"]["pageData"]
        for tab in ("overview", "decode", "secret", "track", "more"):
            self.assertIn(tab, page_data)

    async def test_deep_research_conflict_check_loops_back_to_retrieve(self) -> None:
        from Mojing.subagent.deep_report.pipeline import (
            DeepReportStructured,
            ResearchPlan,
            run_deep_research_pipeline,
        )

        store = _InMemoryTaskRowStore()

        async def _fake_rag(_db, query):
            if "替代" in query:
                return ["建议改为温和玻色因或神经酰胺修护"]
            return ["抗老常见成分包括视黄醇/A醇与高浓度水杨酸"]

        async def _fake_invoke_structured(model, schema_cls, messages):
            del model, messages
            if schema_cls is ResearchPlan:
                return ResearchPlan(sub_questions=["抗老淡纹成分推荐"], safety_constraints=[])
            return DeepReportStructured(
                title="孕期抗老安全方案",
                summary="避开维A酸与A醇",
                overallScore=85,
                signalNames=["温和抗老"],
                bannerText="孕期安全优先",
                radarDimensions=[
                    {"dimensionCode": "tone_evenness", "name": "肤色均匀", "score": 82, "level": "良好", "status": "稳定", "coreMetric": "82", "imageDesc": "均匀"},
                    {"dimensionCode": "oil_water_balance", "name": "水油平衡", "score": 80, "level": "良好", "status": "稳定", "coreMetric": "80", "imageDesc": "平衡"},
                    {"dimensionCode": "texture_smoothness", "name": "细腻度", "score": 85, "level": "良好", "status": "稳定", "coreMetric": "85", "imageDesc": "细腻"},
                    {"dimensionCode": "firmness_antiaging", "name": "紧致度", "score": 84, "level": "良好", "status": "稳定", "coreMetric": "84", "imageDesc": "紧致"},
                    {"dimensionCode": "barrier_health", "name": "屏障健康", "score": 86, "level": "良好", "status": "稳定", "coreMetric": "86", "imageDesc": "健康"},
                ],
                signals=[{"name": "温和抗老", "areas": ["眼周"]}],
                contentMarkdown="## 孕期抗老\n使用温和保湿。",
            )

        with (
            patch("Mojing.subagent.deep_report.pipeline._retrieve_rag_chunks", side_effect=_fake_rag),
            patch("Mojing.subagent.deep_report.pipeline._invoke_structured", side_effect=_fake_invoke_structured),
            patch("Mojing.subagent.deep_report.pipeline.build_deep_research_graph", side_effect=AssertionError("must not invoke LangGraph")),
        ):
            res = await run_deep_research_pipeline(
                task_id="dr_conflict_1",
                user_id="00000000-0000-0000-0000-000000000001",
                topic="抗老淡纹",
                user_md="孕期第12周，希望淡纹抗老",
                db=None,
                llm=object(),
                task_row_store=store,
            )
        steps = res["executed_steps"]
        self.assertEqual(steps.count("retrieve"), 2)
        self.assertEqual(steps.count("conflict_check"), 2)
        self.assertTrue(any("孕期/哺乳期档案与检索成分" in c for c in res.get("conflict_items") or []))
        self.assertTrue(any("孕" in c for c in res.get("reconciled_constraints") or []))

    async def test_skin_diary_4step_task_row_resume(self) -> None:
        from Mojing.subagent.skin_diary.pipeline import run_skin_diary_pipeline

        store = _InMemoryTaskRowStore()
        res = await run_skin_diary_pipeline(
            task_id="sd_task_1",
            user_id="00000000-0000-0000-0000-000000000001",
            diary_date="2026-11-20",
            user_md="敏感肌，对酒精泛红",
            task_row_store=store,
        )
        self.assertEqual(res["executed_steps"], ["plan", "retrieve", "conflict_check", "write_tabs"])
        diary = res["diary_data"]
        for key in ("diary_id", "diary_date", "summary", "morning_routine_json", "evening_routine_json", "skincare_tips_json"):
            self.assertIn(key, diary)
        self.assertNotIn("SKIN_DIARY_TODO", diary)
