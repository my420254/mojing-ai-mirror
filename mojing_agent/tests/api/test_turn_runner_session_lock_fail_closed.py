from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from Mojing.api import turn_runner


class _FakeSessionMgr:
    def get_lock(self, session_key: str) -> asyncio.Lock:
        del session_key
        return asyncio.Lock()


class _FakeRedisLock:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.eval_calls: list[tuple] = []

    async def set(self, key: str, val: str, *, nx: bool = False, ex: int | None = None) -> bool:
        del ex
        if nx and key in self.store:
            return False
        self.store[key] = val
        return True

    async def eval(self, script: str, numkeys: int, key: str, val: str) -> int:
        self.eval_calls.append((script, numkeys, key, val))
        if self.store.get(key) == val:
            self.store.pop(key, None)
            return 1
        return 0


class _FailingRedisLock:
    async def set(self, key: str, val: str, *, nx: bool = False, ex: int | None = None) -> bool:
        del key, val, nx, ex
        raise ConnectionError("redis unavailable")


class TurnRunnerSessionLockFailClosedTests(unittest.IsolatedAsyncioTestCase):
    def _make_container(self, redis_client: object) -> SimpleNamespace:
        return SimpleNamespace(
            subagent_store=None,
            sessions=_FakeSessionMgr(),
            redis_client=redis_client,
        )

    async def test_rejects_turn_when_redis_is_none(self) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        errors: list[str] = []
        main_turn = AsyncMock()
        c = self._make_container(None)

        with patch.object(turn_runner, "_run_main_turn", main_turn):
            await turn_runner._run_turn(
                c,
                "main:t1",
                "t1",
                "你好",
                queue,
                on_text=lambda x: ("text", x),
                on_done=lambda: ("done", ""),
                on_error=lambda err: errors.append(err) or ("error", err),
            )

        main_turn.assert_not_awaited()
        self.assertEqual(len(errors), 1)
        self.assertIn("Redis", errors[0])
        self.assertEqual(await queue.get(), ("error", errors[0]))
        self.assertIsNone(await queue.get())

    async def test_rejects_turn_when_redis_set_raises(self) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        errors: list[str] = []
        main_turn = AsyncMock()
        c = self._make_container(_FailingRedisLock())

        with patch.object(turn_runner, "_run_main_turn", main_turn):
            await turn_runner._run_turn(
                c,
                "main:t2",
                "t2",
                "你好",
                queue,
                on_text=lambda x: ("text", x),
                on_done=lambda: ("done", ""),
                on_error=lambda err: errors.append(err) or ("error", err),
            )

        main_turn.assert_not_awaited()
        self.assertEqual(len(errors), 1)
        self.assertIn("Redis", errors[0])
        self.assertEqual(await queue.get(), ("error", errors[0]))
        self.assertIsNone(await queue.get())

    async def test_acquires_and_releases_fake_redis_lock_for_main_turn(self) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        fake_redis = _FakeRedisLock()
        c = self._make_container(fake_redis)
        seen_locked_key = False

        async def _fake_main_turn(*args, **kwargs):
            del args, kwargs
            nonlocal seen_locked_key
            seen_locked_key = "mojing:session_lock:main:t3" in fake_redis.store

        with patch.object(turn_runner, "_run_main_turn", side_effect=_fake_main_turn):
            await turn_runner._run_turn(
                c,
                "main:t3",
                "t3",
                "你好",
                queue,
                on_text=lambda x: ("text", x),
                on_done=lambda: ("done", ""),
                on_error=lambda err: ("error", err),
            )

        self.assertTrue(seen_locked_key)
        self.assertNotIn("mojing:session_lock:main:t3", fake_redis.store)
        self.assertEqual(len(fake_redis.eval_calls), 1)
