from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from Mojing.context.assembler import ContextBuilder
from Mojing.context.types import (
    AttentionPacket,
    AttentionProvider,
    ContextSection,
    DynamicContextProvider,
    StablePromptProvider,
)
from Mojing.subagent.definition import (
    SubagentContextPolicy,
    SubagentKind,
    SubagentResultContract,
    SubagentToolPolicy,
)
from Mojing.subagent.runtime import SubagentPermission, SubagentRunMode
from Mojing.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from Mojing.harness.hooks import PostrunHook
    from Mojing.harness.hooks import TurnContext
    from Mojing.runtime.side_effects import PostTurnEffects


class SubagentBase(ABC):

    @property
    @abstractmethod
    def name(self) -> str:
        ...

    @property
    def kind(self) -> SubagentKind:
        return "persistent"

    @property
    def description(self) -> str:
        return ""

    @property
    def when_to_use(self) -> str:
        return ""

    @property
    def default_run_mode(self) -> SubagentRunMode:
        return "handoff" if self.kind == "persistent" else "background"

    @property
    def context_policy(self) -> SubagentContextPolicy:
        if self.kind == "persistent":
            return "own_session"
        if self.kind == "ephemeral":
            return "inherit_parent_summary"
        return "none"

    @property
    def result_contract(self) -> SubagentResultContract:
        if self.kind == "ephemeral":
            return "artifact_summary"
        if self.kind == "external":
            return "external"
        return "reply_text"

    @property
    def tool_policy(self) -> SubagentToolPolicy:
        return SubagentToolPolicy()

    @property
    def permission_profile(self) -> list[SubagentPermission]:
        return []

    @property
    def model(self) -> str | None:
        return None

    @property
    def max_turns(self) -> int | None:
        return None

    @property
    def metadata(self) -> dict:
        return {}

    def session_key_for(self, tenant_key: str) -> str:
        raise NotImplementedError(f"subagent {self.name!r} does not define a persistent session_key")

    def matches(self, session_key: str) -> bool:
        del session_key
        return False

    async def make_context_builder(self, tenant_key: str) -> ContextBuilder:
        del tenant_key
        raise NotImplementedError(f"subagent {self.name!r} does not define a context builder")

    def make_stable_prompt_providers(
        self,
        tenant_key: str,
    ) -> list[StablePromptProvider]:
        del tenant_key
        return []

    def make_dynamic_context_providers(
        self,
        tenant_key: str,
    ) -> list[DynamicContextProvider]:
        del tenant_key
        return []

    def make_attention_providers(
        self,
        tenant_key: str,
    ) -> list[AttentionProvider]:
        del tenant_key
        return []

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        del tenant_key
        raise NotImplementedError(f"subagent {self.name!r} does not define a tool registry")


    async def fetch_dynamic_context_sections(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
        report_id: str | None = None,
    ) -> list[ContextSection]:
        del tenant_key, message, media, report_id
        return []

    async def prepare_turn_media(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
    ) -> list[str]:
        del tenant_key, message
        return list(media or [])

    async def fetch_attention_packets(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
        report_id: str | None = None,
    ) -> list[AttentionPacket]:
        del tenant_key, message, media, report_id
        return []

    def make_postprocess_hook(self) -> "PostrunHook | None":
        return None

    def make_cold_path_hook(self) -> "PostrunHook | None":
        return None

    def make_post_turn_effects(self) -> "PostTurnEffects | None":
        return None

    async def on_turn_completed(self, ctx: "TurnContext") -> None:
        del ctx
        return None

    def memory_source(self) -> str:
        return self.name
