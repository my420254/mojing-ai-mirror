"""Agent PostgreSQL 连接池包装类的向后兼容重导出模块。"""

from __future__ import annotations

from Mojing.storage.postgres_database import PostgresDatabase, ensure_agent_schema

Database = PostgresDatabase
ensure_schema = ensure_agent_schema

__all__ = ["Database", "PostgresDatabase", "ensure_agent_schema", "ensure_schema"]
