"""Session-level entry points for the Runtime SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, AsyncIterator

from simpleclaw.context.providers import AttentionPacket, ContextSection
from simpleclaw.core.events import DoneEvent, ErrorEvent, Event, TextEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.core.messages import Message
from simpleclaw.runtime.session_ingress_protocol import SessionIngressItem
from simpleclaw.runtime.system_activation import SystemActivationRequest

from simpleclaw.sdk.assembly import build_context_builder, build_tool_registry

if TYPE_CHECKING:
    from simpleclaw.sdk.definition import AgentDefinition
    from simpleclaw.sdk.runtime import AgentRuntime


@dataclass(slots=True)
class AgentSessionRunResult:
    """Convenience result for non-streaming SDK session runs."""

    messages: list[Message]
    reply_text: str
    error: str | None = None
    events: list[Event] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None


class AgentSession:
    """Tenant/session-scoped entry point into an assembled AgentRuntime."""

    def __init__(
        self,
        *,
        runtime: "AgentRuntime",
        definition: "AgentDefinition",
        tenant_key: str,
        session_key: str,
    ) -> None:
        self._runtime = runtime
        self._definition = definition
        self.tenant_key = str(tenant_key or "").strip()
        self.session_key = str(session_key or "").strip()
        if not self.tenant_key:
            raise ValueError("tenant_key is required")
        if not self.session_key:
            raise ValueError("session_key is required")

    @property
    def agent_name(self) -> str:
        return self._definition.name

    async def submit_user_message(
        self,
        content: str,
        *,
        source: str = "sdk",
        payload_json: dict | None = None,
        drain: bool = True,
    ) -> SessionIngressItem:
        item = SessionIngressItem.user_message(
            session_key=self.session_key,
            tenant_key=self.tenant_key,
            content=content,
            source=source,
            payload_json={
                "agent": self.agent_name,
                **dict(payload_json or {}),
            },
        )
        queued = await self._runtime.ingress_queue.enqueue(item)
        if drain and self._runtime.scheduler is not None:
            await self._runtime.scheduler.drain(self.session_key)
        return queued

    async def submit_system_activation(
        self,
        request: SystemActivationRequest,
        *,
        drain: bool = True,
    ) -> SessionIngressItem:
        payload = request.to_payload()
        payload.setdefault("agent", self.agent_name)
        item = SessionIngressItem.system_activation(
            session_key=request.session_key,
            tenant_key=request.tenant_key,
            payload_json=payload,
            source=request.source_type,
            priority=request.priority,
            delivery_policy=request.delivery_policy,
            preempt_policy=request.preempt_policy,
            dedupe_key=request.dedupe_key,
            expires_at_ms=request.expires_at_ms,
            summary=request.summary,
        )
        queued = await self._runtime.ingress_queue.enqueue(item)
        if drain and self._runtime.scheduler is not None:
            await self._runtime.scheduler.drain(request.session_key)
        return queued

    async def stream_react(
        self,
        user_input: str,
        *,
        history: list[Message] | None = None,
        query: str | None = None,
        media: list[str] | None = None,
        model_media: list[str] | None = None,
        persist_user_input: bool = True,
        dynamic_context_sections: list[ContextSection] | None = None,
        attention_packets: list[AttentionPacket] | None = None,
        context_metadata: dict | None = None,
        history_offset: int = 0,
        consolidated_from: int = 0,
    ) -> AsyncIterator[Event]:
        """Run one ReAct execution directly through the assembled harness.

        This is a convenience entry for tests and simple integrations. Production
        applications should usually enter through SessionIngress so user/system
        competition remains governed by the scheduler.
        """

        loop = ReactLoop(
            llm=self._definition.llm,
            tool_registry=build_tool_registry(
                self._definition,
                runtime_services=self._runtime.runtime_services,
                tenant_key=self.tenant_key,
                session_key=self.session_key,
                invocation_store=self._runtime.stores.invocation_store,
            ),
            max_iterations=self._definition.max_iterations,
            context_builder=build_context_builder(
                self._definition,
                tenant_key=self.tenant_key,
                session_key=self.session_key,
            ),
            compressor=self._definition.compressor,
        )
        loop.messages = list(history or [])
        loop.history_offset = history_offset
        loop.consolidated_from = consolidated_from

        metadata = {
            "agent": self.agent_name,
            "tenant_key": self.tenant_key,
            "session_key": self.session_key,
            **dict(self._definition.metadata or {}),
            **dict(context_metadata or {}),
        }
        async for event in loop.run(
            user_input,
            query=query,
            media=media,
            model_media=model_media,
            persist_user_input=persist_user_input,
            dynamic_context_sections=dynamic_context_sections,
            attention_packets=attention_packets,
            context_metadata=metadata,
        ):
            yield event

    async def run_react(
        self,
        user_input: str,
        *,
        history: list[Message] | None = None,
        **kwargs,
    ) -> AgentSessionRunResult:
        events: list[Event] = []
        text: list[str] = []
        error: str | None = None
        loop = self._make_loop()
        loop.messages = list(history or [])
        loop.history_offset = int(kwargs.pop("history_offset", 0) or 0)
        loop.consolidated_from = int(kwargs.pop("consolidated_from", 0) or 0)

        metadata = {
            "agent": self.agent_name,
            "tenant_key": self.tenant_key,
            "session_key": self.session_key,
            **dict(self._definition.metadata or {}),
            **dict(kwargs.pop("context_metadata", None) or {}),
        }
        async for event in loop.run(
            user_input,
            context_metadata=metadata,
            **kwargs,
        ):
            events.append(event)
            if isinstance(event, TextEvent):
                text.append(event.token)
            elif isinstance(event, ErrorEvent):
                error = event.message
            elif isinstance(event, DoneEvent):
                pass
        return AgentSessionRunResult(
            messages=loop.messages,
            reply_text="".join(text),
            error=error,
            events=events,
        )

    def _make_loop(self) -> ReactLoop:
        return ReactLoop(
            llm=self._definition.llm,
            tool_registry=build_tool_registry(
                self._definition,
                runtime_services=self._runtime.runtime_services,
                tenant_key=self.tenant_key,
                session_key=self.session_key,
                invocation_store=self._runtime.stores.invocation_store,
            ),
            max_iterations=self._definition.max_iterations,
            context_builder=build_context_builder(
                self._definition,
                tenant_key=self.tenant_key,
                session_key=self.session_key,
            ),
            compressor=self._definition.compressor,
        )
