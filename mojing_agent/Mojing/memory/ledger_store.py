from __future__ import annotations

from typing import Any, Protocol

from Mojing.memory.ledger import (
    MemoryLedgerDreamStatus,
    MemoryLedgerRecord,
    MemoryLedgerStatus,
    MemorySnapshot,
    now_ms,
)


class MemoryLedgerStore(Protocol):

    async def create_ledger(self, record: MemoryLedgerRecord) -> MemoryLedgerRecord:
        ...

    async def get_ledger(self, ledger_id: str) -> MemoryLedgerRecord | None:
        ...

    async def update_ledger(
        self,
        ledger_id: str,
        *,
        status: MemoryLedgerStatus | None = None,
        runtime_task_id: str | None = None,
        trace_id: str | None = None,
        memory_before: MemorySnapshot | None = None,
        memory_actions: list[dict[str, Any]] | None = None,
        memory_after: MemorySnapshot | None = None,
        business_snapshot: dict[str, Any] | None = None,
        dream_status: MemoryLedgerDreamStatus | None = None,
        last_error: str | None = None,
        metadata: dict[str, Any] | None = None,
        completed: bool = False,
    ) -> MemoryLedgerRecord | None:
        ...

    async def list_dream_pending(
        self,
        *,
        tenant_key: str | None = None,
        source: str | None = None,
        limit: int = 20,
    ) -> list[MemoryLedgerRecord]:
        ...
