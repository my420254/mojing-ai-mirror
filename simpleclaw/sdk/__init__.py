"""Agent Runtime SDK assembly layer.

The SDK layer intentionally stays above the harness primitives. It gives
applications a stable way to declare agents, assemble runtime services, and
enter sessions without hiding the underlying extension points.
"""

from simpleclaw.sdk.definition import AgentDefinition
from simpleclaw.sdk.builder import AgentRuntimeBuilder
from simpleclaw.sdk.history import InMemorySessionHistoryStore, SessionHistorySnapshot, SessionHistoryStore
from simpleclaw.sdk.runtime import AgentRuntime
from simpleclaw.sdk.session import AgentSession
from simpleclaw.sdk.stores import RuntimeStoreBundle
from simpleclaw.sdk.turn_executor import DefaultSessionTurnExecutor
from simpleclaw.runtime.session_turn_result import (
    InMemorySessionTurnResultStore,
    SessionTurnResult,
    SessionTurnResultStore,
)

__all__ = [
    "AgentDefinition",
    "AgentRuntime",
    "AgentRuntimeBuilder",
    "AgentSession",
    "DefaultSessionTurnExecutor",
    "InMemorySessionHistoryStore",
    "InMemorySessionTurnResultStore",
    "RuntimeStoreBundle",
    "SessionHistorySnapshot",
    "SessionHistoryStore",
    "SessionTurnResult",
    "SessionTurnResultStore",
]
