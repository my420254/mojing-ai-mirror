from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg


class PostgresDatabase:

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
