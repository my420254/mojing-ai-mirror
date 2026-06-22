"""Assembly helpers that map AgentDefinition into harness primitives."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.mcp import MCPResourceProvider, register_mcp_tools
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.tools.base import Tool
from simpleclaw.tools.registry import ToolRegistry

from simpleclaw.sdk.definition import AgentDefinition

if TYPE_CHECKING:
    from simpleclaw.tools.invocation import ToolInvocationStore


def build_context_builder(
    definition: AgentDefinition,
    *,
    tenant_key: str,
    session_key: str,
) -> ContextBuilder:
    dynamic_providers = list(definition.dynamic_context_providers)
    if definition.mcp_hub is not None and definition.mcp_resource_bindings:
        dynamic_providers.append(MCPResourceProvider(
            hub=definition.mcp_hub,
            bindings=list(definition.mcp_resource_bindings),
        ))

    return ContextBuilder(
        stable_sections=list(definition.stable_sections),
        stable_prompt_providers=list(definition.stable_prompt_providers),
        dynamic_context_providers=dynamic_providers,
        attention_providers=list(definition.attention_providers),
        attention_emission_store=definition.attention_emission_store,
        skill_registry=definition.skill_registry,
        include_skill_index=definition.include_skill_index,
        tenant_key=tenant_key,
        cache_lane=definition.effective_cache_lane,
        cache_session_key=session_key,
    )


def build_tool_registry(
    definition: AgentDefinition,
    *,
    runtime_services: RuntimeServices | None,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
    invocation_store: "ToolInvocationStore | None" = None,
) -> ToolRegistry:
    registry = ToolRegistry(
        runtime_services=runtime_services,
        tool_lifecycle=definition.tool_lifecycle,
        invocation_store=definition.invocation_store or invocation_store,
        exposure_state=definition.tool_exposure_state,
    )
    for tool in definition.tools:
        bind_tool_context(
            tool,
            tenant_key=tenant_key,
            session_key=session_key,
            context_builder=context_builder,
            origin_session_key=origin_session_key or session_key,
        )
        registry.register(tool)
    if definition.mcp_hub is not None:
        register_mcp_tools(registry, definition.mcp_hub)
    return registry


def bind_tool_context(
    tool: Tool,
    *,
    tenant_key: str,
    session_key: str,
    context_builder: ContextBuilder | None = None,
    origin_session_key: str | None = None,
) -> None:
    """Attach tenant/session facts to a tool before it enters the registry.

    Existing business tools often expose set_context(); generic tools are still
    observable by ToolExecutionRuntime through the private context attributes.
    """

    setattr(tool, "_tenant_key", tenant_key)
    setattr(tool, "_session_key", session_key)
    setattr(tool, "_origin_session_key", origin_session_key or session_key)
    if context_builder is not None:
        setattr(tool, "_context_builder", context_builder)

    setter = getattr(tool, "set_context", None)
    if not callable(setter):
        return

    kwargs = {
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": origin_session_key or session_key,
        "context_builder": context_builder,
    }
    try:
        signature = inspect.signature(setter)
        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values()):
            accepted = set(kwargs)
        else:
            accepted = {
                name
                for name in signature.parameters
                if name != "self"
            }
    except (TypeError, ValueError):
        accepted = set(kwargs)
    try:
        setter(**{key: value for key, value in kwargs.items() if key in accepted})
    except TypeError:
        # Some legacy tools only accept positional or partial context. The private
        # attributes above still keep ToolExecutionRuntime correctly wired.
        return
