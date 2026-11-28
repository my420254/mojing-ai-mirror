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


if __name__ == "__main__":
    unittest.main()
