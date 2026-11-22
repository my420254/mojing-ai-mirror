"""A failed local deep-report write must not be reported as generated."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from Mojing.runtime.executors.deep_report import make_deep_research_executor
from Mojing.runtime.outbox import OutboxDispatcher
from Mojing.runtime.task_protocol import TaskEnvelope


class _Repo:
    def __init__(self) -> None:
        self.succeeded = False
        self.failed = ""

    async def mark_succeeded(self, *_args: object, **_kwargs: object) -> None:
        self.succeeded = True

    async def mark_failed(self, _task_id: str, error: str = "", **_kwargs: object) -> None:
        self.failed = error


class DeepReportPersistFailureTest(unittest.TestCase):
    def test_persist_error_is_not_a_finished_report(self) -> None:
        async def failing_post(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("deep_report_persist_failed")

        repo = _Repo()
        execute = make_deep_research_executor(submitter=None, runtime_task_repo=repo)
        with patch("httpx.AsyncClient.post", side_effect=failing_post):
            result = asyncio.run(execute(TaskEnvelope(
                task_type="deep_research",
                payload={"tenant_key": "user-1", "topic": "屏障"},
                stream="background",
                tenant_key="user-1",
            )))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "deep_report_persist_failed")
        self.assertIn("不要说报告已经生成", result.summary or "")
        # Single-Writer: executor does not directly mutate runtime_task_repo
        self.assertFalse(repo.succeeded)
        self.assertEqual(repo.failed, "")

        # OutboxDispatcher is the single writer that records the terminal failure
        dispatcher = OutboxDispatcher(repo=repo, executors={"deep_research": execute})
        with patch("httpx.AsyncClient.post", side_effect=failing_post):
            ok = asyncio.run(dispatcher.dispatch_record({
                "task_id": "t-persist-fail",
                "task_type": "deep_research",
                "tenant_key": "user-1",
                "session_key": "s-1",
                "payload_json": {"tenant_key": "user-1", "topic": "屏障"},
                "attempt": 3,
                "max_attempts": 3,
            }))
        self.assertFalse(ok)
        self.assertFalse(repo.succeeded)
        self.assertEqual(repo.failed, "deep_report_persist_failed")


if __name__ == "__main__":
    unittest.main()
