"""Unit tests for Transactional Outbox Dispatcher and Poller."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.task_state import InMemoryRuntimeTaskStore
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.task_queue import InMemoryTaskQueue
from Mojing.runtime.outbox import (
    OUTBOX_TASK_TYPES,
    OutboxDispatcher,
    OutboxPoller,
    task_envelope_from_outbox_record,
)


class _MockActivationService:
    def __init__(self) -> None:
        self.enqueued: list[Any] = []

    async def enqueue(self, request: Any) -> None:
        self.enqueued.append(request)


class OutboxDispatcherUnitTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.store = InMemoryRuntimeTaskStore()
        self.activation = _MockActivationService()
        self.published_events: list[tuple[str, TaskEnvelope]] = []

        async def _mock_executor(task: TaskEnvelope) -> TaskExecutionResult:
            self.published_events.append((task.task_type, task))
            return TaskExecutionResult.wait_external(
                summary=f"{task.task_type}.requested published",
                details={"external_job_id": f"ext-{task.task_id}"},
            )

        self.executors = {
            "deep_research": _mock_executor,
            "image_analysis": _mock_executor,
            "skin_diary_generation": _mock_executor,
            "cabinet_product_research": _mock_executor,
        }
        self.dispatcher = OutboxDispatcher(
            repo=self.store,
            executors=self.executors,
            activation_service=self.activation,
            pod_name="test-pod-1",
        )

    async def test_fast_path_dispatches_and_marks_wait_external(self) -> None:
        task = TaskEnvelope(
            task_id="task-fast-1",
            task_type="deep_research",
            stream="deep_research",
            payload={"tenant_key": "user-1", "query": "深度护肤报告"},
            tenant_key="user-1",
            session_key="session-1",
        )
        await self.store.record_queued(task)

        success = await self.dispatcher.dispatch_fast_path("task-fast-1")
        self.assertTrue(success)

        # 验证 Kafka 模拟发布收到了该事件
        self.assertEqual(len(self.published_events), 1)
        self.assertEqual(self.published_events[0][0], "deep_research")
        self.assertEqual(self.published_events[0][1].task_id, "task-fast-1")

        # 验证数据库状态流转为 wait_external
        record = await self.store.get("task-fast-1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "wait_external")
        self.assertEqual(record.external_job_id, "ext-task-fast-1")

    async def test_polling_dispatches_eligible_queued_task(self) -> None:
        task = TaskEnvelope(
            task_id="task-poll-1",
            task_type="skin_diary_generation",
            stream="skin_diary_generation",
            payload={"tenant_key": "user-2"},
            tenant_key="user-2",
        )
        await self.store.record_queued(task)

        # 模拟已等待超时 (min_queued_age_s=0 允许立即可扫)
        dispatched = await self.dispatcher.poll_and_dispatch_one(
            min_queued_age_s=0,
            min_sending_age_s=60,
        )
        self.assertTrue(dispatched)
        self.assertEqual(len(self.published_events), 1)

        record = await self.store.get("task-poll-1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "wait_external")

    async def test_kafka_failure_reverts_to_queued_under_max_attempts(self) -> None:
        async def _failing_executor(task: TaskEnvelope) -> TaskExecutionResult:
            raise ConnectionError("Kafka broker unreachable")

        self.dispatcher.register_executor("image_analysis", _failing_executor)

        task = TaskEnvelope(
            task_id="task-fail-1",
            task_type="image_analysis",
            stream="image_analysis",
            payload={"tenant_key": "user-3"},
            tenant_key="user-3",
            attempt=1,
            max_attempts=3,
        )
        await self.store.record_queued(task)

        success = await self.dispatcher.dispatch_fast_path("task-fail-1")
        self.assertFalse(success)

        # 验证失败后回滚为 queued，等待下次重试
        record = await self.store.get("task-fail-1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "queued")
        self.assertIn("Kafka broker unreachable", record.error or "")
        self.assertEqual(len(self.activation.enqueued), 0)

    async def test_non_retryable_failure_does_not_requeue(self) -> None:
        async def _blurry_face(_task: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.failed(
                "照片不够清晰",
                summary="照片不够清晰",
                details={"error_code": "INVALID_FACE_IMAGE", "retryable": False},
            )

        self.dispatcher.register_executor("image_analysis", _blurry_face)
        task = TaskEnvelope(
            task_id="task-blur-1",
            task_type="image_analysis",
            stream="image_analysis",
            payload={"tenant_key": "user-blur"},
            tenant_key="user-blur",
            attempt=1,
            max_attempts=3,
        )
        await self.store.record_queued(task)

        success = await self.dispatcher.dispatch_fast_path("task-blur-1")
        self.assertFalse(success)
        record = await self.store.get("task-blur-1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.summary, "outbox dispatch not retryable")
        self.assertEqual(len(self.activation.enqueued), 1)

    async def test_kafka_failure_exhaustion_marks_failed_and_triggers_activation(self) -> None:
        async def _exhausted_executor(task: TaskEnvelope) -> TaskExecutionResult:
            raise ConnectionError("Kafka permanently down")

        self.dispatcher.register_executor("deep_research", _exhausted_executor)

        task = TaskEnvelope(
            task_id="task-exhaust-1",
            task_type="deep_research",
            stream="deep_research",
            payload={"tenant_key": "user-4"},
            tenant_key="user-4",
            attempt=2,
            max_attempts=3,
        )
        await self.store.record_queued(task)
        # claim 会让 attempt 递增到 3 (达到 max_attempts)

        success = await self.dispatcher.dispatch_fast_path("task-exhaust-1")
        self.assertFalse(success)

        record = await self.store.get("task-exhaust-1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.summary, "outbox dispatch exhausted")

        # 验证触发了失败安抚激活事件
        self.assertEqual(len(self.activation.enqueued), 1)
        req = self.activation.enqueued[0]
        self.assertEqual(req.task_id, "task-exhaust-1")
        self.assertEqual(req.activation_kind, "deep_research_failure")
        self.assertEqual(req.tenant_key, "user-4")

    async def test_runtime_services_bypasses_redis_for_outbox_tasks(self) -> None:
        """核心验证：四类出站任务绝对不进 Redis Stream，内部工单继续推入 Redis。"""
        queue = InMemoryTaskQueue()
        services = RuntimeServices(
            task_queue=queue,
            task_state_store=self.store,
            outbox_task_types=OUTBOX_TASK_TYPES,
            outbox_fast_path=self.dispatcher.dispatch_fast_path,
        )

        # 1. 提交出站任务 (deep_research)
        outbox_task = TaskEnvelope(
            task_id="task-outbox-verify",
            task_type="deep_research",
            stream="deep_research",
            payload={"query": "test"},
            tenant_key="user-test",
        )
        qid = await services.submit_task(outbox_task)
        self.assertEqual(qid, "outbox-task-outbox-verify")

        # 验证 Redis/TaskQueue 里没有任何深度分析消息！
        self.assertEqual(len(queue._queues["deep_research"]._queue), 0)

        # 2. 提交内部任务 (memory_extract)
        internal_task = TaskEnvelope(
            task_id="task-internal-verify",
            task_type="memory_extract",
            stream="memory_extract",
            payload={"tenant_key": "user-test"},
            tenant_key="user-test",
        )
        internal_qid = await services.submit_task(internal_task)
        self.assertTrue(internal_qid.startswith("mem-"))

        # 验证内部任务真实进入了队列！
        self.assertEqual(len(queue._queues["memory_extract"]._queue), 1)

    async def test_outbox_poller_lifecycle(self) -> None:
        poller = OutboxPoller(self.dispatcher, poll_interval_s=0.1)
        poller.start()
        self.assertTrue(poller._running)

        await asyncio.sleep(0.05)
        await poller.stop()
        self.assertFalse(poller._running)


if __name__ == "__main__":
    unittest.main()
