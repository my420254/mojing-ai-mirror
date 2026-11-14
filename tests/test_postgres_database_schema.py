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

    async def fetchval(self, sql: str, *args: object) -> object:
        return None


class PostgresDatabaseSchemaTest(unittest.IsolatedAsyncioTestCase):
    async def test_compat_migration_adds_tool_source_message_id_and_index(self) -> None:
        database = _FakeDatabase()
        with tempfile.TemporaryDirectory() as directory:
            schema_file = Path(directory) / "schema.sql"
            schema_file.write_text("-- baseline schema stub\n")
            await ensure_agent_schema(database, sql_path=schema_file)  # type: ignore[arg-type]

        sql = "\n".join(database.statements)
        self.assertIn("ADD COLUMN IF NOT EXISTS source_message_id text", sql)
        self.assertIn("idx_agent_tool_invocations_source_message", sql)

    async def test_compat_migration_adds_hardware_message_ownership(self) -> None:
        database = _FakeDatabase()
        with tempfile.TemporaryDirectory() as directory:
            schema_file = Path(directory) / "schema.sql"
            schema_file.write_text("-- baseline schema stub\n")
            await ensure_agent_schema(database, sql_path=schema_file)  # type: ignore[arg-type]

        sql = "\n".join(database.statements)
        self.assertIn("agent.agent_messages ADD COLUMN IF NOT EXISTS owner_user_id uuid", sql)
        self.assertIn("agent.agent_messages ADD COLUMN IF NOT EXISTS binding_id uuid", sql)
        self.assertIn("agent.agent_media_assets ADD COLUMN IF NOT EXISTS owner_user_id uuid", sql)
        self.assertIn("agent.agent_media_assets ADD COLUMN IF NOT EXISTS binding_id uuid", sql)
        self.assertIn("idx_agent_messages_owner_session_time", sql)
        self.assertIn("idx_agent_media_owner_session_time", sql)

    async def test_ensure_agent_schema_raises_file_not_found_on_missing_schema(self) -> None:
        database = _FakeDatabase()
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "non_existent.sql"
            with self.assertRaises(FileNotFoundError):
                await ensure_agent_schema(database, sql_path=missing)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
