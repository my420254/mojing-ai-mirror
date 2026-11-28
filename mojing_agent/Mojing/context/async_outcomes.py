from __future__ import annotations

from dataclasses import dataclass

from Mojing.context.types import (
    AttentionPacket,
    AttentionProvider,
    ContextBuildContext,
)


@dataclass(slots=True)
class AsyncOutcomeAttentionDispatcher:

    providers: list[AttentionProvider]

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if str(ctx.metadata.get("entrypoint") or "").strip() == "system_activation":
            return []

        packets: list[AttentionPacket] = []
        for provider in self.providers:
            packets.extend(await provider.collect_attention(ctx))
        return packets
