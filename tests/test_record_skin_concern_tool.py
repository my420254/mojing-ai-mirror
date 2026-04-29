"""Tests for Skin Diary current-concern recording tool."""

from __future__ import annotations

import json
import sys
import types
import unittest

try:
    import loguru  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
        info=lambda *_, **__: None,
        debug=lambda *_, **__: None,
        warning=lambda *_, **__: None,
        error=lambda *_, **__: None,
    )))

from Mojing.tools.record_skin_concern import RecordSkinConcernTool
from Mojing.storage.skin_diary_concern_repo import SkinDiaryConcernRepository


class _FakeConcernRepo:
    def __init__(self) -> None:
        self.saved: list[dict] = []

    async def upsert(self, tenant_key: str, **kwargs) -> dict:
        item = {"id": 1, "tenant_key": tenant_key, **kwargs}
        self.saved.append(item)
        return item

    async def list_active(self, tenant_key: str, *, limit: int = 5) -> list[dict]:
        del tenant_key, limit
        return list(reversed(self.saved))


class _AsyncContext:
    def __init__(self, value) -> None:
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_):
        return False


class _RecordingCursor:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.lastrowid = 42

    async def execute(self, sql, params=()):
        self.executed.append((sql, tuple(params)))


class _RecordingConnection:
    def __init__(self, cursor: _RecordingCursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return _AsyncContext(self._cursor)


class _RecordingDB:
    def __init__(self) -> None:
        self.cursor = _RecordingCursor()

    def acquire(self):
        return _AsyncContext(_RecordingConnection(self.cursor))


class RecordSkinConcernToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_records_user_claim_and_returns_confirmation_card(self) -> None:
        repo = _FakeConcernRepo()
        tool = RecordSkinConcernTool(repo)  # type: ignore[arg-type]
        tool.set_context(tenant_key="tenant-1")

        result = await tool.execute(
            label="下巴闭口",
            issue_type="闭口",
            body_part="下巴",
            source="user_claim",
            evidence="我的下巴闭口没检测出来",
        )
        payload = json.loads(result.content)

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "current_concern_recorded")
        self.assertEqual(payload["concern"]["label"], "下巴闭口")
        self.assertEqual(payload["card"]["type"], "skin_diary_current_concern_card")
        self.assertEqual(payload["card"]["items"][0]["source"], "user_claim")
        self.assertIn("不作为本次图片检测结论", payload["message_focus"])


class SkinDiaryConcernRepositoryTest(unittest.IsolatedAsyncioTestCase):
    async def test_upsert_uses_atomic_duplicate_key_update(self) -> None:
        db = _RecordingDB()
        repo = SkinDiaryConcernRepository(db)  # type: ignore[arg-type]

        result = await repo.upsert("tenant-1", label=" 下巴闭口 ", issue_type="闭口")
        sql, params = db.cursor.executed[0]

        self.assertEqual(result["id"], 42)
        self.assertEqual(result["active_label_key"], "下巴闭口")
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        self.assertIn("LAST_INSERT_ID(id)", sql)
        self.assertEqual(params[2], "下巴闭口")


if __name__ == "__main__":
    unittest.main()
