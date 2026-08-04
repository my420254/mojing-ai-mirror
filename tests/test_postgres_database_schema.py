from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from Mojing.storage.postgres_database import ensure_agent_schema


class _FakeDatabase:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, sql: str, *args: object) -> str:
        self.statements.append(sql)
        return "OK"


class PostgresDatabaseSchemaTest(unittest.IsolatedAsyncioTestCase):
    async def test_compat_migration_adds_tool_source_message_id_and_index(self) -> None:
        database = _FakeDatabase()
        with tempfile.TemporaryDirectory() as directory:
            missing_schema = Path(directory) / "missing.sql"
            await ensure_agent_schema(database, sql_path=missing_schema)  # type: ignore[arg-type]

        sql = "\n".join(database.statements)
        self.assertIn("ADD COLUMN IF NOT EXISTS source_message_id text", sql)
        self.assertIn("idx_agent_tool_invocations_source_message", sql)


if __name__ == "__main__":
    unittest.main()
