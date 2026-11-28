from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.api.composition.agents import AgentBundle
from Mojing.api.composition.infrastructure import InfrastructureBundle
from Mojing.context.compressor import ContextCompressor
from Mojing.memory.memory_extract import make_memory_extract_submitter
from Mojing.storage.session_store import SessionStore


@dataclass(slots=True)
class SessionBundle:
    sessions: SessionStore


def build_sessions(
    infra: InfrastructureBundle,
    agents: AgentBundle,
    *,
    ingress_getter: Callable[[], Any | None] | None = None,
) -> SessionBundle:
    del ingress_getter

    main_compressor = ContextCompressor(
        llm=None,
        max_tokens=2200,
        target_tokens=1200,
        min_keep_tokens=500,
        keep_recent_messages=10,
        max_messages=20,
        summary_timeout_s=2.5,
        include_summary_message=False,
    )
    main_memory_extractor = make_memory_extract_submitter(
        runtime=infra.runtime,
        source="main",
    )

    sessions = SessionStore(
        llm=infra.llm,
        main_agent=agents.main_agent,
        session_repo=infra.session_repo,
        tenant_state_repo=infra.tenant_state_repo,
        compressor=main_compressor,
        memory_extractor=main_memory_extractor,
    )
    logger.info("SessionStore 就绪")

    return SessionBundle(
        sessions=sessions,
    )


__all__ = ["SessionBundle", "build_sessions"]
