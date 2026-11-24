"""面向低优先级睡眠巩固任务(Dream)的 Mojing 入口拥塞与准入上下文适配层。"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from Mojing.dream import DreamAdmissionContext, DreamCandidate

if TYPE_CHECKING:
    from Mojing.api.session_ingress import MainSessionIngressCoordinator


class MojingDreamAdmissionContextBuilder:
    """将 Mojing 实时入口负载/并发状态翻译为通用 Dream 准入控制器可消费的决策事实。"""

    def __init__(
        self,
        *,
        ingress_getter: Callable[[], MainSessionIngressCoordinator | None],
    ) -> None:
        self._ingress_getter = ingress_getter

    async def build(self, candidate: DreamCandidate) -> DreamAdmissionContext:
        ingress = self._ingress_getter()
        if ingress is None:
            return DreamAdmissionContext(metadata={"ingress_available": False})

        pending = await ingress.store.list_pending(session_key=None, limit=100)
        pending = [
            item
            for item in pending
            if str(item.tenant_key or "") == candidate.tenant_key
        ]
        session_keys = _candidate_session_keys(candidate)
        user_pending = any(item.message_type == "user_message" for item in pending)
        activation_pending = any(
            item.message_type == "system_activation" for item in pending
        )
        immediate_ledger_trigger = str(
            getattr(candidate, "reason", "") or ""
        ).startswith("memory_ledger:") and os.getenv(
            "MOJING_DREAM_IMMEDIATE_ON_LEDGER", "0"
        ).strip().lower() not in {"1", "true", "yes"}
        any_scheduler_busy = bool(
            getattr(getattr(ingress, "scheduler", None), "_busy_sessions", None)
        )
        session_busy = (
            immediate_ledger_trigger
            or any_scheduler_busy
            or any(
                [
                    await ingress.scheduler.is_busy(session_key)
                    for session_key in session_keys
                ]
            )
        )
        return DreamAdmissionContext(
            session_busy=session_busy,
            user_ingress_pending=user_pending,
            higher_priority_activation_pending=activation_pending,
            metadata={
                "ingress_available": True,
                "pending_ingress_count": len(pending),
                "pending_user_ingress_count": sum(
                    1 for item in pending if item.message_type == "user_message"
                ),
                "pending_activation_count": sum(
                    1 for item in pending if item.message_type == "system_activation"
                ),
                "session_keys": session_keys,
            },
        )


def _candidate_session_keys(candidate: DreamCandidate) -> list[str]:
    signal = (
        candidate.payload.get("signal") if isinstance(candidate.payload, dict) else None
    )
    signal = signal if isinstance(signal, dict) else {}
    payload = signal.get("payload") if isinstance(signal.get("payload"), dict) else {}
    session_keys = [
        str(item or "").strip()
        for item in payload.get("session_keys") or []
        if str(item or "").strip()
    ]
    if candidate.session_key and candidate.session_key not in session_keys:
        session_keys.append(candidate.session_key)
    if not session_keys:
        session_keys.append(f"main:{candidate.tenant_key}")
    return session_keys
