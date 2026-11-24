"""PostgreSQL 任务完成事件仓储(''PostgresCompletionEventRepository'')的兼容重导出入口。"""

from __future__ import annotations

from Mojing.storage.postgres_completion_event_repo import (
    PostgresCompletionEventRepository,
)

CompletionEventRepository = PostgresCompletionEventRepository

__all__ = ["CompletionEventRepository", "PostgresCompletionEventRepository"]
