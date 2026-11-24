"""供子智能体 HITL 审批流与多步流水线共用的 LangGraph 检查点(Checkpointer)构建助手。"""

from __future__ import annotations

import os
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from loguru import logger


def _resolve_pg_dsn(explicit_dsn: str | None = None) -> str:
    if explicit_dsn and explicit_dsn.strip():
        return explicit_dsn.strip()
    for env_key in ("AGENT_POSTGRES_DSN", "DATABASE_URL", "POSTGRES_DSN", "MOJING_DATABASE_URL"):
        val = (os.getenv(env_key) or "").strip()
        if val:
            return val
    return ""


async def create_checkpointer(db_dsn: str | None = None) -> tuple[BaseCheckpointSaver, Any]:
    """若已配置 PostgreSQL DSN 则构建持久化 ''AsyncPostgresSaver''，否则降级返回 ''InMemorySaver''。"""
    dsn = _resolve_pg_dsn(db_dsn)
    if not dsn:
        return InMemorySaver(), None
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            conninfo=dsn,
            min_size=1,
            max_size=int(os.getenv("AGENT_CHECKPOINTER_POOL_MAX", "25")),
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await pool.open()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        logger.info("LangGraph AsyncPostgresSaver initialized")
        return saver, pool
    except Exception as exc:
        logger.warning("AsyncPostgresSaver unavailable, falling back to InMemorySaver: {}", exc)
        return InMemorySaver(), None
