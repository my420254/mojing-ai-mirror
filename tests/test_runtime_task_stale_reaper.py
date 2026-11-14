from __future__ import annotations

import unittest
from typing import Any

from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository


class _FakeConnection:
    def __init__(self, fetch_result: list[dict[str, Any]] | None = None) -> None:
        self.fetch_result = fetch_result or []
        self.fetch_calls: list[tuple[str, tuple[object, ...]]] = []
        self.execute_calls: list[tuple[str, tuple[object, ...]]] = []

    async def fetch(self, sql: str, *args: object) -> list[dict[str, Any]]:
        self.fetch_calls.append((sql, args))
        return self.fetch_result

    async def execute(self, sql: str, *args: object) -> str:
        self.execute_calls.append((sql, args))
        return "UPDATE 1"


class _AcquireContext:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> _FakeConnection:
        return self.connection

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeDatabase:
    def __init__(self, fetch_result: list[dict[str, Any]] | None = None) -> None:
        self.connection = _FakeConnection(fetch_result)

    def acquire(self) -> _AcquireContext:
        return _AcquireContext(self.connection)


class PostgresRuntimeTaskReaperTest(unittest.IsolatedAsyncioTestCase):
    async def test_fail_stale_tasks_returns_zero_when_no_stale_tasks(self) -> None:
        db = _FakeDatabase(fetch_result=[])
        repo = PostgresRuntimeTaskRepository(db)  # type: ignore[arg-type]

        count = await repo.fail_stale_tasks(max_age_s=600)

        self.assertEqual(count, 0)
        self.assertEqual(len(db.connection.fetch_calls), 1)
        self.assertEqual(len(db.connection.execute_calls), 0)

    async def test_fail_stale_tasks_marks_failed_and_inserts_event(self) -> None:
        mock_task = {
            "task_id": "task_stale_001",
            "status": "wait_external",
            "user_id": "usr_test",
            "trace_id": "tr_123",
            "external_task_id": "ext_999",
            "external_service": "volcengine",
        }
        db = _FakeDatabase(fetch_result=[mock_task])
        repo = PostgresRuntimeTaskRepository(db)  # type: ignore[arg-type]

        count = await repo.fail_stale_tasks(
            max_age_s=300,
            statuses=("wait_external",),
            tenant_key="usr_test",
            task_types=("image_analysis",),
        )

        self.assertEqual(count, 1)

        # 检查查询 SQL 构造
        fetch_sql, fetch_args = db.connection.fetch_calls[0]
        self.assertIn("status = ANY($1::text[])", fetch_sql)
        self.assertIn("user_id = $3", fetch_sql)
        self.assertIn("task_type = ANY($4::text[])", fetch_sql)
        self.assertEqual(fetch_args[0], ["wait_external"])
        self.assertEqual(fetch_args[2], "usr_test")
        self.assertEqual(fetch_args[3], ["image_analysis"])

        # 检查 UPDATE 状态与 last_error
        update_sql, update_args = db.connection.execute_calls[0]
        self.assertIn("UPDATE agent.agent_runtime_tasks", update_sql)
        self.assertIn("SET status = 'failed'", update_sql)
        self.assertIn("task_stale_001", update_args[1])

        # 检查写入流水事件 agent.agent_runtime_task_events
        event_sql, event_args = db.connection.execute_calls[1]
        self.assertIn("INSERT INTO agent.agent_runtime_task_events", event_sql)
        self.assertIn("timeout", event_sql)
        self.assertEqual(event_args[1], "task_stale_001")
        self.assertEqual(event_args[3], "wait_external")  # from_status
        self.assertIn("TIMEOUT", event_args[7])  # error_message


if __name__ == "__main__":
    unittest.main()
