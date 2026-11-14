"""
【细粒度作用域互斥锁注册表 (Scope Lock Registry)】

================================================================================
【一、模块设计背景与大厂并发规范】
在后台持久化异步任务系统（Durable Tasks）中，高并发 Worker 会从 Redis/内存队列中同时拉取多个任务。
- 传统粗暴做法：整个任务 Stream 采用单线程串行处理，系统吞吐量极低。
- 细粒度分区锁做法 (Striped / Keyed Mutex Locking)：
  基于 `scope_key`（例如：`tenant_id:session_id` 或 `user_id`）的分区互斥锁：
  1. 不同的用户/不同的会话拥有不同的 `scope_key`，Worker 可以完全并行无锁执行，吞吐量提升几十倍；
  2. 属于同一个 `scope_key` 的内部连续任务，通过共享锁实现安全串行推进，杜绝数据库脏读脏写与状态竞争！

【二、多 Pod 分布式租约锁升级 (Cross-Pod Distributed Lease Lock with Watchdog)】
- 单 Pod / 会话吐字轮（SessionTurnScheduler）：仅采用进程内 `asyncio.Lock` 保证当前进程内协程安全，
  不拿 Redis 锁去锁正在吐字的那一轮（多 Pod 会话层依靠粘性路由 Sticky Session）；
- 多 Pod 后台任务 Worker（TaskWorker）：跨节点并发如果只用进程内锁会导致“并发穿透”，
  且手写 `SET NX PX` 没有自动续期，任务稍慢锁就会提前过期！
  本模块升级为两级混合锁架构（Two-Tiered Hybrid Lock with `python-redis-lock` Watchdog）：
  1. 第一级：本进程内 `asyncio.Lock` 拦截本 Pod 内的同 scope 并发；
  2. 第二级：在后台任务 Worker 中使用单独的同步 Redis 连接 + `python-redis-lock`
     (`expire=lease_ttl_s, auto_renewal=True`)，自动起后台续期看门狗线程（每 2/3 expire 自动续期，
     活着就续期，死了就过期，核对持有者安全释放），通过 `asyncio.to_thread` 桥接而不阻塞事件循环！
================================================================================
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import inspect
import time
from typing import Any, AsyncIterator
import uuid

from loguru import logger

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class ScopeLockTimeout(TimeoutError):
    """Raised when the Redis lease was not acquired. The caller must not run the job."""


class ScopeLockRegistry:
    """按作用域键 (scope_key) 提供支持多 Pod 跨节点分布式租约与看门狗自动续期的两级互斥锁注册表"""

    def __init__(
        self,
        redis_client: Any = None,
        *,
        sync_redis_client: Any = None,
        redis_url: str | None = None,
        lease_ttl_s: int = 30,
        acquire_timeout_s: float = 60.0,
        poll_interval_s: float = 0.2,
        auto_renewal: bool = True,
    ) -> None:
        """初始化作用域锁注册表

        Args:
            redis_client: 兼容旧版单测注入的异步 Redis 客户端或同步 Redis 客户端。
            sync_redis_client: 专用于 `python-redis-lock` 的同步 `redis.Redis` 客户端连接。
            redis_url: 可选的 Redis 连接串（仅供后台 TaskWorker 跨 Pod 互斥使用，自动建立独立同步连接）。
            lease_ttl_s: 分布式锁单次过期时间（秒，默认 30s，配合 auto_renewal=True 每 2/3 TTL 自动续期）。
            acquire_timeout_s: 争抢跨 Pod 锁的最长等待超时时间（秒，默认 60s）。
            poll_interval_s: 轮询退避重试间隔（秒，默认 0.2s）。
            auto_renewal: 是否开启 `python-redis-lock` 看门狗后台自动续期线程（默认 True）。
        """
        self._locks: dict[str, asyncio.Lock] = {}
        self._registry_lock = asyncio.Lock()
        self._redis_client = redis_client
        self._sync_redis_client = sync_redis_client
        self._redis_url = redis_url
        self._lease_ttl_s = max(3, int(lease_ttl_s))
        self._lease_ttl_ms = max(3000, int(lease_ttl_s * 1000))
        self._acquire_timeout_s = max(1.0, float(acquire_timeout_s))
        self._poll_interval_s = max(0.05, float(poll_interval_s))
        self._auto_renewal = bool(auto_renewal)

    def _ensure_sync_redis(self) -> Any:
        """获取或懒加载专用于任务工人 `python-redis-lock` 的独立同步 Redis 连接"""
        if self._sync_redis_client is not None:
            return self._sync_redis_client
        # 若传入的 redis_client 本身就是同步 redis.Redis 实例
        if self._redis_client is not None and not inspect.iscoroutinefunction(getattr(self._redis_client, "set", None)):
            self._sync_redis_client = self._redis_client
            return self._sync_redis_client
        if not self._redis_url:
            return None
        try:
            import redis as sync_redis
            self._sync_redis_client = sync_redis.Redis.from_url(
                self._redis_url,
                decode_responses=False,
                socket_timeout=5.0,
                socket_connect_timeout=3.0,
            )
            return self._sync_redis_client
        except Exception as exc:
            logger.warning("ScopeLockRegistry failed to connect sync redis_url={}: {}", self._redis_url, exc)
            return None

    async def get_lock(self, scope_key: str) -> asyncio.Lock:
        """获取或懒加载创建指定作用域键的本地互斥锁

        Args:
            scope_key (str): 作用域唯一隔离键（如 "tenant_abc:user_123"）。

        Returns:
            asyncio.Lock: 绑定的互斥锁对象。
        """
        async with self._registry_lock:
            lock = self._locks.get(scope_key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[scope_key] = lock
            return lock

    @asynccontextmanager
    async def hold(self, scope_key: str) -> AsyncIterator[None]:
        """持有指定作用域锁以执行受保护的关键临界区代码（支持 `python-redis-lock` 看门狗跨 Pod 互斥）

        【标准用法】:
        ```python
        async with scope_lock_registry.hold(f"{tenant}:{session}"):
            # 临界区代码：当前作用域严格排队串行，活着自动续期，死了自动过期！
            await process_durable_task(task)
        ```
        """
        # 第一级：进程内锁，快速隔离本 Pod 内的并发任务
        local_lock = await self.get_lock(scope_key)
        await local_lock.acquire()

        sync_redis = self._ensure_sync_redis()
        dist_lock: Any = None
        acquired_dist_lock = False
        acquired_legacy_async = False
        token = ""
        redis_key = f"lock:scope:{scope_key}"

        try:
            if sync_redis is not None:
                try:
                    import redis_lock
                    dist_lock = redis_lock.Lock(
                        sync_redis,
                        name=f"scope:{scope_key}",
                        expire=self._lease_ttl_s,
                        auto_renewal=self._auto_renewal,
                    )
                    acquired_dist_lock = await asyncio.to_thread(
                        dist_lock.acquire,
                        blocking=True,
                        timeout=max(1, int(self._acquire_timeout_s)),
                    )
                    if not acquired_dist_lock:
                        raise ScopeLockTimeout(
                            f"scope lock not acquired within {self._acquire_timeout_s}s: {scope_key}"
                        )
                except ScopeLockTimeout:
                    raise
                except Exception as exc:
                    logger.warning(
                        "ScopeLockRegistry python-redis-lock error scope={} (not running locally): {}",
                        scope_key,
                        exc,
                    )
                    raise ScopeLockTimeout(
                        f"scope lock redis error: {scope_key}"
                    ) from exc
            elif self._redis_client is not None and inspect.iscoroutinefunction(getattr(self._redis_client, "set", None)):
                # 兼容旧版异步 Mock 单测客户端
                token = uuid.uuid4().hex
                deadline = time.monotonic() + self._acquire_timeout_s
                while time.monotonic() < deadline:
                    try:
                        ok = await self._redis_client.set(redis_key, token, nx=True, px=self._lease_ttl_ms)
                        if ok:
                            acquired_legacy_async = True
                            break
                    except Exception as exc:
                        logger.warning("ScopeLockRegistry Redis SET error scope={}: {}", scope_key, exc)
                        break
                    await asyncio.sleep(self._poll_interval_s)

            yield
        finally:
            if acquired_dist_lock and dist_lock is not None:
                try:
                    await asyncio.to_thread(dist_lock.release)
                except Exception as exc:
                    logger.warning("ScopeLockRegistry python-redis-lock release failed scope={}: {}", scope_key, exc)
            elif acquired_legacy_async and self._redis_client is not None:
                try:
                    await self._redis_client.eval(_RELEASE_LOCK_LUA, 1, redis_key, token)
                except Exception as exc:
                    logger.warning("ScopeLockRegistry release redis lock failed scope={}: {}", scope_key, exc)
            local_lock.release()
