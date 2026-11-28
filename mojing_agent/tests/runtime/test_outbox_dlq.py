from __future__ import annotations

import asyncio
import json
import unittest

from Mojing.infra.llm_obs import render_prometheus
from Mojing.runtime.kafka.deep_research_contract import DeepResearchStatusConsumer
from Mojing.runtime.kafka.kafka_adapter import KafkaStatusConsumerWorker
from Mojing.runtime.kafka.skin_analysis_contract import SkinAnalysisStatusConsumer
from Mojing.runtime.kafka.skin_diary_contract import SkinDiaryStatusConsumer
from Mojing.runtime.kafka.skincare_cabinet_contract import SkincareCabinetStatusConsumer
from Mojing.runtime.outbox import OUTBOX_DLQ_TOPICS, OutboxDispatcher
from Mojing.runtime.task_protocol import TaskExecutionResult
from Mojing.runtime.task_types import MojingTaskType


class _FakeRepo:
    def __init__(self) -> None:
        self.failed: list[dict] = []
        self.reverted: list[dict] = []

    async def mark_failed(self, task_id: str, *, error: str, claimed_by: str, summary: str) -> None:
        self.failed.append({"task_id": task_id, "error": error, "claimed_by": claimed_by, "summary": summary})

    async def revert_to_queued(self, task_id: str, *, error: str) -> None:
        self.reverted.append({"task_id": task_id, "error": error})

    async def mark_wait_external(self, task_id: str, *, external_job_id: str | None = None, summary: str = "") -> None:
        pass

    async def mark_succeeded(self, task_id: str, *, summary: str = "") -> None:
        pass


class _FakeDlqPublisher:
    def __init__(self) -> None:
        self.published: list[dict] = []

    def publish(self, payload: dict, *, topic: str, key: str) -> None:
        self.published.append({"topic": topic, "key": key, "payload": payload})


class OutboxDlqTests(unittest.TestCase):
    def test_exhausted_attempts_route_each_heavy_task_to_its_dlq_topic(self) -> None:
        async def _run() -> None:
            for task_type, expected_topic in OUTBOX_DLQ_TOPICS.items():
                repo = _FakeRepo()
                dlq = _FakeDlqPublisher()

                async def _boom(_env):
                    raise RuntimeError("kafka broker down")

                dispatcher = OutboxDispatcher(
                    repo=repo,
                    executors={task_type: _boom},
                    dlq_publisher=dlq,
                )
                ok = await dispatcher.dispatch_record(
                    {
                        "task_id": f"task-{task_type}",
                        "task_type": task_type,
                        "tenant_key": "tenant-1",
                        "session_key": "sess-1",
                        "trace_id": "trace-1",
                        "attempt": 3,
                        "max_attempts": 3,
                        "payload_json": {},
                    }
                )
                self.assertFalse(ok)
                self.assertEqual(len(repo.failed), 1)
                self.assertEqual(len(dlq.published), 1)
                self.assertEqual(dlq.published[0]["topic"], expected_topic)
                self.assertEqual(dlq.published[0]["key"], "tenant-1")
                self.assertEqual(dlq.published[0]["payload"]["event_type"], f"{task_type}.dlq")
                self.assertEqual(dlq.published[0]["payload"]["task_id"], f"task-{task_type}")

        asyncio.run(_run())

    def test_non_retryable_failure_routes_to_dlq_immediately(self) -> None:
        async def _run() -> None:
            repo = _FakeRepo()
            dlq = _FakeDlqPublisher()

            async def _non_retryable(_env):
                return TaskExecutionResult(
                    status="failed",
                    summary="bad input",
                    error="invalid image",
                    details={"retryable": False},
                )

            dispatcher = OutboxDispatcher(
                repo=repo,
                executors={str(MojingTaskType.IMAGE_ANALYSIS): _non_retryable},
                dlq_publisher=dlq,
            )
            ok = await dispatcher.dispatch_record(
                {
                    "task_id": "task-img-1",
                    "task_type": str(MojingTaskType.IMAGE_ANALYSIS),
                    "tenant_key": "tenant-2",
                    "attempt": 1,
                    "max_attempts": 3,
                    "payload_json": {},
                }
            )
            self.assertFalse(ok)
            self.assertEqual(len(repo.failed), 1)
            self.assertEqual(len(dlq.published), 1)
            self.assertEqual(dlq.published[0]["topic"], "skin_analysis.dlq")
            self.assertIn("mojing_outbox_dlq_total", render_prometheus())

        asyncio.run(_run())

    def test_kafka_consumer_transient_error_does_not_poison_dedupe_and_respects_terminal_task(self) -> None:
        class _TransientRepo:
            def __init__(self, *, terminal: bool = False) -> None:
                self.calls = 0
                self.terminal = terminal

            async def get(self, _task_id: str) -> dict | None:
                return {"status": "succeeded"} if self.terminal else {"status": "wait_external"}

            async def mark_progress(self, *_args, **_kwargs) -> dict:
                self.calls += 1
                if self.calls == 1:
                    raise TimeoutError("postgres temporary timeout")
                return {"status": "progress"}

        class _FakeKafkaMessage:
            def __init__(self, payload: dict) -> None:
                self._val = json.dumps(payload).encode("utf-8")

            def error(self):
                return None

            def value(self) -> bytes:
                return self._val

            def key(self) -> bytes:
                return b"task-dr-1"

            def headers(self) -> list:
                return [("msg_id", b"msg-retry-1"), ("trace_id", b"tr-1"), ("task_id", b"task-dr-1")]

            def partition(self) -> int:
                return 0

            def offset(self) -> int:
                return 42

        class _FakeConsumerClient:
            def __init__(self, msg: _FakeKafkaMessage) -> None:
                self._msgs = [msg]
                self.committed = 0

            def subscribe(self, _topics: list[str]) -> None:
                pass

            def poll(self, _timeout: float):
                return self._msgs.pop(0) if self._msgs else None

            def commit(self, **_kwargs) -> None:
                self.committed += 1

        async def _run() -> None:
            env = {
                "schema_version": "1.0",
                "msg_id": "msg-retry-1",
                "idempotency_key": "idem-retry-1",
                "trace_id": "tr-1",
                "timestamp": "2026-11-21T10:00:00Z",
                "producer": "deep_research_svc",
                "task_id": "task-dr-1",
                "user_id": "u1",
                "event_type": "deep_research.progress",
                "payload": {
                    "task_id": "task-dr-1",
                    "stage": "writing",
                    "progress_percent": 60,
                    "message": "writing",
                    "updated_at": "2026-11-21T10:00:00Z",
                },
            }
            repo = _TransientRepo()
            status_consumer = DeepResearchStatusConsumer(repo)
            fake_client = _FakeConsumerClient(_FakeKafkaMessage(env))
            dlq = _FakeDlqPublisher()
            worker = KafkaStatusConsumerWorker(
                consumer=fake_client,
                status_consumer_repo=repo,
                status_handler=None,
                topic="deep_research",
                status_consumer=status_consumer,
                dlq_producer=dlq,
            )
            worker.start()
            res = await worker.poll_once()
            # Transient error retried once -> succeeded, committed, not sent to DLQ
            self.assertEqual(res.handled, 1)
            self.assertEqual(res.committed, 1)
            self.assertEqual(res.dlq_diverted, 0)
            self.assertEqual(repo.calls, 2)
            # Subsequent duplicate delivery IS deduplicated cleanly
            dup = await status_consumer.handle_envelope(env)
            self.assertEqual(dup["reason"], "duplicate")

            # Terminal state guard across all 4 consumers
            term_repo = _TransientRepo(terminal=True)
            for consumer, prefix in (
                (DeepResearchStatusConsumer(term_repo), "deep_research"),
                (SkinDiaryStatusConsumer(term_repo), "skin_diary"),
                (SkincareCabinetStatusConsumer(term_repo), "skincare_cabinet"),
                (SkinAnalysisStatusConsumer(term_repo), "skin_analysis"),
            ):
                t_env = {
                    **env,
                    "idempotency_key": f"idem-{prefix}-term",
                    "event_type": f"{prefix}.progress",
                }
                ignored = await consumer.handle_envelope(t_env)
                self.assertEqual(ignored["reason"], "terminal_task")
            self.assertEqual(term_repo.calls, 0)

            prom = render_prometheus()
            self.assertIn("mojing_kafka_consume_retries_total", prom)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
