"""Tests for document version ledger writes."""

from __future__ import annotations

import unittest
from typing import Any

from Mojing.storage.document_repo import DocumentRepository, document_write_context, _document_id


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _Connection:
    def __init__(self, db: "_Database") -> None:
        self._db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    def transaction(self) -> _Transaction:
        return _Transaction()

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        if "agent.agent_documents" in sql:
            document_id = args[0]
            doc = self._db.docs.get(document_id)
            if doc:
                return {"version": doc["version"], "metadata_json": doc["metadata_json"]}
            return None
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        if "agent.agent_documents" in sql:
            document_id = args[0]
            self._db.docs[document_id] = {
                "document_id": document_id,
                "tenant_key": args[1],
                "doc_type": args[2],
                "doc_name": args[3],
                "content": args[4],
                "version": args[5],
                "source_task_id": args[6],
                "metadata_json": args[7],
            }
            return "INSERT 1"
        if "agent.agent_document_versions" in sql:
            self._db.versions.append(args)
            return "INSERT 1"
        return ""


class _Database:
    dialect = "postgres"

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.versions: list[tuple[Any, ...]] = []

    def acquire(self) -> _Connection:
        return _Connection(self)


class DocumentRepositoryVersionsTest(unittest.IsolatedAsyncioTestCase):
    async def test_set_writes_versions_only_when_content_changes(self) -> None:
        db = _Database()
        repo = DocumentRepository(db)  # type: ignore[arg-type]

        with document_write_context(
            change_source="postprocess",
            source_task_id="task-1",
            session_key="main:tenant-1",
            trace_id="trace-1",
            operator_id="mojing:post-turn",
        ):
            await repo.set("tenant-1", "USER.md", "v1")
            await repo.set("tenant-1", "USER.md", "v1")
            await repo.set("tenant-1", "USER.md", "v2")

        doc_id = _document_id("tenant-1", "user", "USER.md")
        self.assertEqual(db.docs[doc_id]["version"], 2)
        self.assertEqual(len(db.versions), 2)
        self.assertEqual(db.versions[0][5], 1)
        self.assertEqual(db.versions[1][5], 2)
        self.assertEqual(db.versions[1][9], "postprocess")
        self.assertEqual(db.versions[1][10], "task-1")
        self.assertEqual(db.versions[1][11], "main:tenant-1")
        self.assertEqual(db.versions[1][12], "trace-1")


if __name__ == "__main__":
    unittest.main()
