"""Unit tests for runtime task submission and worker status flow."""

from __future__ import annotations

import sys
import types
import unittest

sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
    info=lambda *_, **__: None,
    debug=lambda *_, **__: None,
    warning=lambda *_, **__: None,
    error=lambda *_, **__: None,
    exception=lambda *_, **__: None,
    critical=lambda *_, **__: None,
)))

from Mojing.runtime.hosting import TaskWorker
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from simpleclaw.runtime.task_queue import InMemoryTaskQueue, RedisTaskQueue
from simpleclaw.runtime.task_state import InMemoryRuntimeTaskStore


class _RecordingTaskStateStore:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def record_queued(
        self,
        task: TaskEnvelope,
        *,
        queue_message_id: str | None = None,
    ) -> None:
        self.events.append({
            "kind": "queued",
            "task_id": task.task_id,
            "attempt": task.attempt,
            "queue_message_id": queue_message_id,
        })

    async def attach_queue_message_id(
        self,
        task: TaskEnvelope,
        queue_message_id: str,
    ) -> None:
        for event in reversed(self.events):
            if event["kind"] == "queued" and event["task_id"] == task.task_id:
                event["queue_message_id"] = queue_message_id
                return

    async def mark_running(
        self,
        task: TaskEnvelope,
        *,
        claimed_by: str,
    ) -> None:
        self.events.append({
            "kind": "running",
            "task_id": task.task_id,
            "attempt": task.attempt,
            "claimed_by": claimed_by,
        })

    async def mark_finished(
        self,
        task: TaskEnvelope,
        result: TaskExecutionResult,
    ) -> None:
        self.events.append({
            "kind": result.status,
            "task_id": task.task_id,
            "attempt": task.attempt,
            "summary": result.summary,
        })

    async def mark_failed(
        self,
        task: TaskEnvelope,
        error: str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
    ) -> None:
        self.events.append({
            "kind": "failed",
            "task_id": task.task_id,
            "attempt": task.attempt,
            "claimed_by": claimed_by,
            "summary": summary,
            "error": error,
        })


class _RecordingActionUsageStore:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    async def incr_submitted(self, tenant_key: str, action_key: str) -> None:
        self.events.append(("submitted", tenant_key, action_key))

    async def incr_succeeded(self, tenant_key: str, action_key: str) -> None:
        self.events.append(("succeeded", tenant_key, action_key))

    async def incr_failed(self, tenant_key: str, action_key: str) -> None:
        self.events.append(("failed", tenant_key, action_key))


class _FailingQueue(InMemoryTaskQueue):
    async def enqueue(self, task: TaskEnvelope) -> str:
        del task
        raise RuntimeError("redis unavailable")


class _FakeRedisClient:
    def __init__(self, *, autoclaim_response=None, readgroup_response=None) -> None:
        self.autoclaim_response = autoclaim_response
        self.readgroup_response = readgroup_response
        self.group_calls: list[dict] = []
        self.autoclaim_calls: list[dict] = []
        self.readgroup_calls: list[dict] = []

    async def xgroup_create(self, **kwargs):
        self.group_calls.append(kwargs)
        return True

    async def xautoclaim(self, **kwargs):
        self.autoclaim_calls.append(kwargs)
        return self.autoclaim_response

    async def xreadgroup(self, **kwargs):
        self.readgroup_calls.append(kwargs)
        return self.readgroup_response


class RuntimeServicesTest(unittest.IsolatedAsyncioTestCase):
    async def test_submit_task_records_queued_state(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
            service_role="test",
        )

        queue_id = await runtime.submit_task(task)
        consumed = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        self.assertEqual(queue_id, "mem-1")
        self.assertEqual(len(consumed), 1)
        self.assertEqual(consumed[0].task.task_id, task.task_id)
        self.assertEqual(state_store.events, [{
            "kind": "queued",
            "task_id": task.task_id,
            "attempt": 0,
            "queue_message_id": "mem-1",
        }])
        self.assertEqual(action_store.events, [("submitted", "tenant-1", "skin_diary.handoff")])

    async def test_submit_task_marks_failed_when_enqueue_fails(self) -> None:
        state_store = _RecordingTaskStateStore()
        runtime = RuntimeServices(
            task_queue=_FailingQueue(),
            task_state_store=state_store,
        )
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
            service_role="test",
        )

        with self.assertRaises(RuntimeError):
            await runtime.submit_task(task)

        self.assertEqual([event["kind"] for event in state_store.events], ["queued", "failed"])
        self.assertEqual(state_store.events[-1]["summary"], "runtime task enqueue failed")


class RuntimeTaskStoreTerminalSafetyTest(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_status_does_not_regress_to_wait_external(self) -> None:
        store = InMemoryRuntimeTaskStore()
        task = TaskEnvelope(
            task_type="image_analysis",
            payload={"tenant_key": "tenant-1"},
            stream="image_analysis",
            tenant_key="tenant-1",
            session_key="main:tenant-1",
        )

        await store.record_queued(task)
        succeeded = await store.mark_succeeded(task, summary="completed")
        late = await store.mark_wait_external(task, summary="late accepted")

        self.assertEqual(succeeded.status, "succeeded")
        self.assertEqual(late.status, "succeeded")
        self.assertEqual(late.summary, "completed")

    async def test_terminal_status_does_not_regress_to_late_failure(self) -> None:
        store = InMemoryRuntimeTaskStore()
        task = TaskEnvelope(
            task_type="skin_diary_generation",
            payload={"tenant_key": "tenant-1"},
            stream="skin_diary",
            tenant_key="tenant-1",
            session_key="main:tenant-1",
        )

        await store.record_queued(task)
        await store.mark_succeeded(task, summary="completed")
        late = await store.mark_failed(task, "late failed", summary="late failure")

        self.assertEqual(late.status, "succeeded")
        self.assertIsNone(late.error)
        self.assertEqual(late.summary, "completed")

    async def test_record_queued_starts_new_attempt_after_terminal_status(self) -> None:
        store = InMemoryRuntimeTaskStore()
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1"},
            stream="postprocess",
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            task_id="task-1",
        )
        retry = TaskEnvelope(
            task_type=task.task_type,
            payload=task.payload,
            stream=task.stream,
            tenant_key=task.tenant_key,
            session_key=task.session_key,
            task_id=task.task_id,
            attempt=1,
        )

        await store.record_queued(task)
        await store.mark_failed(task, "first attempt failed")
        queued = await store.record_queued(retry, summary="retry queued")
        running = await store.mark_running(retry, summary="retry running")

        self.assertEqual(queued.status, "queued")
        self.assertEqual(running.status, "running")
        self.assertEqual(running.summary, "retry running")


class RedisTaskQueueReclaimTest(unittest.IsolatedAsyncioTestCase):
    async def test_socket_timeout_exceeds_block_wait_to_avoid_empty_poll_errors(self) -> None:
        queue = RedisTaskQueue(url="redis://example/0", stream_prefix="test", block_ms=5000)

        self.assertGreater(queue._socket_timeout_s * 1000, queue._block_ms)
        self.assertGreaterEqual(queue._socket_timeout_s, 10.0)

    async def test_consume_reclaims_stale_pending_before_reading_new_messages(self) -> None:
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
        )
        client = _FakeRedisClient(
            autoclaim_response=(
                "0-0",
                [("1700000000000-0", {"payload": task.to_json()})],
                [],
            ),
            readgroup_response=[],
        )
        queue = RedisTaskQueue(
            url="redis://example/0",
            stream_prefix="test",
            claim_min_idle_ms=1234,
        )
        queue._client = client

        messages = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].task.task_id, task.task_id)
        self.assertEqual(len(client.autoclaim_calls), 1)
        self.assertEqual(client.autoclaim_calls[0]["min_idle_time"], 1234)
        self.assertEqual(client.readgroup_calls, [])

    async def test_consume_reads_new_messages_when_no_stale_pending_found(self) -> None:
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
        )
        client = _FakeRedisClient(
            autoclaim_response=("0-0", [], []),
            readgroup_response=[
                ("test:test_stream", [("1700000000001-0", {"payload": task.to_json()})]),
            ],
        )
        queue = RedisTaskQueue(url="redis://example/0", stream_prefix="test")
        queue._client = client

        messages = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].task.task_id, task.task_id)
        self.assertEqual(len(client.autoclaim_calls), 1)
        self.assertEqual(len(client.readgroup_calls), 1)


class TaskWorkerStatusFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_worker_marks_noop_as_terminal_status(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="structured_memory",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
        )
        await runtime.submit_task(task)
        [message] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.noop("no state changes")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"structured_memory": _executor},
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        await worker._handle(message)

        self.assertEqual(
            [event["kind"] for event in state_store.events],
            ["queued", "running", "noop"],
        )
        self.assertEqual(state_store.events[-1]["summary"], "no state changes")
        self.assertEqual(action_store.events, [("submitted", "tenant-1", "skin_diary.handoff")])

    async def test_worker_marks_wait_external_for_async_business_task(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="image_analysis",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
        )
        await runtime.submit_task(task)
        [message] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.wait_external("accepted by upstream")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"image_analysis": _executor},
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        await worker._handle(message)

        self.assertEqual(
            [event["kind"] for event in state_store.events],
            ["queued", "running", "wait_external"],
        )
        self.assertEqual(state_store.events[-1]["summary"], "accepted by upstream")
        self.assertEqual(action_store.events, [("submitted", "tenant-1", "skin_diary.handoff")])

    async def test_worker_requeues_failed_result_with_same_task_id(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
            max_attempts=2,
        )
        await runtime.submit_task(task)
        [message] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.failed("boom", summary="hook failed")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"postprocess": _executor},
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        await worker._handle(message)
        [retried] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        self.assertEqual(retried.task.task_id, task.task_id)
        self.assertEqual(retried.task.attempt, 1)
        self.assertEqual(
            [event["kind"] for event in state_store.events],
            ["queued", "running", "failed", "queued"],
        )
        self.assertEqual(action_store.events, [("submitted", "tenant-1", "skin_diary.handoff")])

    async def test_worker_records_terminal_success_for_action_key(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="subagent_dispatch",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
        )
        await runtime.submit_task(task)
        [message] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.succeeded(summary="handoff completed")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"subagent_dispatch": _executor},
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        await worker._handle(message)

        self.assertEqual(
            action_store.events,
            [
                ("submitted", "tenant-1", "skin_diary.handoff"),
                ("succeeded", "tenant-1", "skin_diary.handoff"),
            ],
        )

    async def test_worker_records_terminal_failure_for_action_key(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        action_store = _RecordingActionUsageStore()
        runtime = RuntimeServices(
            task_queue=queue,
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        task = TaskEnvelope(
            task_type="subagent_dispatch",
            payload={"tenant_key": "tenant-1", "action_key": "skin_diary.handoff"},
            stream="test_stream",
            tenant_key="tenant-1",
            session_key="session-1",
            max_attempts=1,
        )
        await runtime.submit_task(task)
        [message] = await queue.consume(
            "test_stream",
            consumer_group="test",
            consumer_name="tester",
        )

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.failed("boom", summary="handoff failed")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"subagent_dispatch": _executor},
            task_state_store=state_store,
            action_usage_store=action_store,
        )
        await worker._handle(message)

        self.assertEqual(
            action_store.events,
            [
                ("submitted", "tenant-1", "skin_diary.handoff"),
                ("failed", "tenant-1", "skin_diary.handoff"),
            ],
        )

    async def test_redis_task_queue_maxlen_and_poison_pill_xack(self) -> None:
        queue = RedisTaskQueue(url="redis://localhost:6379/0", stream_prefix="mojing:tasks", maxlen=5000)
        fake_client = types.SimpleNamespace(
            xadd_calls=[],
            xack_calls=[],
        )

        async def _fake_xadd(stream, fields, **kwargs):
            fake_client.xadd_calls.append((stream, fields, kwargs))
            return "100-0"

        async def _fake_xack(stream, group, msg_id):
            fake_client.xack_calls.append((stream, group, msg_id))

        fake_client.xadd = _fake_xadd
        fake_client.xack = _fake_xack
        queue._client = fake_client

        # 1. 验证 enqueue 带有 maxlen 和 approximate=True
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "t1"},
            stream="test_stream",
        )
        msg_id = await queue.enqueue(task)
        self.assertEqual(msg_id, "100-0")
        self.assertEqual(len(fake_client.xadd_calls), 1)
        stream_name, fields, kwargs = fake_client.xadd_calls[0]
        self.assertEqual(stream_name, "mojing:tasks:test_stream")
        self.assertEqual(kwargs.get("maxlen"), 5000)
        self.assertTrue(kwargs.get("approximate"))

        # 2. 验证反序列化遇到空负载或坏 JSON 时立即 XACK 毒丸，避免在 PEL 中死循环
        bad_entries = [
            ("bad-1", {}),  # 空 payload
            ("bad-2", {"payload": "invalid-json{{{"}),  # 坏 json
            ("good-1", {"payload": task.to_json()}),
        ]
        deserialized = await queue._deserialize_entries(fake_client, "test_stream", "test_group", bad_entries)
        self.assertEqual(len(deserialized), 1)
        self.assertEqual(deserialized[0].queue_id, "good-1")
        self.assertEqual(
            fake_client.xack_calls,
            [
                ("mojing:tasks:test_stream", "test_group", "bad-1"),
                ("mojing:tasks:test_stream", "test_group", "bad-2"),
            ],
        )

    async def test_task_worker_retry_enqueue_failure_does_not_ack(self) -> None:
        queue = InMemoryTaskQueue()
        state_store = _RecordingTaskStateStore()
        task = TaskEnvelope(
            task_type="postprocess",
            payload={"tenant_key": "t1"},
            stream="test_stream",
            max_attempts=3,
        )
        queue_id = await queue.enqueue(task)
        [message] = await queue.consume("test_stream", consumer_group="test", consumer_name="worker")

        # 模拟队列在入队重试时发生瞬时异常（如 Redis 闪断）
        acked = []
        original_ack = queue.ack

        async def _recording_ack(msg, consumer_group):
            acked.append(msg.queue_id)
            await original_ack(msg, consumer_group=consumer_group)

        queue.ack = _recording_ack

        async def _failing_enqueue(_):
            raise ConnectionError("Redis connection lost during retry enqueue")

        queue.enqueue = _failing_enqueue

        async def _executor(_: TaskEnvelope) -> TaskExecutionResult:
            return TaskExecutionResult.failed("runtime crash")

        worker = TaskWorker(
            queue,
            "test_stream",
            consumer_group="test",
            executors={"postprocess": _executor},
            task_state_store=state_store,
        )

        await worker._handle(message)

        # 关键断言：重试入队失败时，绝对不能 ACK 原消息，必须保留给下一次认领重试（At-Least-Once 保障）
        self.assertEqual(acked, [])



if __name__ == "__main__":
    unittest.main()
