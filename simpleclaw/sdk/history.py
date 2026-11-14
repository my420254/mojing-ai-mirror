"""
【SessionHistoryStore 会话消息历史存储协议 (Session History Store Protocol)】

================================================================================
【设计背景: 绝对序号与滑动窗口截断】
在长会话场景下,对话消息可能多达数千条。如果每次都把成千上万条消息全量捞出来,
不仅会撑爆内存,还会严重拖慢大模型响应。

SimpleClaw 设计了 `history_offset` 与 `start_seq` 序号机制:
1. `history_offset`:
   记录当前保留在活跃窗口中的第一条消息在整个会话生命周期中的绝对位置。
   例如总共聊了 100 轮,前 80 轮已经被滑窗丢弃并压缩为长效记忆,
   则当前内存里只有 20 条消息,`history_offset = 80`。
2. `start_seq`:
   追加消息时若指定了 `start_seq`,系统能够精确执行片段替换(Slice Replace),
   用于处理分支推演、回滚重试或纠正上一步的生成内容。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from simpleclaw.core.messages import Message


@dataclass(slots=True)
class SessionHistorySnapshot:
    """从存储库中加载出的会话历史滑动窗口快照 (History Snapshot)。

    【属性详解】:
        messages (list[Message]):
            【作用】当前窗口内保留的所有活跃消息列表 (UserMessage / AssistantMessage / ToolResultMessage)。
        history_offset (int):
            【作用】窗口内第一条消息(`messages[0]`)所对应的全局绝对序列号偏移量。
            默认纯内存全量模式下为 0;若前面历史已被截断,此值大于 0。
        consolidated_from (int):
            【作用】已经被归纳提取为记忆的截止序列号,用于避免对同一段历史重复提炼。
    """

    messages: list[Message]
    history_offset: int = 0
    consolidated_from: int = 0


class SessionHistoryStore(Protocol):
    """SDK 统一纳管的会话历史存储协议契约 (Storage Protocol Contract)。"""

    async def load_messages(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> SessionHistorySnapshot:
        """加载指定租户与会话的活跃历史消息窗口。"""
        ...

    async def append_messages(
        self,
        *,
        tenant_key: str,
        session_key: str,
        messages: list[Message],
        start_seq: int | None = None,
        history_offset: int | None = None,
    ) -> None:
        """追加或重写会话历史消息。

        【参数】:
            tenant_key (str): 租户隔离键。
            session_key (str): 会话隔离键。
            messages (list[Message]): 本轮新增的消息列表。
            start_seq (int | None): 起始序列号,若指定则从该绝对位置开始覆盖截断写入。
            history_offset (int | None): 最新的滑窗头部偏移量。
        """
        ...


class InMemorySessionHistoryStore:
    """基于进程内内存字典的会话历史存储实现 (In-Memory Store)。

    【并发控制】:
    内置 `asyncio.Lock()`,确保多协程并发写入同一会话历史时的线程安全与顺序一致性。
    """

    def __init__(self) -> None:
        # 内存存储结构: {(tenant_key, session_key): [Message, ...]}
        self._messages: dict[tuple[str, str], list[Message]] = {}
        # 记录各会话当前的滑窗绝对偏移量: {(tenant_key, session_key): offset}
        self._offsets: dict[tuple[str, str], int] = {}
        self._lock = asyncio.Lock()

    async def load_messages(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> SessionHistorySnapshot:
        """加载历史快照,安全返回已有列表的浅拷贝副本,防止调用方直接篡改内部状态。"""
        key = _key(tenant_key, session_key)
        async with self._lock:
            return SessionHistorySnapshot(
                messages=list(self._messages.get(key) or []),
                history_offset=int(self._offsets.get(key) or 0),
            )

    async def append_messages(
        self,
        *,
        tenant_key: str,
        session_key: str,
        messages: list[Message],
        start_seq: int | None = None,
        history_offset: int | None = None,
    ) -> None:
        """追加或精准覆盖写入消息。

        【执行步骤】:
        1. 检查 `history_offset`,若发生滑窗推进,主动剔除过期的前置老消息;
        2. 若未指定 `start_seq`,直接追加(`extend`)到尾部;
        3. 若指定了 `start_seq`,计算本地窗口相对索引 `local_start`,执行切片覆写。
        """
        if not messages:
            return
        key = _key(tenant_key, session_key)
        async with self._lock:
            existing = list(self._messages.get(key) or [])
            offset = int(self._offsets.get(key) or 0)

            # 1. 处理滑窗头部截断 (Drop Old Messages)
            if history_offset is not None and int(history_offset) > offset:
                drop = min(int(history_offset) - offset, len(existing))
                existing = existing[drop:]
                offset = int(history_offset)

            # 2. 处理尾部追加或局部覆盖
            if start_seq is None:
                existing.extend(messages)
            else:
                local_start = max(0, int(start_seq) - offset)
                existing = existing[:local_start] + list(messages)

            self._messages[key] = existing
            self._offsets[key] = offset


def _key(tenant_key: str, session_key: str) -> tuple[str, str]:
    """生成字典联合检索元组键 `(tenant_key, session_key)`。"""
    return (str(tenant_key or ""), str(session_key or ""))
