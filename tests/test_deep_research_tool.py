"""Tests for DeepResearchTool idempotency behavior."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta

from Mojing.runtime.task_types import MojingTaskType
from Mojing.tools.deep_research import DeepResearchTool
from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import ToolResult


class _DocRepo:
    async def get(self, tenant_key: str, name: str) -> str:
        return "用户画像"


class _RuntimeTaskRepo:
    def __init__(self, latest=None) -> None:
        self.latest = latest

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        return self.latest


class DeepResearchToolTest(unittest.IsolatedAsyncioTestCase):
    def _tool(self, latest=None) -> DeepResearchTool:
        tool = DeepResearchTool(
            endpoint_url="http://example.invalid/deep",
            document_repo=_DocRepo(),  # type: ignore[arg-type]
            runtime_task_repo=_RuntimeTaskRepo(latest),  # type: ignore[arg-type]
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1", query="帮我生成报告")
        return tool

    async def test_recent_success_dedupes_with_time_estimate(self) -> None:
        latest = {
            "status": "succeeded",
            "created_at": (datetime.utcnow() - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S"),
        }

        result = await self._tool(latest).prepare_task()

        self.assertIsInstance(result, ToolResult)
        payload = json.loads(result.content)
        self.assertEqual(payload["action"], "deduped")
        self.assertEqual(payload["source"], "time_estimate")
        self.assertEqual(payload["phase"], "in_progress")

    async def test_failed_latest_allows_new_task(self) -> None:
        latest = {
            "status": "failed",
            "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        }

        result = await self._tool(latest).prepare_task()

        self.assertIsInstance(result, TaskEnvelope)
        self.assertEqual(result.task_type, MojingTaskType.DEEP_RESEARCH)
        self.assertEqual(result.payload["trace_id"], result.trace_id)

    async def test_payload_uses_origin_session_from_main_agent_dispatch(self) -> None:
        tool = DeepResearchTool(
            endpoint_url="http://example.invalid/deep",
            document_repo=_DocRepo(),  # type: ignore[arg-type]
            runtime_task_repo=_RuntimeTaskRepo({"status": "failed"}),  # type: ignore[arg-type]
        )
        tool.set_context(
            tenant_key="334",
            session_key="deep_report:334",
            origin_session_key="main:session_334_1777472228080_CknLvH",
            query="帮我生成报告",
        )

        result = await tool.prepare_task()

        self.assertIsInstance(result, TaskEnvelope)
        self.assertEqual(result.session_key, "deep_report:334")
        self.assertEqual(result.payload["session_id"], "main:session_334_1777472228080_CknLvH")

    async def test_durable_result_guides_second_react_turn(self) -> None:
        task = await self._tool().prepare_task()
        self.assertIsInstance(task, TaskEnvelope)

        result = self._tool().durable_result(task, "queue-1")
        payload = json.loads(result.content)

        self.assertEqual(payload["action"], "triggered")
        self.assertEqual(payload["estimated_minutes"], 10)
        self.assertIn("我的报告", payload["where"])
        self.assertIn("message_focus", payload)


if __name__ == "__main__":
    unittest.main()
