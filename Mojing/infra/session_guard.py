"""会话互斥锁护栏与跨实例(跨 Pod)流式生成中止信号(''Mojing.infra.session_guard'')。

核心能力：
1. 会话互斥锁(Session Exclusivity Lock)：
   - 当用户在对话中连续连发消息时，通过 ''lock:session:{session_id}'' 防止并发 ReAct 循环写乱同一会话历史。
2. 跨 Pod 流式生成中止信号(Cross-Pod Abort Signal)：
   - 当用户在任意 API 网关节点点击“停止生成”或触发语音打断(Barge-in)时，设置 ''abort:session:{session_id}''；
   - 位于任意实例上的流式消费协程均可实时感知该标志，立即断开 LLM 连接，节省无用 Token 开销。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from loguru import logger

_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_RENEW_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("expire", KEYS[1], ARGV[2])
else
    return 0
end
"""


class SessionGuard:
    """统一管理会话级互斥锁、看门狗租约续期与跨节点流式中断信号。"""

    def __init__(
        self,
        redis_client: Any = None,
        *,
        lock_ttl_s: int = 30,
        abort_ttl_s: int = 180,
        auto_renew: bool = True,
        scope_locks: Any | None = None,
    ) -> None:
        self._redis = redis_client
        self._lock_ttl_s = max(1, int(lock_ttl_s))
        self._abort_ttl_s = max(30, int(abort_ttl_s))
        self._auto_renew = auto_renew
        self._scope_locks = scope_locks
        self._local_locks: dict[str, asyncio.Lock] = {}
        self._local_lock_registry_lock = asyncio.Lock()
        self._watchdog_tasks: dict[str, asyncio.Task] = {}
        self._fencing_lost_keys: set[str] = set()
        self._local_aborted: dict[str, float] = {}

    def is_fencing_lost(self, session_key: str) -> bool:
        """检查执行期间锁租约是否已失效或过期(隔离 Fencing 校验)。"""
        key = f"mojing:lock:session:{session_key}"
        return key in self._fencing_lost_keys

    def _start_watchdog(self, key: str, token: str) -> None:
        """启动异步后台看门狗协程，每隔 ''lock_ttl_s / 3'' 自动为当前持有的锁续期 TTL。"""
        self._cancel_watchdog(key)
        self._fencing_lost_keys.discard(key)
        interval = max(0.2, float(self._lock_ttl_s) / 3.0)

        async def _renewal_loop():
            try:
                while True:
                    await asyncio.sleep(interval)
                    if self._redis is not None:
                        res = await self._redis.eval(
                            _RENEW_LUA, 1, key, token, self._lock_ttl_s
                        )
                        if not res:
                            logger.critical(
                                "SessionGuard watchdog: LOCK LOST/EXPIRED for key={}! Marking fencing lost to halt writes!",
                                key,
                            )
                            self._fencing_lost_keys.add(key)
                            break
                        logger.debug(
                            "SessionGuard watchdog: renewed lock key={} ttl={}s",
                            key,
                            self._lock_ttl_s,
                        )
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error(
                    "SessionGuard watchdog error key={}: {}. Marking fencing lost to prevent dual-write!",
                    key,
                    exc,
                )
                self._fencing_lost_keys.add(key)

        task = asyncio.create_task(_renewal_loop(), name=f"session_lock_watchdog_{key}")

        def _cleanup_done(done_task: asyncio.Task) -> None:
            if self._watchdog_tasks.get(key) is done_task:
                self._watchdog_tasks.pop(key, None)

        task.add_done_callback(_cleanup_done)
        self._watchdog_tasks[key] = task

    def _cancel_watchdog(self, key: str) -> None:
        task = self._watchdog_tasks.pop(key, None)
        if task and not task.done():
            task.cancel()

    async def _get_local_lock(self, session_key: str) -> asyncio.Lock:
        async with self._local_lock_registry_lock:
            if session_key not in self._local_locks:
                self._local_locks[session_key] = asyncio.Lock()
            return self._local_locks[session_key]

    async def acquire_session_lock(self, session_key: str) -> tuple[bool, str]:
        """尝试获取指定会话单回合的互斥排他锁。

        返回：
            成功返回 ''(True, token)''；若会话繁忙已被占用则返回 ''(False, reason)''。
        """
        token = uuid.uuid4().hex
        key = f"mojing:lock:session:{session_key}"
        self._fencing_lost_keys.discard(key)
        if self._redis is not None:
            try:
                ok = await self._redis.set(key, token, nx=True, ex=self._lock_ttl_s)
                if not ok:
                    logger.warning(
                        "Session concurrency conflict: session {} is already processing a turn",
                        session_key,
                    )
                    return False, "session_turn_already_in_progress"
                if self._auto_renew:
                    self._start_watchdog(key, token)
                return True, token
            except Exception as exc:
                logger.error(
                    "Session lock Redis error: {}. Distributed lock unavailable, FAILING CLOSED to prevent multi-pod dual-write!",
                    exc,
                )
                return False, "redis_lock_unavailable"

        # 进程内本地锁仅在未配置 Redis 客户端时启用(例如单机单元测试模式)
        local_lock = await self._get_local_lock(session_key)
        if local_lock.locked():
            return False, "session_turn_already_in_progress"
        await local_lock.acquire()
        return True, token

    async def release_session_lock(self, session_key: str, token: str) -> None:
        """仅当调用方持有有效锁令牌时，停止看门狗并安全释放会话锁，防止误删他人锁。"""
        key = f"mojing:lock:session:{session_key}"
        if self._redis is not None:
            if not token:
                return
            try:
                released = await self._redis.eval(_RELEASE_LUA, 1, key, token)
            except Exception as exc:
                logger.warning("Session lock release Redis error: {}", exc)
                return
            if not released and key not in self._fencing_lost_keys:
                logger.warning(
                    "Session lock release skipped: caller token mismatch for session {}",
                    session_key,
                )
                return

        self._cancel_watchdog(key)
        self._fencing_lost_keys.discard(key)

        async with self._local_lock_registry_lock:
            local_lock = self._local_locks.get(session_key)
            if local_lock is not None and local_lock.locked():
                try:
                    local_lock.release()
                except RuntimeError:
                    pass

    @asynccontextmanager
    async def lock(
        self, session_key: str, timeout_s: float = 30.0
    ) -> AsyncIterator[None]:
        """用于持有会话单回合互斥锁的异步上下文管理器。

        若配置了底层 ''ScopeLockRegistry''，则直接委托其双层锁实现
        (进程内本地互斥 + ''python-redis-lock'' 看门狗分布式续租)。
        """
        if self._scope_locks is not None:
            scope_key = f"session:{session_key}"
            async with self._scope_locks.hold(scope_key, timeout_s=timeout_s):
                yield
            return

        deadline = time.monotonic() + max(0.5, float(timeout_s))
        acquired, token = await self.acquire_session_lock(session_key)
        while not acquired and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            acquired, token = await self.acquire_session_lock(session_key)

        if not acquired:
            logger.warning(
                "Session lock acquisition timed out for session {}", session_key
            )
            raise TimeoutError(
                f"Session {session_key} is currently processing another turn"
            )

        try:
            yield
        finally:
            await self.release_session_lock(session_key, token)

    async def trigger_abort(self, session_key: str) -> None:
        """广播中止信号，通知全集群所有节点立即停止该会话正在进行的生成流。"""
        key = f"mojing:abort:session:{session_key}"
        self._local_aborted[session_key] = time.monotonic() + float(self._abort_ttl_s)
        if self._redis is not None:
            try:
                await self._redis.set(key, "1", ex=self._abort_ttl_s)
                logger.info(
                    "Cross-Pod abort signal emitted for session {}", session_key
                )
            except Exception as exc:
                logger.warning("Failed to emit abort signal to Redis: {}", exc)

    async def is_aborted(self, session_key: str) -> bool:
        """检查当前会话是否已被下发流式中止信号。"""
        exp = self._local_aborted.get(session_key)
        if exp is not None:
            if time.monotonic() < exp:
                return True
            self._local_aborted.pop(session_key, None)
        key = f"mojing:abort:session:{session_key}"
        if self._redis is not None:
            try:
                val = await self._redis.get(key)
                if val:
                    return True
            except Exception as exc:
                logger.warning(
                    "Failed to read abort signal from Redis for session {} (failing closed as aborted): {}",
                    session_key,
                    exc,
                )
                return True
        return False

    async def clear_abort(self, session_key: str) -> None:
        """在开启新一轮对话执行前清除陈旧的中止标志，防止新回合误伤。"""
        self._local_aborted.pop(session_key, None)
        key = f"mojing:abort:session:{session_key}"
        if self._redis is not None:
            try:
                await self._redis.delete(key)
            except Exception as exc:
                logger.warning(
                    "Failed to delete abort flag from Redis for session '{}': {}",
                    session_key,
                    exc,
                )
