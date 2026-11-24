"""Local skin-diary generation persists backend.skin_diaries and leaves task status single-written by OutboxDispatcher."""

from __future__ import annotations

import asyncio
import unittest
import uuid
from typing import Any

from Mojing.runtime.executors.skin_diary import make_skin_diary_generation_executor
from Mojing.runtime.outbox import OutboxDispatcher


class _Step:
    def __init__(self, title: str, desc: str) -> None:
        self.title = title
        self.desc = desc


class _Diary:
    state = "stable"
    stateLabel = "今日状态稳定！"
    summary = "今日肤况稳定，先保湿。"
    chips = ["保湿"]
    morningSteps = [_Step("洁面", "温水")]
    eveningSteps = [_Step("修护", "薄涂")]


class _Conn:
    def __init__(self) -> None:
        self.statements: list[tuple[object, ...]] = []

    async def fetchrow(self, *args: object) -> None:
        self.statements.append(args)
        return None

    async def execute(self, *args: object) -> None:
        self.statements.append(args)


class _Acquire:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _Conn:
        return self._conn

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _DB:
    def __init__(self) -> None:
        self.conn = _Conn()

    def acquire(self) -> _Acquire:
        return _Acquire(self.conn)


class _Repo:
    def __init__(self, db: _DB) -> None:
        self._db = db
        self.succeeded = False
        self.failed_errors: list[str] = []

    async def mark_succeeded(self, *_args: object, **_kwargs: object) -> None:
        self.succeeded = True

    async def mark_failed(self, _task_id: str, error: str = "", **_kwargs: object) -> None:
        self.failed_errors.append(error)

    async def revert_to_queued(self, _task_id: str, **_kwargs: object) -> None:
        return None


class LocalSkinDiaryPersistTest(unittest.TestCase):
    def test_disabled_mq_inserts_local_diary_row(self) -> None:
        async def generate(**_kwargs: object) -> _Diary:
            return _Diary()

        user_id = str(uuid.uuid4())
        db = _DB()
        repo = _Repo(db)
        execute = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=repo,
            diary_generator=generate,
        )
        dispatcher = OutboxDispatcher(repo=repo, executors={"skin_diary_generation": execute})
        ok = asyncio.run(dispatcher.dispatch_record({
            "task_id": "t_sd_ok",
            "task_type": "skin_diary_generation",
            "payload_json": {"diary_date": "2026-11-17", "tenant_key": user_id},
            "tenant_key": user_id,
            "session_key": f"skin_diary:{user_id}",
            "attempt": 1,
            "max_attempts": 3,
        }))

        self.assertTrue(ok)
        self.assertTrue(repo.succeeded)
        inserts = [call for call in db.conn.statements if "INSERT INTO backend.skin_diaries" in str(call[0])]
        self.assertEqual(len(inserts), 1)
        self.assertIn("2026-11-17", inserts[0])
        self.assertIn("今日肤况稳定，先保湿。", inserts[0])

    def test_persist_failure_is_not_a_finished_diary(self) -> None:
        async def generate(**_kwargs: object) -> _Diary:
            return _Diary()

        class _FailConn(_Conn):
            async def execute(self, *args: object) -> None:
                if args and "INSERT INTO backend.skin_diaries" in str(args[0]):
                    raise ConnectionError("db down")
                self.statements.append(args)

        user_id = str(uuid.uuid4())
        db = _DB()
        db.conn = _FailConn()
        repo = _Repo(db)
        execute = make_skin_diary_generation_executor(
            mq_submitter=None,
            runtime_task_repo=repo,
            diary_generator=generate,
        )
        from Mojing.runtime.task_protocol import TaskEnvelope

        direct_res = asyncio.run(execute(TaskEnvelope(
            task_id="t_sd_fail",
            task_type="skin_diary_generation",
            payload={"diary_date": "2026-11-17", "tenant_key": user_id},
            stream="skin_diary",
            tenant_key=user_id,
            session_key=f"skin_diary:{user_id}",
        )))
        self.assertEqual(direct_res.status, "failed")
        self.assertIn("不要说今天的日记已经生成", direct_res.summary or "")
        self.assertEqual(repo.failed_errors, [], "Executor itself must not call mark_failed directly")

        dispatcher = OutboxDispatcher(repo=repo, executors={"skin_diary_generation": execute})
        ok = asyncio.run(dispatcher.dispatch_record({
            "task_id": "t_sd_fail",
            "task_type": "skin_diary_generation",
            "payload_json": {"diary_date": "2026-11-17", "tenant_key": user_id},
            "tenant_key": user_id,
            "session_key": f"skin_diary:{user_id}",
            "attempt": 3,
            "max_attempts": 3,
        }))
        self.assertFalse(ok)
        self.assertFalse(repo.succeeded)
        self.assertEqual(repo.failed_errors, ["skin_diary_persist_failed"])

    def test_enriches_bare_chips_with_distinct_zone_crops_and_step_fields(self) -> None:
        import json as _json
        from Mojing.runtime.executors.skin_diary import _enrich_chips_from_recent_findings, _ensure_frontend_step_fields

        class _SignalsConn(_Conn):
            async def fetchrow(self, sql: str, *args: object) -> dict[str, Any] | None:
                self.statements.append((sql, *args))
                if "backend.deep_reports" in sql:
                    return {
                        "signals": [
                            {
                                "name": "黑头",
                                "aiAnalysis": "鼻翼有轻微黑头。",
                                "westernMedicineDetail": "油脂与角质形成脂栓。",
                                "formula": {"western": [{"name": "水杨酸 2%", "step": "鼻部薄涂"}]},
                                "images": [
                                    {"url": "https://cdn.test/crop_nose.jpg", "label": "鼻子"},
                                    {"url": "https://cdn.test/full_face.jpg", "label": "原图"},
                                ],
                            },
                            {
                                "name": "黑眼圈",
                                "aiAnalysis": "眼周轻微色素沉着。",
                                "formula": {"western": [{"name": "咖啡因眼霜", "step": "轻点眼周"}]},
                                "images": [
                                    {"url": "https://cdn.test/crop_nose.jpg", "label": "误重复"},
                                    {"url": "https://cdn.test/crop_eye.jpg", "label": "左眼周"},
                                    {"url": "https://cdn.test/full_face.jpg", "label": "原图"},
                                ],
                            },
                        ]
                    }
                return None

        user_id = str(uuid.uuid4())
        db = _DB()
        db.conn = _SignalsConn()
        chips = asyncio.run(_enrich_chips_from_recent_findings(db=db, user_id=user_id, chips=[{"label": "早睡"}]))
        self.assertEqual(len(chips), 2)
        self.assertEqual(chips[0]["label"], "黑头")
        self.assertEqual(chips[0]["image_urls"], ["https://cdn.test/crop_nose.jpg"])
        self.assertIn("水杨酸 2%", chips[0]["suggestion"])
        self.assertEqual(chips[1]["image_urls"], ["https://cdn.test/crop_eye.jpg"])
        self.assertNotIn("https://cdn.test/full_face.jpg", _json.dumps(chips))

        steps = _ensure_frontend_step_fields([{"title": "温和洁面", "desc": "氨基酸洁面温水洗净"}])
        self.assertEqual(steps[0]["order"], 1)
        self.assertEqual(steps[0]["usage"], "氨基酸洁面温水洗净")
        self.assertTrue(steps[0]["effect"])


if __name__ == "__main__":
    unittest.main()
