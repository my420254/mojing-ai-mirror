from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.context.types import ToolCall  # noqa: E402
from Mojing.tools.base import ToolResult  # noqa: E402
from Mojing.tools.registry import ToolRegistry  # noqa: E402
from Mojing.utils.cron_time import now_local  # noqa: E402


class _AsyncInterleavingCronRepo:
    """In-memory transactional cron repo yielding on every await to expose races."""

    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []
        self._seq = 0

    async def add(
        self,
        *,
        tenant_key: str,
        session_key: str,
        cron_type: str,
        task: str,
        run_at: datetime,
        cron_expr: str | None = None,
        interval_s: int | None = None,
    ) -> str:
        await asyncio.sleep(0.005)
        for j in self.jobs:
            if (
                j["tenant_key"] == tenant_key
                and j["cron_type"] == cron_type
                and j["task"] == task
                and j["cron_expr"] == cron_expr
                and j["interval_s"] == interval_s
                and (cron_type != "once" or j["run_at"] == run_at)
            ):
                return j["id"]
        self._seq += 1
        jid = f"job-{self._seq}"
        self.jobs.append(
            {
                "id": jid,
                "tenant_key": tenant_key,
                "session_key": session_key,
                "cron_type": cron_type,
                "task": task,
                "run_at": run_at,
                "cron_expr": cron_expr,
                "interval_s": interval_s,
            }
        )
        return jid

    async def list_by_tenant(self, tenant_key: str) -> list[dict[str, Any]]:
        await asyncio.sleep(0.002)
        return [
            {
                "id": j["id"],
                "cron_type": j["cron_type"],
                "cron_expr": j["cron_expr"],
                "interval_s": j["interval_s"],
                "run_at": j["run_at"].strftime("%Y-%m-%d %H:%M:%S"),
                "task": j["task"],
            }
            for j in self.jobs
            if j["tenant_key"] == tenant_key
        ]

    async def remove(self, job_id: str, tenant_key: str = "") -> bool:
        await asyncio.sleep(0.002)
        for idx, j in enumerate(self.jobs):
            if j["id"] == job_id and j["tenant_key"] == tenant_key:
                self.jobs.pop(idx)
                return True
        return False


class TestCronScheduleAndInjectedArgs(unittest.IsolatedAsyncioTestCase):
    async def test_injected_args_hidden_from_llm_and_eval_schemas(self) -> None:
        from Mojing.tools.cron_tools import CronListTool, CronRemoveTool, CronScheduleTool
        from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
        from Mojing.tools.weather import QueryWeatherTool
        from eval._schemas import load_tools

        repo = _AsyncInterleavingCronRepo()
        tools = [
            CronScheduleTool(repo),  # type: ignore[arg-type]
            CronListTool(repo),  # type: ignore[arg-type]
            CronRemoveTool(repo),  # type: ignore[arg-type]
            QueryWeatherTool(),
            SearchSkincareKnowledgeTool(db=None),  # type: ignore[arg-type]
        ]
        for tool in tools:
            schema_props = tool.to_openai_schema()["function"]["parameters"].get("properties", {})
            raw_props = (tool.parameters or {}).get("properties", {})
            for secret_key in ("tenant_key", "session_key"):
                self.assertNotIn(secret_key, schema_props, f"{tool.name} leaked {secret_key} in OpenAI schema")
                self.assertNotIn(secret_key, raw_props, f"{tool.name} leaked {secret_key} in tool.parameters")

        eval_tools = {t["function"]["name"]: t["function"]["parameters"] for t in load_tools()}
        self.assertIn("cron_schedule", eval_tools)
        for legacy in ("cron_add_once", "cron_add_interval", "cron_add_cron"):
            self.assertNotIn(legacy, eval_tools)
        for name, params in eval_tools.items():
            props = params.get("properties", {})
            self.assertNotIn("tenant_key", props, f"eval schema {name} leaked tenant_key")
            self.assertNotIn("session_key", props, f"eval schema {name} leaked session_key")

    async def test_llm_cannot_spoof_tenant_key_and_concurrent_shared_instance_isolated(self) -> None:
        from Mojing.tools.cron_tools import CronListTool, CronRemoveTool, CronScheduleTool

        repo = _AsyncInterleavingCronRepo()
        shared_schedule = CronScheduleTool(repo)  # type: ignore[arg-type]
        shared_list = CronListTool(repo)  # type: ignore[arg-type]
        shared_remove = CronRemoveTool(repo)  # type: ignore[arg-type]

        registry = ToolRegistry()
        registry.register(shared_schedule)
        registry.register(shared_list)
        registry.register(shared_remove)

        # Spoof attempt: attacker passes tenant_key/session_key in arguments
        spoof_res = await registry.execute(
            ToolCall(
                id="spoof1",
                name="cron_schedule",
                arguments={
                    "task": "敷面膜",
                    "mode": "interval",
                    "interval_s": 3600,
                    "tenant_key": "victim_tenant",
                    "session_key": "main:victim_tenant",
                },
            ),
            runtime_context={"tenant_key": "attacker_tenant", "session_key": "main:attacker_tenant"},
        )
        self.assertTrue(spoof_res.ok, spoof_res.content)
        self.assertEqual([j["tenant_key"] for j in repo.jobs], ["attacker_tenant"])
        self.assertEqual([j["session_key"] for j in repo.jobs], ["main:attacker_tenant"])

        # Concurrent shared-instance invocations across 8 distinct tenants via ToolRegistry
        async def _worker(idx: int) -> None:
            t_key = f"tenant_{idx}"
            s_key = f"main:{t_key}"
            add_r = await registry.execute(
                ToolCall(
                    id=f"c_add_{idx}",
                    name="cron_schedule",
                    arguments={"task": f"task_for_{t_key}", "mode": "interval", "interval_s": 120 + idx},
                ),
                runtime_context={"tenant_key": t_key, "session_key": s_key},
            )
            self.assertTrue(add_r.ok, add_r.content)
            list_r = await registry.execute(
                ToolCall(id=f"c_list_{idx}", name="cron_list", arguments={}),
                runtime_context={"tenant_key": t_key, "session_key": s_key},
            )
            payload = json.loads(list_r.content)
            tasks = [item["task"] for item in payload["jobs"]]
            self.assertEqual(tasks, [f"task_for_{t_key}"])
            jid = payload["jobs"][0]["id"]
            rm_r = await registry.execute(
                ToolCall(id=f"c_rm_{idx}", name="cron_remove", arguments={"job_id": jid}),
                runtime_context={"tenant_key": t_key, "session_key": s_key},
            )
            self.assertTrue(rm_r.ok, rm_r.content)

        await asyncio.gather(*(_worker(i) for i in range(8)))
        # Only attacker_tenant's initial job remains
        self.assertEqual([j["tenant_key"] for j in repo.jobs], ["attacker_tenant"])

    async def test_cron_schedule_boundary_validation_matrix(self) -> None:
        from Mojing.tools.cron_tools import CronScheduleTool

        repo = _AsyncInterleavingCronRepo()
        reg = ToolRegistry()
        reg.register(CronScheduleTool(repo))  # type: ignore[arg-type]
        ctx = {"tenant_key": "u1", "session_key": "main:u1"}

        now = now_local()
        past_str = (now - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")
        bad_calls = [
            {"task": "   ", "mode": "interval", "interval_s": 60},
            {"task": "x", "mode": "once", "run_at": past_str},
            {"task": "x", "mode": "once", "run_at": "2026-11-05"},
            {"task": "x", "mode": "once", "run_at": "2099-01-01T08:00:00", "interval_s": 60},
            {"task": "x", "mode": "interval", "interval_s": 0},
            {"task": "x", "mode": "interval", "interval_s": -1},
            {"task": "x", "mode": "interval", "interval_s": True},
            {"task": "x", "mode": "interval", "interval_s": 400 * 86400},
            {"task": "x", "mode": "interval", "interval_s": 60, "cron_expr": "0 8 * * *"},
            {"task": "x", "mode": "cron", "cron_expr": "0 8 * *"},
            {"task": "x", "mode": "cron", "cron_expr": "0 0 8 * * *"},
            {"task": "x", "mode": "cron", "cron_expr": "99 8 * * *"},
        ]
        for idx, args in enumerate(bad_calls):
            res = await reg.execute(
                ToolCall(id=f"bad_{idx}", name="cron_schedule", arguments=args),
                runtime_context=ctx,
            )
            self.assertFalse(res.ok, f"Expected fail closed for args={args}, got: {res.content}")
        self.assertEqual(repo.jobs, [], "Failed cron calls must never insert rows")

        # Valid ISO timezone-aware once schedule -> converted cleanly to Beijing naive datetime
        tz_future = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        ok_once = await reg.execute(
            ToolCall(id="ok_tz", name="cron_schedule", arguments={"task": "涂防晒", "mode": "once", "run_at": tz_future}),
            runtime_context=ctx,
        )
        self.assertTrue(ok_once.ok, ok_once.content)
        self.assertEqual(repo.jobs[0]["cron_type"], "once")

        # Valid cron mode
        ok_cron = await reg.execute(
            ToolCall(id="ok_cron", name="cron_schedule", arguments={"task": "晚间护肤", "mode": "cron", "cron_expr": "0 21 * * 1-5"}),
            runtime_context=ctx,
        )
        self.assertTrue(ok_cron.ok, ok_cron.content)
        self.assertEqual(repo.jobs[1]["cron_type"], "cron")

    def test_eval_scoring_accepts_consolidated_cron_schedule_with_exact_mode(self) -> None:
        from eval.scoring import judge_tool_turn

        class _Call:
            def __init__(self, name: str, arguments: dict[str, Any]) -> None:
                self.name = name
                self.arguments = arguments

        ok, msg = judge_tool_turn(
            expected_tool="cron_add_once",
            tool_calls=[_Call("cron_schedule", {"mode": "once", "task": "防晒", "run_at": "2026-11-05T08:00"})],
            expected_params={"task": "防晒", "run_at": "2026-11-05T08:00"},
            exact_tools=True,
        )
        self.assertTrue(ok, msg)

        wrong_mode, _ = judge_tool_turn(
            expected_tool="cron_add_cron",
            tool_calls=[_Call("cron_schedule", {"mode": "interval", "task": "防晒", "interval_s": 86400})],
            expected_params={},
        )
        self.assertFalse(wrong_mode)

    @settings(max_examples=40, deadline=None)
    @given(
        bad_interval=st.one_of(
            st.integers(max_value=0),
            st.integers(min_value=365 * 86400 + 1, max_value=10**9),
            st.booleans(),
        ),
        blank_task=st.text(alphabet=" \t\n\r", min_size=0, max_size=8),
    )
    def test_property_invalid_interval_or_blank_task_never_writes(
        self,
        bad_interval: int | bool,
        blank_task: str,
    ) -> None:
        from Mojing.tools.cron_tools import CronScheduleTool

        async def _run() -> None:
            repo = _AsyncInterleavingCronRepo()
            tool = CronScheduleTool(repo)  # type: ignore[arg-type]
            r1 = await tool.execute(
                task="喝水",
                mode="interval",
                interval_s=bad_interval,
                tenant_key="u_prop",
                session_key="main:u_prop",
            )
            self.assertFalse(r1.ok)
            r2 = await tool.execute(
                task=blank_task,
                mode="interval",
                interval_s=60,
                tenant_key="u_prop",
                session_key="main:u_prop",
            )
            self.assertFalse(r2.ok)
            self.assertEqual(repo.jobs, [])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
