"""异步任务结果类注意力提供者的派发过滤策略。"""

from __future__ import annotations

from dataclasses import dataclass

from Mojing.context.types import (
    AttentionPacket,
    AttentionProvider,
    ContextBuildContext,
)


@dataclass(slots=True)
class AsyncOutcomeAttentionDispatcher:
    """禁止向系统唤醒（System Activation）轮次重复注入异步任务结果提示。

    系统唤醒载荷本身已显式携带本次需要播报的目标任务结果，若在同一构建流程中继续运行
    异步结果 AttentionProvider，会导致重复播报或混入无关的历史异步任务结果。
    """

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
