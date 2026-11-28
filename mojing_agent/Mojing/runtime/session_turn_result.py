from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from Mojing.llm.messages import AssistantMessage
from Mojing.llm.messages import Message

SessionTurnResultStatus = Literal[
    "delivered",
    "dropped",
    "superseded",
    "expired",
    "failed",
]


@dataclass(slots=True)
class SessionTurnResult:

    ingress_id: str
    status: SessionTurnResultStatus
    message_delta: list[Message] = field(default_factory=list)
    error: str | None = None

    @property
    def reply_text(self) -> str:
        return "".join(
            str(message.content)
            for message in self.message_delta
            if isinstance(message, AssistantMessage)
        )


class SessionTurnResultStore(Protocol):

    async def save(self, result: SessionTurnResult) -> SessionTurnResult:
        ...

    async def get(self, ingress_id: str) -> SessionTurnResult | None:
        ...
