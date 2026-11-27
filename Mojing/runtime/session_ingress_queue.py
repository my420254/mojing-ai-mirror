from __future__ import annotations

from collections.abc import Awaitable, Callable

from Mojing.runtime.session_ingress_protocol import SessionIngressItem
from Mojing.runtime.session_ingress_state import SessionIngressStore

SessionIngressAdmissionHook = Callable[[SessionIngressItem], Awaitable[str | None]]


class SessionIngressQueue:

    def __init__(self, store: SessionIngressStore) -> None:
        self._store = store
        self._admission_hooks: list[SessionIngressAdmissionHook] = []

    @property
    def store(self) -> SessionIngressStore:
        return self._store

    def add_admission_hook(self, hook: SessionIngressAdmissionHook) -> None:
        self._admission_hooks.append(hook)

    async def enqueue(self, item: SessionIngressItem) -> SessionIngressItem:
        stored = await self._store.enqueue(item)

        for hook in self._admission_hooks:
            drop_summary = await hook(stored)
            if drop_summary is None:
                continue
            dropped = await self._store.mark_dropped(
                stored.ingress_id, summary=drop_summary
            )
            return dropped or stored

        return stored

    async def get_next_queued(self, session_key: str) -> SessionIngressItem | None:
        return await self._store.get_next_queued(session_key)

    async def claim_next_queued(
        self,
        session_key: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        return await self._store.claim_next_queued(session_key, summary=summary)
