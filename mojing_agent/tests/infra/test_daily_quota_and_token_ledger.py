from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import unittest
import uuid

from Mojing.harness.readiness.image_analysis import ImageAnalysisReadiness
from Mojing.infra.daily_quota_ledger import (
    DailyQuotaService,
    PgTokenLedger,
    beijing_natural_date,
    compute_token_cost,
)
from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool


class _FakeQuotaRedis:
    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        val = self._counts.get(key)
        return str(val) if val is not None else None

    async def incr(self, key: str) -> int:
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]

    async def decr(self, key: str) -> int:
        self._counts[key] = self._counts.get(key, 0) - 1
        return self._counts[key]

    async def expire(self, key: str, ttl: int) -> bool:
        del key, ttl
        return True


class _FailingQuotaRedis:
    async def get(self, key: str) -> str | None:
        del key
        raise ConnectionError("redis down")

    async def incr(self, key: str) -> int:
        del key
        raise ConnectionError("redis down")


class _EmptyImageRepo:
    async def find_latest_job(self, tenant_key: str):
        del tenant_key
        return None

    async def get_latest(self, tenant_key: str):
        del tenant_key
        return None


class _EmptyTaskRepo:
    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        del tenant_key, task_type
        return None


class DailyQuotaAndTokenLedgerTests(unittest.IsolatedAsyncioTestCase):
    def test_beijing_natural_date_boundary(self) -> None:
        # UTC 2026-11-17 15:59:59 -> Beijing 2026-11-17 23:59:59
        before_midnight = datetime(2026, 11, 17, 15, 59, 59, tzinfo=timezone.utc)
        # UTC 2026-11-17 16:00:00 -> Beijing 2026-11-18 00:00:00
        after_midnight = datetime(2026, 11, 17, 16, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(beijing_natural_date(before_midnight), "2026-11-17")
        self.assertEqual(beijing_natural_date(after_midnight), "2026-11-18")

    async def test_skin_analysis_daily_limit_8_rejects_9th_before_model(self) -> None:
        quota = DailyQuotaService(redis_client=_FakeQuotaRedis())
        readiness = ImageAnalysisReadiness(
            image_repo=_EmptyImageRepo(),
            runtime_task_repo=_EmptyTaskRepo(),
        )
        readiness._quota_service = quota

        for i in range(8):
            dec = await readiness.check_analyze_image_submission("tenant-q1")
            self.assertTrue(dec.allowed, f"call {i+1} should be allowed")

        dec9 = await readiness.check_analyze_image_submission("tenant-q1")
        self.assertFalse(dec9.allowed)
        self.assertEqual(dec9.reason, "skin_analysis_daily_quota_exceeded")
        self.assertEqual(dec9.facts["daily_limit"], 8)

    async def test_cabinet_research_daily_limit_20_rejects_21st(self) -> None:
        quota = DailyQuotaService(redis_client=_FakeQuotaRedis())
        submitted: list[object] = []

        async def _submit_ok(env):
            submitted.append(env)
            return "q-ok"

        tool = MutateSkincareCabinetTool(
            cabinet_repo=object(),
            image_repo=_EmptyImageRepo(),
            runtime_task_repo=_EmptyTaskRepo(),
            runtime_services=type("_RT", (), {"submit_task": staticmethod(_submit_ok)})(),
            quota_service=quota,
        )

        for i in range(20):
            res = await tool.execute(
                action="research_and_add",
                brand="Brand",
                product_name=f"Prod {i}",
                tenant_key="tenant-q2",
                session_key="main:tenant-q2",
            )
            self.assertTrue(res.ok, f"call {i+1} unexpectedly rejected: {res.content}")

        self.assertEqual(len(submitted), 20)
        res21 = await tool.execute(
            action="research_and_add",
            brand="Brand",
            product_name="Prod 21",
            tenant_key="tenant-q2",
            session_key="main:tenant-q2",
        )
        payload = json.loads(res21.content)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "quota_exceeded")
        self.assertEqual(payload["daily_limit"], 20)

    async def test_daily_quota_rejects_when_redis_none_or_incr_fails(self) -> None:
        no_redis_quota = DailyQuotaService(redis_client=None)
        dec_none = await no_redis_quota.check_and_consume(
            kind="skin_analysis",
            tenant_key="tenant-no-redis",
        )
        self.assertFalse(dec_none.allowed)
        self.assertEqual(dec_none.reason, "skin_analysis_quota_redis_unconfigured")

        failing_quota = DailyQuotaService(redis_client=_FailingQuotaRedis())
        dec_err = await failing_quota.check_and_consume(
            kind="cabinet_research",
            tenant_key="tenant-err-redis",
        )
        self.assertFalse(dec_err.allowed)
        self.assertEqual(dec_err.reason, "cabinet_research_quota_redis_error")

    def test_token_cost_returns_none_when_unconfigured_and_computes_when_configured(self) -> None:
        self.assertIsNone(compute_token_cost(prompt_tokens=1000, completion_tokens=500))
        cost = compute_token_cost(
            prompt_tokens=1000,
            completion_tokens=500,
            input_unit_price=0.000001,
            output_unit_price=0.000002,
        )
        self.assertAlmostEqual(cost, 0.002, places=6)

    async def test_live_pg_token_ledger_records_and_cleans_up(self) -> None:
        dsn = os.getenv("AGENT_POSTGRES_DSN", "").strip()
        if not dsn:
            self.skipTest("AGENT_POSTGRES_DSN not set")
        try:
            import asyncpg
        except Exception as exc:
            self.skipTest(f"asyncpg unavailable: {exc}")

        pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=2)
        ledger = PgTokenLedger(pool)
        tid = f"test_task_{uuid.uuid4().hex[:8]}"
        entry = await ledger.record(
            tenant_key="test-ledger-tenant",
            task_id=tid,
            task_type="skin_diary_generation",
            model_name="doubao-seed-2-0-pro",
            prompt_tokens=1200,
            completion_tokens=300,
        )
        try:
            self.assertIsNone(entry["cost_amount"])
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT prompt_tokens, completion_tokens, cost_amount FROM agent.token_ledger WHERE ledger_id = $1",
                    entry["ledger_id"],
                )
                self.assertEqual(row["prompt_tokens"], 1200)
                self.assertEqual(row["completion_tokens"], 300)
                self.assertIsNone(row["cost_amount"])
        finally:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM agent.token_ledger WHERE ledger_id = $1", entry["ledger_id"])
            await pool.close()
