"""Module 4 P2 运维测试：每日低峰 Dream 定时任务幂等注册、CronScheduler 分发与 DreamAdmissionPolicy 准入控制。"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from Mojing.agent.background.cron_scheduler import (
    DREAM_MAINTENANCE_CRON_EXPR,
    DREAM_MAINTENANCE_SESSION_KEY,
    DREAM_MAINTENANCE_TASK,
    SYSTEM_TENANT_KEY,
    CronScheduler,
    ensure_system_dream_cron_job,
)
from Mojing.dream import DreamAdmissionContext, DreamAdmissionPolicy, DreamCandidate


class DailyDreamCronAndPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_system_dream_cron_job_idempotent_in_live_pg(self) -> None:
        dsn = os.getenv("AGENT_POSTGRES_DSN", "").strip()
        if not dsn:
            env_path = Path(__file__).resolve().parents[2] / ".env"
            if env_path.exists():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("AGENT_POSTGRES_DSN="):
                        dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
        if not dsn:
            self.skipTest("AGENT_POSTGRES_DSN unavailable")

        from Mojing.storage.cron_repo import CronRepository
        from Mojing.storage.postgres_database import PostgresDatabase

        db = PostgresDatabase(dsn=dsn)
        await db.connect()
        try:
            repo = CronRepository(db)
            id1 = await ensure_system_dream_cron_job(repo)
            id2 = await ensure_system_dream_cron_job(repo)
            self.assertEqual(id1, id2)

            async with db.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT cron_job_id, user_id, job_type, status, schedule_expr, payload_json->>'task' AS task
                    FROM agent.agent_cron_jobs
                    WHERE user_id = $1 AND deleted = false
                    """,
                    SYSTEM_TENANT_KEY,
                )
            matching = [r for r in rows if r["task"] == DREAM_MAINTENANCE_TASK]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]["schedule_expr"], DREAM_MAINTENANCE_CRON_EXPR)
            self.assertEqual(matching[0]["status"], "active")
        finally:
            await db.close()

    async def test_cron_scheduler_dispatches_dream_maintenance_and_advances_next_run(self) -> None:
        cron_repo = MagicMock()
        cron_repo.update_next_run = AsyncMock()
        cron_repo.release_claim = AsyncMock()
        cron_repo.mark_done = AsyncMock()
        activation_service = MagicMock()
        activation_service.enqueue = AsyncMock()
        dream_fn = AsyncMock(return_value={"scheduled": 1, "deferred": 0, "noop": 0, "total_tenants": 1})

        scheduler = CronScheduler(
            cron_repo=cron_repo,
            session_store=MagicMock(),
            activation_service=activation_service,
            dream_maintenance_fn=dream_fn,
        )
        job = {
            "id": "job_dream_001",
            "tenant_key": SYSTEM_TENANT_KEY,
            "session_key": DREAM_MAINTENANCE_SESSION_KEY,
            "cron_type": "cron",
            "cron_expr": DREAM_MAINTENANCE_CRON_EXPR,
            "task": DREAM_MAINTENANCE_TASK,
        }
        await scheduler._run_job(job)
        dream_fn.assert_awaited_once()
        activation_service.enqueue.assert_not_awaited()
        cron_repo.update_next_run.assert_awaited_once()
        cron_repo.release_claim.assert_not_awaited()

        # 未注入 dream_maintenance_fn 时显式报错并释放认领锁（禁止静默吞错）
        scheduler_missing = CronScheduler(
            cron_repo=cron_repo,
            session_store=MagicMock(),
            activation_service=activation_service,
            dream_maintenance_fn=None,
        )
        await scheduler_missing._run_job(job)
        cron_repo.release_claim.assert_awaited_once_with("job_dream_001")

    def test_dream_admission_policy_blocks_busy_and_cooldown(self) -> None:
        policy = DreamAdmissionPolicy()
        cand = DreamCandidate(
            tenant_key="u_dream",
            trigger="cron",
            reason="daily_low_peak_dream_cron",
        )
        # 1. 前台会话忙碌 -> 拦截
        d_busy = policy.admit(cand, DreamAdmissionContext(session_busy=True, now_ms=10_000_000))
        self.assertFalse(d_busy.allowed)
        self.assertEqual(d_busy.reason, "session_busy")

        # 2. 冷却期内（<30min）-> 拦截
        d_cool = policy.admit(
            cand,
            DreamAdmissionContext(
                last_succeeded_at_ms=9_900_000,
                min_interval_ms=30 * 60 * 1000,
                now_ms=10_000_000,
            ),
        )
        self.assertFalse(d_cool.allowed)
        self.assertEqual(d_cool.reason, "cooldown")

        # 3. 冷却期已过且空闲 -> 放行
        d_ok = policy.admit(
            cand,
            DreamAdmissionContext(
                last_succeeded_at_ms=1_000_000,
                min_interval_ms=30 * 60 * 1000,
                now_ms=10_000_000,
            ),
        )
        self.assertTrue(d_ok.allowed)
        self.assertEqual(d_ok.reason, "admitted")


if __name__ == "__main__":
    unittest.main()
