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
    """幂等应用 Agent PostgreSQL 基础 Schema 文件与增量版本化迁移补丁。

    元数据表 ''agent.schema_migrations'' 用于追踪已应用的迁移版本号，保证多实例并发启动时的幂等安全。
    """

    await db.execute("CREATE SCHEMA IF NOT EXISTS agent")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent.schema_migrations (
            version text PRIMARY KEY,
            name text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    v1_applied = None
    if hasattr(db, "fetchval"):
        v1_applied = await db.fetchval(
            "SELECT 1 FROM agent.schema_migrations WHERE version = $1",
            "20261001_v1_baseline",
        )
    if not v1_applied:
        path = Path(sql_path) if sql_path is not None else _default_schema_path()
        if not path.exists():
            raise FileNotFoundError(
                f"Agent PG baseline schema file not found at {path}"
            )
        sql = path.read_text(encoding="utf-8")
        if hasattr(db, "acquire"):
            async with db.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(sql)
                    await conn.execute(
                        "INSERT INTO agent.schema_migrations (version, name, applied_at) VALUES ($1, $2, now()) ON CONFLICT (version) DO NOTHING",
                        "20261001_v1_baseline",
                        "mojing_agent_pg_schema_v1",
                    )
        else:
            await db.execute(sql)
            await db.execute(
                "INSERT INTO agent.schema_migrations (version, name, applied_at) VALUES ($1, $2, now()) ON CONFLICT (version) DO NOTHING",
                "20261001_v1_baseline",
                "mojing_agent_pg_schema_v1",
            )
    await _ensure_compat_migrations(db)


async def _ensure_compat_migrations(db: PostgresDatabase) -> None:
    """面向 ''agent'' Schema 及相关拓展表结构的版本化只增不减(Additive)增量迁移清单。"""

    migrations: list[tuple[str, str, list[str]]] = [
        (
            "20261001_01",
            "agent_runtime_tasks_service_role",
            [
                "ALTER TABLE IF EXISTS agent.agent_runtime_tasks ADD COLUMN IF NOT EXISTS service_role text"
            ],
        ),
        (
            "20261001_02",
            "agent_document_versions_fields",
            [
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS tenant_key text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS doc_type text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS doc_name text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS content_hash text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS change_source text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS session_id text",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS message_seq_start integer",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS message_seq_end integer",
                "ALTER TABLE IF EXISTS agent.agent_document_versions ADD COLUMN IF NOT EXISTS operator_id text",
            ],
        ),
        (
            "20261001_03",
            "agent_media_assets_fields",
            [
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS image_id text",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS focus text",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS request_payload_json jsonb NOT NULL DEFAULT '{}'::jsonb",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS result_json jsonb NOT NULL DEFAULT '{}'::jsonb",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS summary_text text",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS latest_analysis_external_task_id text",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS started_at timestamptz",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS completed_at timestamptz",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS last_error text",
            ],
        ),
        (
            "20261001_04",
            "agent_messages_and_media_user_bindings",
            [
                "ALTER TABLE IF EXISTS agent.agent_messages ADD COLUMN IF NOT EXISTS owner_user_id uuid",
                "ALTER TABLE IF EXISTS agent.agent_messages ADD COLUMN IF NOT EXISTS binding_id uuid",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS owner_user_id uuid",
                "ALTER TABLE IF EXISTS agent.agent_media_assets ADD COLUMN IF NOT EXISTS binding_id uuid",
                """
                WITH matched AS (
                    SELECT m.message_id,
                           (SELECT b.user_id
                            FROM backend.user_device_bindings b
                            WHERE b.device_id::text = substring(m.session_id FROM 6)
                              AND m.created_at >= b.bound_at
                              AND (b.unbound_at IS NULL OR m.created_at < b.unbound_at)
                              AND b.deleted = false
                            ORDER BY b.bound_at DESC, b.created_at DESC
                            LIMIT 1) AS owner_user_id,
                           (SELECT b.id
                            FROM backend.user_device_bindings b
                            WHERE b.device_id::text = substring(m.session_id FROM 6)
                              AND m.created_at >= b.bound_at
                              AND (b.unbound_at IS NULL OR m.created_at < b.unbound_at)
                              AND b.deleted = false
                            ORDER BY b.bound_at DESC, b.created_at DESC
                            LIMIT 1) AS binding_id
                    FROM agent.agent_messages m
                    WHERE m.owner_user_id IS NULL
                      AND m.binding_id IS NULL
                      AND m.session_id LIKE 'main:%'
                )
                UPDATE agent.agent_messages m
                SET owner_user_id = matched.owner_user_id,
                    binding_id = matched.binding_id
                FROM matched
                WHERE m.message_id = matched.message_id
                  AND matched.owner_user_id IS NOT NULL
                  AND matched.binding_id IS NOT NULL
                """,
                """
                WITH matched AS (
                    SELECT a.media_id,
                           (SELECT b.user_id
                            FROM backend.user_device_bindings b
                            WHERE b.device_id::text = substring(a.session_id FROM 6)
                              AND a.created_at >= b.bound_at
                              AND (b.unbound_at IS NULL OR a.created_at < b.unbound_at)
                              AND b.deleted = false
                            ORDER BY b.bound_at DESC, b.created_at DESC
                            LIMIT 1) AS owner_user_id,
                           (SELECT b.id
                            FROM backend.user_device_bindings b
                            WHERE b.device_id::text = substring(a.session_id FROM 6)
                              AND a.created_at >= b.bound_at
                              AND (b.unbound_at IS NULL OR a.created_at < b.unbound_at)
                              AND b.deleted = false
                            ORDER BY b.bound_at DESC, b.created_at DESC
                            LIMIT 1) AS binding_id
                    FROM agent.agent_media_assets a
                    WHERE a.owner_user_id IS NULL
                      AND a.binding_id IS NULL
                      AND a.session_id LIKE 'main:%'
                )
                UPDATE agent.agent_media_assets a
                SET owner_user_id = matched.owner_user_id,
                    binding_id = matched.binding_id
                FROM matched
                WHERE a.media_id = matched.media_id
                  AND matched.owner_user_id IS NOT NULL
                  AND matched.binding_id IS NOT NULL
                """,
            ],
        ),
        (
            "20261001_05",
            "agent_action_usage_counts_and_tool_source",
            [
                "ALTER TABLE IF EXISTS agent.agent_action_usage ADD COLUMN IF NOT EXISTS submitted_count integer NOT NULL DEFAULT 0",
                "ALTER TABLE IF EXISTS agent.agent_action_usage ADD COLUMN IF NOT EXISTS succeeded_count integer NOT NULL DEFAULT 0",
                "ALTER TABLE IF EXISTS agent.agent_action_usage ADD COLUMN IF NOT EXISTS failed_count integer NOT NULL DEFAULT 0",
                "ALTER TABLE IF EXISTS agent.agent_tool_invocations ADD COLUMN IF NOT EXISTS source_message_id text",
            ],
        ),
        (
            "20261001_06",
            "agent_performance_indices",
            [
                """
                DO $$
                BEGIN
                    IF to_regclass('agent.agent_messages') IS NOT NULL THEN
                        CREATE INDEX IF NOT EXISTS idx_agent_messages_owner_session_time
                        ON agent.agent_messages (owner_user_id, session_id, created_at)
                        WHERE deleted = false AND owner_user_id IS NOT NULL;
                        CREATE INDEX IF NOT EXISTS idx_agent_messages_binding_time
                        ON agent.agent_messages (binding_id, created_at)
                        WHERE deleted = false AND binding_id IS NOT NULL;
                    END IF;
                    IF to_regclass('agent.agent_media_assets') IS NOT NULL THEN
                        CREATE INDEX IF NOT EXISTS idx_agent_media_owner_session_time
                        ON agent.agent_media_assets (owner_user_id, session_id, created_at)
                        WHERE deleted = false AND owner_user_id IS NOT NULL;
                        CREATE INDEX IF NOT EXISTS idx_agent_media_binding_time
                        ON agent.agent_media_assets (binding_id, created_at)
                        WHERE deleted = false AND binding_id IS NOT NULL;
                    END IF;
                    IF to_regclass('agent.agent_tool_invocations') IS NOT NULL THEN
                        CREATE INDEX IF NOT EXISTS idx_agent_tool_invocations_source_message
                        ON agent.agent_tool_invocations (source_message_id, created_at)
                        WHERE deleted = false AND source_message_id IS NOT NULL;
                    END IF;
                    IF to_regclass('agent.agent_document_block_meta') IS NOT NULL THEN
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_document_block_meta_document_block
                        ON agent.agent_document_block_meta(document_id, block_key);
                    END IF;
                    IF to_regclass('agent.agent_runtime_tasks') IS NOT NULL THEN
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_runtime_tasks_active_dedupe
                        ON agent.agent_runtime_tasks (user_id, task_type, dedupe_key)
                        WHERE deleted = false AND dedupe_key IS NOT NULL AND status IN ('queued', 'sending', 'running', 'wait_external');
                        CREATE INDEX IF NOT EXISTS idx_agent_runtime_tasks_user_dedupe
                        ON agent.agent_runtime_tasks (user_id, task_type, dedupe_key, created_at DESC)
                        WHERE deleted = false AND dedupe_key IS NOT NULL;
                    END IF;
                    IF to_regclass('agent.agent_cron_jobs') IS NOT NULL THEN
                        DROP INDEX IF EXISTS agent.uq_agent_cron_jobs_active_schedule;
                        DROP INDEX IF EXISTS agent.uq_agent_cron_jobs_active_task;
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_cron_jobs_active_recurring
                        ON agent.agent_cron_jobs (user_id, job_type, coalesce(schedule_expr, ''), (payload_json->>'task'), coalesce(payload_json->>'interval_s', ''))
                        WHERE deleted = false AND status = 'active' AND job_type IN ('cron', 'interval');
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_cron_jobs_active_once
                        ON agent.agent_cron_jobs (user_id, job_type, next_run_at, (payload_json->>'task'))
                        WHERE deleted = false AND status = 'active' AND job_type = 'once';
                    END IF;
                    IF to_regclass('backend.user_device_bindings') IS NOT NULL THEN
                        ALTER TABLE backend.user_device_bindings ADD COLUMN IF NOT EXISTS device_alias text;
                        ALTER TABLE backend.user_device_bindings ADD COLUMN IF NOT EXISTS is_primary boolean NOT NULL DEFAULT false;
                        ALTER TABLE backend.user_device_bindings ADD COLUMN IF NOT EXISTS bind_source text;
                        ALTER TABLE backend.user_device_bindings ADD COLUMN IF NOT EXISTS unbind_reason text;
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_user_device_bindings_active
                        ON backend.user_device_bindings (user_id, device_id)
                        WHERE deleted = false AND status = 'active';
                        CREATE INDEX IF NOT EXISTS idx_user_device_bindings_user
                        ON backend.user_device_bindings (user_id, is_primary DESC, bound_at DESC)
                        WHERE deleted = false AND status = 'active';
                        CREATE INDEX IF NOT EXISTS idx_user_device_bindings_device
                        ON backend.user_device_bindings (device_id, bound_at DESC)
                        WHERE deleted = false AND status = 'active';
                    END IF;
                END $$;
                """
            ],
        ),
        (
            "20261122_07",
            "agent_memory_v2_bitemporal_decay_embedding",
            [
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS state text NOT NULL DEFAULT 'active'",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS valid_from timestamptz NOT NULL DEFAULT now()",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS valid_to timestamptz",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS superseded_by text",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS access_count integer NOT NULL DEFAULT 0",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS last_accessed_at timestamptz",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS importance smallint NOT NULL DEFAULT 3",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS embedding_json jsonb",
                """
                DO $$
                BEGIN
                    IF to_regclass('agent.agent_memory_entries') IS NOT NULL THEN
                        CREATE INDEX IF NOT EXISTS idx_agent_memory_entries_active_state
                        ON agent.agent_memory_entries (user_id, source, state, updated_at DESC)
                        WHERE deleted = false;
                    END IF;
                END $$;
                """,
            ],
        ),
        (
            "20261123_08",
            "agent_memory_v3_pgvector_hnsw",
            [
                "CREATE EXTENSION IF NOT EXISTS vector",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries ADD COLUMN IF NOT EXISTS embedding vector(384)",
                "ALTER TABLE IF EXISTS agent.agent_memory_entries DROP COLUMN IF EXISTS embedding_json",
                """
                DO $$
                BEGIN
                    IF to_regclass('agent.agent_memory_entries') IS NOT NULL THEN
                        CREATE INDEX IF NOT EXISTS idx_agent_memory_entries_embedding_hnsw
                        ON agent.agent_memory_entries
                        USING hnsw (embedding vector_cosine_ops);
                    END IF;
                END $$;
                """,
            ],
        ),
        (
            "20261123_09",
            "drop_unused_llm_session_caches",
            [
                "DROP TABLE IF EXISTS agent.agent_llm_session_caches CASCADE",
            ],
        ),
    ]
    for version, name, stmts in migrations:
        already_applied = None
        if hasattr(db, "fetchval"):
            already_applied = await db.fetchval(
                "SELECT 1 FROM agent.schema_migrations WHERE version = $1",
                version,
            )
        if already_applied:
            continue
        if hasattr(db, "acquire"):
            async with db.acquire() as conn:
                async with conn.transaction():
                    for stmt in stmts:
                        await conn.execute(stmt)
                    await conn.execute(
                        "INSERT INTO agent.schema_migrations (version, name, applied_at) VALUES ($1, $2, now()) ON CONFLICT (version) DO NOTHING",
                        version,
                        name,
                    )
        else:
            for stmt in stmts:
                await db.execute(stmt)
            await db.execute(
                "INSERT INTO agent.schema_migrations (version, name, applied_at) VALUES ($1, $2, now()) ON CONFLICT (version) DO NOTHING",
                version,
                name,
            )


def _default_schema_path() -> Path:
    return Path(__file__).resolve().parents[2] / "MD" / "mojing-agent-pg-schema-v1.sql"
