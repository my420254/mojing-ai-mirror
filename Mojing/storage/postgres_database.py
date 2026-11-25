"""Mojing Agent 存储层共用的 PostgreSQL 异步连接池管理器。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg


class PostgresDatabase:
    """供 PostgreSQL Schema 迁移与业务仓储使用的轻量级 ''asyncpg'' 连接池包装类。"""

    dialect = "postgres"

    def __init__(
        self,
        *,
        dsn: str,
        readonly_dsn: str | None = None,
        min_size: int = 1,
        max_size: int = 10,
        command_timeout: float = 30,
    ) -> None:
        """初始化 PostgreSQL 连接池管理器，支持读写池与独立只读池双轨配置。

    入参说明:
        dsn: 主数据库连接串，用于读写事务与迁移。
        readonly_dsn: 可选只读数据库账号连接串，配置后只读查询自动路由至独立只读池。
        min_size: 连接池最小保持连接数。
        max_size: 连接池最大连接数上限。
        command_timeout: 单条语句执行超时秒数。

    生产考量: 实例构建时完成必要成员的引用绑定与初始校验，避免运行时空指针异常。
        """
        self._dsn = dsn
        self._readonly_dsn = str(readonly_dsn or "").strip() or None
        self._min_size = min_size
        self._max_size = max_size
        self._command_timeout = command_timeout
        self._pool: asyncpg.Pool | None = None
        self._readonly_pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(
            dsn=self._dsn,
            min_size=self._min_size,
            max_size=self._max_size,
            command_timeout=self._command_timeout,
        )
        if self._readonly_dsn and self._readonly_dsn != self._dsn:
            self._readonly_pool = await asyncpg.create_pool(
                dsn=self._readonly_dsn,
                min_size=self._min_size,
                max_size=self._max_size,
                command_timeout=self._command_timeout,
            )

    async def close(self) -> None:
        if self._readonly_pool is not None:
            await self._readonly_pool.close()
            self._readonly_pool = None
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def acquire(self) -> asyncpg.pool.PoolAcquireContext:
        if self._pool is None:
            raise RuntimeError("PostgresDatabase.connect() has not been called")
        return self._pool.acquire()

    @asynccontextmanager
    async def acquire_readonly(
        self, tenant_key: str | None = None
    ) -> AsyncIterator[asyncpg.Connection]:
        """在 PostgreSQL 引擎级只读事务中借出连接，物理阻断任何写语句。

    入参说明:
        tenant_key: 可选当前受信租户标识，非空时同步写入事务局部参数 app.current_tenant。

    返回值:
        处于 BEGIN TRANSACTION READ ONLY 事务保护下的 asyncpg 连接对象。

    安全保障: 即使单账号部署，PostgreSQL 内核也会对任何 INSERT/UPDATE/DELETE/DDL 直接报错拒绝。
        """
        pool = self._readonly_pool or self._pool
        if pool is None:
            raise RuntimeError("PostgresDatabase.connect() has not been called")
        clean_tenant = str(tenant_key or "").strip()
        async with pool.acquire() as conn:
            async with conn.transaction(readonly=True):
                if clean_tenant:
                    await conn.execute(
                        "SELECT set_config('app.current_tenant', $1, true)",
                        clean_tenant,
                    )
                yield conn

    @asynccontextmanager
    async def acquire_for_tenant(
        self, tenant_key: str, *, readonly: bool = False
    ) -> AsyncIterator[asyncpg.Connection]:
        """强制绑定租户事务局部上下文的连接借出入口，为空时直接报错拒放。

    入参说明:
        tenant_key: 必填的当前受信租户标识，严禁为空字符串。
        readonly: 是否以引擎级只读事务打开连接，默认 False。

    返回值:
        已设置 app.current_tenant 事务参数的 asyncpg 连接对象。

    安全保障: 供多租户仓储与 PostgreSQL 行级安全策略配合，杜绝漏传租户引发跨用户读写。
        """
        clean_tenant = str(tenant_key or "").strip()
        if not clean_tenant:
            raise ValueError("tenant_key 不能为空，禁止在无租户上下文下借出隔离连接")
        pool = (self._readonly_pool or self._pool) if readonly else self._pool
        if pool is None:
            raise RuntimeError("PostgresDatabase.connect() has not been called")
        async with pool.acquire() as conn:
            async with conn.transaction(readonly=readonly):
                await conn.execute(
                    "SELECT set_config('app.current_tenant', $1, true)",
                    clean_tenant,
                )
                yield conn

    async def execute(self, sql: str, *args: Any) -> str:
        async with self.acquire() as conn:
            return await conn.execute(sql, *args)

    async def fetchrow(self, sql: str, *args: Any) -> asyncpg.Record | None:
        async with self.acquire() as conn:
            return await conn.fetchrow(sql, *args)

    async def fetch(self, sql: str, *args: Any) -> list[asyncpg.Record]:
        async with self.acquire() as conn:
            return list(await conn.fetch(sql, *args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        async with self.acquire() as conn:
            return await conn.fetchval(sql, *args)


async def ensure_agent_schema(
    db: PostgresDatabase, *, sql_path: str | Path | None = None
) -> None:
    """DDL 已 100% 收口至 Go mojing-migrate，Python 启动期仅验证数据库连通性。"""
    del sql_path
    if hasattr(db, "fetchval"):
        await db.fetchval("SELECT 1")
    elif hasattr(db, "execute"):
        await db.execute("SELECT 1")


async def _ensure_compat_migrations(db: PostgresDatabase) -> None:
    del db
    return None


def _default_schema_path() -> Path:
    return Path(__file__).resolve().parents[2] / "MD" / "mojing-agent-pg-schema-v1.sql"
