from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class TurnContext:

    tenant_key: str
    session_key: str
    user_message: str
    assistant_reply: str
    media: list[str] = field(default_factory=list)
    first_token_reply: str = ""
    main_assistant_reply: str = ""
    postprocess_hints: list[dict] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    tool_results: list[dict] = field(default_factory=list)
    tool_invocations: list[dict] = field(default_factory=list)
    runtime_tasks: list[dict] = field(default_factory=list)
    recent_qa: list[dict] = field(default_factory=list)


class PostrunHook(ABC):

    @abstractmethod
    async def on_turn_end(self, ctx: TurnContext) -> None:
        ...
