"""Integration test for Multi-Pod concurrency and race-condition safety.

Runs against the real PostgreSQL database (agent.agent_runtime_tasks) to verify:
1. Multi-Pod mutual exclusion: FOR UPDATE SKIP LOCKED guarantees only 1 Pod claims a row.
2. Multi-Pod work-stealing: multiple Pods concurrently claim batches of tasks without duplicates.
3. Zombie Pod crash recovery: Pod that died mid-send is reclaimed after 60s timeout by surviving Pod.
4. Internal task isolation: postprocess, dream, memory tasks are never claimed by Outbox.
"""

from __future__ import annotations

import asyncio
import os
import unittest
import uuid
from typing import Any

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.storage.postgres_database import PostgresDatabase
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository
from Mojing.runtime.outbox import OutboxDispatcher


class MultiPodConcurrencyIntegrationTest(unittest.IsolatedAsyncioTestCase):
    dsn = os.getenv("AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing")

    async def asyncSetUp(self) -> None:
        self.db = PostgresDatabase(dsn=self.dsn, min_size=2, max_size=10)
        await self.db.connect()
        self.repo = PostgresRuntimeTaskRepository(self.db)
        self.created_task_ids: list[str] = []

    async def asyncTearDown(self) -> None:
        # Clean up all created test tasks from the database
        if self.created_task_ids:
            async with self.db.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.agent_runtime_tasks WHERE task_id = ANY($1::text[])",
                    self.created_task_ids,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_runtime_task_events WHERE task_id = ANY($1::text[])",
                    self.created_task_ids,
                )
        await self.db.close()

    def _unique_task_id(self, prefix: str = "test") -> str:
        tid = f"{prefix}-{uuid.uuid4().hex[:8]}"
        self.created_task_ids.append(tid)
        return tid

    async def _insert_task(
        self,
        task_id: str,
        task_type: str,
        *,
        status: str = "queued",
        claimed_by: str | None = None,
        attempt: int = 1,
        max_attempts: int = 3,
        age_seconds: float = 10.0,
    ) -> None:
        async with self.db.acquire() as conn:
            await conn.execute(
                f"""
                INSERT INTO agent.agent_runtime_tasks
                    (task_id, task_type, user_id, tenant_key, session_id,
                     status, attempt, max_attempts, claimed_by,
                     input_json, created_at, updated_at, deleted)
                VALUES
                    ($1, $2, 'test-tenant', 'test-tenant', 'session-1',
                     $3, $4, $5, $6,
                     '{{\"query\": \"test\"}}'::jsonb,
                     now() - ($7 || ' seconds')::interval,
                     now() - ($7 || ' seconds')::interval,
                     false)
                """,
                task_id,
                task_type,
                status,
                attempt,
                max_attempts,
                claimed_by,
                str(float(age_seconds)),
            )

    async def test_multi_pod_race_condition_only_one_pod_wins(self) -> None:
        """场景 1：3 个 Pod 在同一纳秒并发抢占同一条任务，铁证只有 1 个 Pod 抢到并更新为 sending。"""
        task_id = self._unique_task_id("race-task")
        await self._insert_task(task_id, "deep_research", status="queued", age_seconds=10.0)

        # 模拟 3 个不同的 Pod
        pods = ["mojing-pod-alpha", "mojing-pod-beta", "mojing-pod-gamma"]

        async def _claim(pod: str):
            # 每个 Pod 独立通过 repo.claim_outbox_task 进行带条件的行锁更新
            return await self.repo.claim_outbox_task(
                claimed_by=pod,
                task_id=task_id,
            )

        # 并发触发抢占
        results = await asyncio.gather(*[_claim(p) for p in pods])

        # 统计获胜者
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1, "必须且只能有 1 个 Pod 抢到任务！")

        winner_record = winners[0]
        self.assertEqual(winner_record["task_id"], task_id)
        self.assertEqual(winner_record["status"], "sending")
        self.assertIn(winner_record["claimed_by"], pods)
        self.assertEqual(winner_record["attempt"], 2)

        # 验证数据库中的物理行状态
        row = await self.db.fetchrow(
            "SELECT status, claimed_by, attempt FROM agent.agent_runtime_tasks WHERE task_id = $1",
            task_id,
        )
        self.assertEqual(row["status"], "sending")
        self.assertEqual(row["claimed_by"], winner_record["claimed_by"])

    async def test_multi_pod_batch_work_stealing_no_duplicates(self) -> None:
        """场景 2：15 条任务排队，3 个 Pod 循环并发争抢，验证任务被全部瓜分且无任何重复投递。"""
        task_count = 15
        task_ids = [self._unique_task_id(f"batch-{i}") for i in range(task_count)]
        types = ["deep_research", "image_analysis", "skin_diary_generation", "cabinet_product_research"]

        for i, tid in enumerate(task_ids):
            # Use age_seconds=1.0 (< 5.0s default min_queued_age_s of live daemon)
            # so any running background server daemon does not steal test fixtures.
            await self._insert_task(tid, types[i % len(types)], status="queued", age_seconds=1.0)

        dispatched_by_pod: dict[str, list[str]] = {
            "pod-1": [],
            "pod-2": [],
            "pod-3": [],
        }

        async def _pod_worker(pod_name: str):
            dispatcher = OutboxDispatcher(
                repo=self.repo,
                executors={
                    t: lambda task: TaskExecutionResult.wait_external(summary="ok")
                    for t in types
                },
                pod_name=pod_name,
            )
            while True:
                claimed = await self.repo.claim_outbox_task(
                    claimed_by=pod_name,
                    candidate_task_ids=task_ids,
                    min_queued_age_s=0,
                    min_sending_age_s=60,
                )
                if not claimed:
                    break
                dispatched_by_pod[pod_name].append(claimed["task_id"])
                # 标记为 wait_external 模拟处理完成
                await self.repo.mark_wait_external(claimed["task_id"], summary="published")

        # 3 个 Pod 并发争抢
        await asyncio.gather(
            _pod_worker("pod-1"),
            _pod_worker("pod-2"),
            _pod_worker("pod-3"),
        )

        all_claimed = (
            dispatched_by_pod["pod-1"]
            + dispatched_by_pod["pod-2"]
            + dispatched_by_pod["pod-3"]
        )

        # 核心断言：
        # 1. 15 条任务全部被处理
        self.assertEqual(len(all_claimed), task_count)
        # 2. 没有任何任务被重复处理 (集合长度等于列表长度)
        self.assertEqual(len(set(all_claimed)), task_count)
        # 3. 每个 Pod 都有干活 (负载均衡 Work-Stealing)
        for pod_name, claimed_list in dispatched_by_pod.items():
            self.assertGreater(len(claimed_list), 0, f"{pod_name} 必须分到至少一条任务！")

    async def test_zombie_pod_crash_timeout_recovery(self) -> None:
        """场景 3：Pod 抢到任务后在 sending 状态突然挂死（崩溃断电），超时后存活 Pod 自动接盘夺权。"""
        task_id = self._unique_task_id("zombie-task")
        # 模拟 15 秒前由已死节点抢走，但一直停留在 sending (< 60s 避免被后台常驻进程偷走)
        await self._insert_task(
            task_id,
            "deep_research",
            status="sending",
            claimed_by="crashed-dead-pod",
            attempt=1,
            age_seconds=15.0,
        )

        # 存活的健康 Pod 进行抢占 (使用 10s sending 超时阈值测试接盘逻辑)
        alive_pod = "surviving-healthy-pod"
        reclaimed = await self.repo.claim_outbox_task(
            claimed_by=alive_pod,
            candidate_task_ids=[task_id],
            min_queued_age_s=5,
            min_sending_age_s=10,
        )

        self.assertIsNotNone(reclaimed, "超时 60s 的僵尸任务必须被存活 Pod 抢回！")
        self.assertEqual(reclaimed["task_id"], task_id)
        self.assertEqual(reclaimed["claimed_by"], alive_pod)
        self.assertEqual(reclaimed["attempt"], 2)
        self.assertEqual(reclaimed["status"], "sending")

    async def test_internal_tasks_never_claimed_by_outbox(self) -> None:
        """场景 4：内部任务（postprocess, dream, memory_extract）在 queued 状态绝对不会被 Outbox 领走。"""
        internal_ids = [
            self._unique_task_id("internal-postprocess"),
            self._unique_task_id("internal-dream"),
            self._unique_task_id("internal-memory"),
        ]
        await self._insert_task(internal_ids[0], "postprocess", status="queued", age_seconds=20.0)
        await self._insert_task(internal_ids[1], "dream", status="queued", age_seconds=20.0)
        await self._insert_task(internal_ids[2], "memory_extract", status="queued", age_seconds=20.0)

        # Outbox 尝试扫描
        claimed = await self.repo.claim_outbox_task(
            claimed_by="outbox-pod",
            candidate_task_ids=internal_ids,
            min_queued_age_s=0,
            min_sending_age_s=60,
        )
        self.assertIsNone(claimed, "内部任务坚决不能被 Outbox 扫描器认领！")

        # 验证数据库中这三条任务依然好端端地呆在 queued
        rows = await self.db.fetch(
            "SELECT status FROM agent.agent_runtime_tasks WHERE task_id = ANY($1::text[])",
            internal_ids,
        )
        self.assertEqual(len(rows), 3)
        for r in rows:
            self.assertEqual(r["status"], "queued")


if __name__ == "__main__":
    unittest.main()
