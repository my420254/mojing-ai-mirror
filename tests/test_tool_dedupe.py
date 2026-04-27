"""Tests for reusable tool dedupe helpers."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta

from Mojing.runtime.tool_policies import time_window_dedupe


class _Repo:
    def __init__(self, latest):
        self.latest = latest

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        self.last_query = (tenant_key, task_type)
        return self.latest


class TimeWindowDedupeTest(unittest.IsolatedAsyncioTestCase):
    async def test_in_progress_phase_uses_time_estimate_source(self) -> None:
        latest = {
            "status": "succeeded",
            "created_at": (datetime.utcnow() - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S"),
        }

        result = await time_window_dedupe(
            runtime_task_repo=_Repo(latest),  # type: ignore[arg-type]
            tenant_key="tenant-1",
            task_type="deep_research",
            dedupe_window_s=1800,
            estimated_total_min=10,
            in_progress_focus=lambda elapsed, remaining: f"wait {remaining}",
            likely_done_focus=lambda elapsed: "look",
        )

        self.assertIsNotNone(result)
        payload = json.loads(result.content)  # type: ignore[union-attr]
        self.assertEqual(payload["action"], "deduped")
        self.assertEqual(payload["phase"], "in_progress")
        self.assertEqual(payload["source"], "time_estimate")
        self.assertEqual(payload["estimated_remaining_minutes"], 7)

    async def test_likely_done_phase_after_eta(self) -> None:
        latest = {
            "status": "succeeded",
            "created_at": (datetime.utcnow() - timedelta(minutes=12)).strftime("%Y-%m-%d %H:%M:%S"),
        }

        result = await time_window_dedupe(
            runtime_task_repo=_Repo(latest),  # type: ignore[arg-type]
            tenant_key="tenant-1",
            task_type="deep_research",
            dedupe_window_s=1800,
            estimated_total_min=10,
            in_progress_focus=lambda elapsed, remaining: "wait",
            likely_done_focus=lambda elapsed: f"look {elapsed}",
        )

        payload = json.loads(result.content)  # type: ignore[union-attr]
        self.assertEqual(payload["phase"], "likely_done")
        self.assertEqual(payload["source"], "time_estimate")

    async def test_failed_or_expired_does_not_dedupe(self) -> None:
        failed = {
            "status": "failed",
            "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        }
        expired = {
            "status": "succeeded",
            "created_at": (datetime.utcnow() - timedelta(minutes=40)).strftime("%Y-%m-%d %H:%M:%S"),
        }

        for latest in (failed, expired):
            result = await time_window_dedupe(
                runtime_task_repo=_Repo(latest),  # type: ignore[arg-type]
                tenant_key="tenant-1",
                task_type="deep_research",
                dedupe_window_s=1800,
                estimated_total_min=10,
                in_progress_focus=lambda elapsed, remaining: "wait",
                likely_done_focus=lambda elapsed: "look",
            )
            self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
