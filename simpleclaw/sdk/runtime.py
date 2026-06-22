"""Assembled Agent runtime container."""

from __future__ import annotations

from typing import Iterable

from simpleclaw.runtime.session_ingress_queue import SessionIngressQueue
from simpleclaw.runtime.session_ingress_scheduler import (
    SessionTurnExecutor,
    SessionTurnScheduler,
)
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.runtime.system_activation import SystemActivationRequest
from simpleclaw.runtime.task_protocol import TaskEnvelope

from simpleclaw.sdk.definition import AgentDefinition
from simpleclaw.sdk.session import AgentSession
from simpleclaw.sdk.stores import RuntimeStoreBundle


class AgentRuntime:
    """Runtime container assembled from AgentDefinitions and harness services."""

    def __init__(
        self,
        *,
        definitions: dict[str, AgentDefinition],
        stores: RuntimeStoreBundle,
        runtime_services: RuntimeServices,
        ingress_queue: SessionIngressQueue,
        turn_executor: SessionTurnExecutor | None = None,
    ) -> None:
        self._definitions = definitions
        self._stores = stores
        self._runtime_services = runtime_services
        self._ingress_queue = ingress_queue
        self._scheduler = (
            SessionTurnScheduler(
                ingress_queue,
                turn_executor,
                result_store=stores.session_turn_result_store,
            )
            if turn_executor is not None
            else None
        )

    @property
    def runtime_services(self) -> RuntimeServices:
        return self._runtime_services

    @property
    def ingress_queue(self) -> SessionIngressQueue:
        return self._ingress_queue

    @property
    def scheduler(self) -> SessionTurnScheduler | None:
        return self._scheduler

    @property
    def stores(self) -> RuntimeStoreBundle:
        return self._stores

    def agent_names(self) -> list[str]:
        return sorted(self._definitions)

    def get_agent(self, name: str) -> AgentDefinition:
        key = str(name or "").strip()
        try:
            return self._definitions[key]
        except KeyError as exc:
            raise KeyError(f"unknown agent definition: {key}") from exc

    def session(
        self,
        *,
        agent: str,
        tenant_key: str,
        session_key: str,
    ) -> AgentSession:
        return AgentSession(
            runtime=self,
            definition=self.get_agent(agent),
            tenant_key=tenant_key,
            session_key=session_key,
        )

    async def start(self) -> None:
        """Connect agent-scoped MCP hubs that are configured on definitions."""
        for hub in self._iter_mcp_hubs():
            await hub.connect_all()

    async def close(self) -> None:
        for hub in self._iter_mcp_hubs():
            await hub.close()

    async def submit_task(self, task: TaskEnvelope, *, tool_name: str | None = None) -> str:
        return await self._runtime_services.submit_task(task, tool_name=tool_name)

    async def submit_system_activation(self, request: SystemActivationRequest):
        session = self.session(
            agent=_agent_from_activation(request, self.agent_names()),
            tenant_key=request.tenant_key,
            session_key=request.session_key,
        )
        return await session.submit_system_activation(request)

    def _iter_mcp_hubs(self) -> Iterable:
        seen: set[int] = set()
        for definition in self._definitions.values():
            hub = definition.mcp_hub
            if hub is None or id(hub) in seen:
                continue
            seen.add(id(hub))
            yield hub


def _agent_from_activation(request: SystemActivationRequest, names: list[str]) -> str:
    raw = str(request.payload_json.get("agent") or request.payload_json.get("agent_name") or "").strip()
    if raw:
        return raw
    if len(names) == 1:
        return names[0]
    raise ValueError(
        "system activation must include payload_json.agent when runtime has multiple agents"
    )
