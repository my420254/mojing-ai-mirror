"""PostgreSQL 运行时任务仓储(''PostgresRuntimeTaskRepository'')的兼容重导出入口。"""

from __future__ import annotations

from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository

RuntimeTaskRepository = PostgresRuntimeTaskRepository

__all__ = ["PostgresRuntimeTaskRepository", "RuntimeTaskRepository"]
