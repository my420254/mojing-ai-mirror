from __future__ import annotations

import asyncio
import json
import sys
import unittest
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.runtime.executors.skin_diary import make_skin_diary_generation_executor  # noqa: E402
from Mojing.runtime.outbox import OutboxDispatcher  # noqa: E402
from Mojing.runtime.task_protocol import TaskEnvelope  # noqa: E402


class _Step:
    def __init__(self, title: str, desc: str) -> None:
        self.title = title
        self.desc = desc


class _Diary:
    state = "stable"
    stateLabel = "今日状态稳定！"
    summary = "屏障状态良好，早晚精简保湿防晒。"
    chips = ["维稳", "防晒"]
    morningSteps = [_Step("洁面", "氨基酸温水")]
    eveningSteps = [_Step("修护", "神经酰胺面霜")]


class _Acquire:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def __aenter__(self) -> Any:
        return self._conn

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _StatefulPGConn:
    def __init__(self, *, fail_diary_inserts: int = 0) -> None:
        self.fail_diary_inserts = fail_diary_inserts
        self.inserted_diaries: list[tuple[Any, ...]] = []

    async def fetchrow(self, *args: Any) -> None:
        del args
        return None

    async def execute(self, sql: str, *args: Any) -> None:
        if "INSERT INTO backend.skin_diaries" in sql:
            if self.fail_diary_inserts > 0:
                self.fail_diary_inserts -= 1
                raise ConnectionError("pg write transiently unavailable")
            self.inserted_diaries.append((sql, *args))


class _StatefulDB:
    def __init__(self, conn: _StatefulPGConn) -> None:
        self.conn = conn

    def acquire(self) -> _Acquire:
        return _Acquire(self.conn)


class _SpyRuntimeTaskRepo:
    """Tracks EVERY status transition on agent.agent_runtime_tasks to catch split-brain double-writes."""

    def __init__(self, db: _StatefulDB, *, task_id: str, tenant_key: str, diary_date: str = "2026-11-18") -> None:
        self._db = db
        self.mark_succeeded_calls: list[dict[str, Any]] = []
        self.mark_failed_calls: list[dict[str, Any]] = []
        self.reverts: list[str] = []
        self._claim_lock = asyncio.Lock()
        self.record: dict[str, Any] = {
            "task_id": task_id,
            "task_type": "skin_diary_generation",
            "status": "queued",
            "attempt": 0,
            "max_attempts": 3,
            "tenant_key": tenant_key,
            "session_key": f"skin_diary:{tenant_key}",
            "payload_json": {"diary_date": diary_date, "tenant_key": tenant_key},
        }

    async def claim_outbox_task(
        self,
        *,
        claimed_by: str,
        task_id: str | None = None,
        task_types: tuple[str, ...] = (),
        min_queued_age_s: float = 0.0,
        min_sending_age_s: float = 60.0,
    ) -> dict[str, Any] | None:
        del claimed_by, task_types, min_queued_age_s, min_sending_age_s
        async with self._claim_lock:
            if self.record["task_id"] != task_id and task_id is not None:
                return None
            if self.record["status"] != "queued":
                return None
            self.record["status"] = "sending"
            self.record["attempt"] += 1
            return dict(self.record)

    async def revert_to_queued(self, task_id: str, *, error: str = "") -> None:
        assert task_id == self.record["task_id"]
        self.record["status"] = "queued"
        self.record["last_error"] = error
        self.reverts.append(error)

    async def mark_succeeded(
        self,
        task_id: str,
        *,
        summary: str | None = None,
        business_ref_type: str | None = None,
        business_ref_id: str | None = None,
        output_json: dict[str, Any] | None = None,
    ) -> None:
        assert task_id == self.record["task_id"]
        self.record["status"] = "succeeded"
        call = {
            "summary": summary,
            "business_ref_type": business_ref_type,
            "business_ref_id": business_ref_id,
            "output_json": output_json,
        }
        self.mark_succeeded_calls.append(call)

    async def mark_failed(
        self,
        task_id: str,
        *,
        error: str,
        claimed_by: str | None = None,
        summary: str | None = None,
    ) -> None:
        assert task_id == self.record["task_id"]
        self.record["status"] = "failed"
        self.mark_failed_calls.append({"error": error, "claimed_by": claimed_by, "summary": summary})


class _SpyDLQ:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def publish(self, payload: dict[str, Any], *, topic: str, key: str) -> None:
        self.messages.append({"topic": topic, "key": key, "payload": payload})


class _SpyActivations:
    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def enqueue(self, req: Any) -> None:
        self.requests.append(req)


class TestSkinDiarySingleWriter(unittest.IsolatedAsyncioTestCase):
    async def test_executor_never_calls_repo_status_mutators_directly(self) -> None:
        user_id = str(uuid.uuid4())
        task = TaskEnvelope(
            task_id="sd-pure-1",
            task_type="skin_diary_generation",
            payload={"diary_date": "2026-11-18", "tenant_key": user_id},
            stream="skin_diary",
            tenant_key=user_id,
            session_key=f"skin_diary:{user_id}",
        )

        # 1. Success path must NOT call runtime_task_repo.mark_succeeded directly
        ok_db = _StatefulDB(_StatefulPGConn())
        ok_repo = _SpyRuntimeTaskRepo(ok_db, task_id=task.task_id, tenant_key=user_id)
        async def _gen_ok(**_: Any) -> _Diary:
            return _Diary()

        exec_ok = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=ok_repo,
            diary_generator=_gen_ok,
        )
        res_ok = await exec_ok(task)
        self.assertEqual(res_ok.status, "succeeded")
        self.assertEqual(ok_repo.mark_succeeded_calls, [])
        self.assertEqual(ok_repo.mark_failed_calls, [])
        details = res_ok.details or {}
        self.assertEqual(details.get("business_ref_type"), "skin_diary_result")
        self.assertTrue(details.get("business_ref_id"))
        self.assertEqual(details["output_json"]["skinDiary"]["status"], "completed")

        # 2. LLM failure & DB persist failure must NOT call runtime_task_repo.mark_failed directly
        fail_db = _StatefulDB(_StatefulPGConn(fail_diary_inserts=1))
        fail_repo = _SpyRuntimeTaskRepo(fail_db, task_id="sd-pure-2", tenant_key=user_id)
        exec_fail_db = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=fail_repo,
            diary_generator=_gen_ok,
        )
        res_db_fail = await exec_fail_db(task)
        self.assertEqual(res_db_fail.status, "failed")
        self.assertIn("不要说今天的日记已经生成", res_db_fail.summary or "")
        self.assertEqual(fail_repo.mark_failed_calls, [])

        async def _gen_boom(**_: Any) -> _Diary:
            raise RuntimeError("llm down")

        exec_fail_llm = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=fail_repo,
            diary_generator=_gen_boom,
        )
        res_llm_fail = await exec_fail_llm(task)
        self.assertEqual(res_llm_fail.status, "failed")
        self.assertEqual(fail_repo.mark_failed_calls, [])

    async def test_outbox_dispatcher_owns_single_write_retry_dlq_and_metadata(self) -> None:
        user_id = str(uuid.uuid4())
        db = _StatefulDB(_StatefulPGConn(fail_diary_inserts=1))
        repo = _SpyRuntimeTaskRepo(db, task_id="sd-retry-1", tenant_key=user_id)
        dlq = _SpyDLQ()
        acts = _SpyActivations()

        async def _gen_ok(**_: Any) -> _Diary:
            return _Diary()

        executor = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=repo,
            activation_service=acts,
            diary_generator=_gen_ok,
        )
        dispatcher = OutboxDispatcher(
            repo=repo,
            executors={"skin_diary_generation": executor},
            activation_service=acts,
            dlq_publisher=dlq,
            pod_name="pod-a",
        )

        # Attempt 1 hits transient PG failure -> OutboxDispatcher reverts to 'queued' (NOT premature terminal failed!)
        ok_1 = await dispatcher.dispatch_fast_path("sd-retry-1")
        self.assertFalse(ok_1)
        self.assertEqual(repo.record["status"], "queued")
        self.assertEqual(repo.mark_failed_calls, [])
        self.assertEqual(dlq.messages, [])
        self.assertEqual(len(repo.reverts), 1)

        # Attempt 2 succeeds -> single mark_succeeded write with full business_ref & output_json
        ok_2 = await dispatcher.dispatch_fast_path("sd-retry-1")
        self.assertTrue(ok_2)
        self.assertEqual(repo.record["status"], "succeeded")
        self.assertEqual(len(repo.mark_succeeded_calls), 1)
        written = repo.mark_succeeded_calls[0]
        self.assertEqual(written["business_ref_type"], "skin_diary_result")
        self.assertTrue(str(written["business_ref_id"]).startswith("diary_local_"))
        self.assertEqual(written["output_json"]["skinDiary"]["status"], "completed")

        # Exhausted attempts route cleanly to skin_diary.dlq + single mark_failed + failure activation
        db_bad = _StatefulDB(_StatefulPGConn(fail_diary_inserts=10))
        repo_bad = _SpyRuntimeTaskRepo(db_bad, task_id="sd-dlq-1", tenant_key=user_id)
        repo_bad.record["attempt"] = 2  # next claim becomes attempt=3 == max_attempts
        dlq_bad = _SpyDLQ()
        acts_bad = _SpyActivations()
        disp_bad = OutboxDispatcher(
            repo=repo_bad,
            executors={"skin_diary_generation": make_skin_diary_generation_executor(mq_submitter=None, runtime_task_repo=repo_bad, diary_generator=_gen_ok)},
            activation_service=acts_bad,
            dlq_publisher=dlq_bad,
            pod_name="pod-b",
        )
        ok_exhausted = await disp_bad.dispatch_fast_path("sd-dlq-1")
        self.assertFalse(ok_exhausted)
        self.assertEqual(repo_bad.record["status"], "failed")
        self.assertEqual(len(repo_bad.mark_failed_calls), 1)
        self.assertEqual(dlq_bad.messages[0]["topic"], "skin_diary.dlq")
        self.assertEqual(len(acts_bad.requests), 1)

    async def test_concurrent_multi_pod_skin_diary_dispatch_executes_once(self) -> None:
        user_id = str(uuid.uuid4())
        db = _StatefulDB(_StatefulPGConn())
        repo = _SpyRuntimeTaskRepo(db, task_id="sd-race-1", tenant_key=user_id)
        gen_calls = 0

        async def _slow_gen(**_: Any) -> _Diary:
            nonlocal gen_calls
            gen_calls += 1
            await asyncio.sleep(0.02)
            return _Diary()

        executor = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=repo,
            diary_generator=_slow_gen,
        )
        pods = [
            OutboxDispatcher(repo=repo, executors={"skin_diary_generation": executor}, pod_name=f"pod-{i}")
            for i in range(5)
        ]
        outcomes = await asyncio.gather(*(p.dispatch_fast_path("sd-race-1") for p in pods))
        self.assertEqual(sum(1 for x in outcomes if x), 1)
        self.assertEqual(gen_calls, 1)
        self.assertEqual(len(db.conn.inserted_diaries), 1)
        self.assertEqual(len(repo.mark_succeeded_calls), 1)


if __name__ == "__main__":
    unittest.main()
