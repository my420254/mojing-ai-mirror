"""
【会话单轮执行回执协议 (Session Turn Result Protocol)】

================================================================================
【一、模块定位与设计哲学】
`SessionTurnResult` 是一个会话入口消息（`SessionIngressItem`）经过调度器消费执行完毕后，
生成的**最小化因果关系运行时回执（Minimal Causality Runtime Receipt）**。

【二、与业务实体的清晰边界解耦】
本回执严格限定在“运行时链路追踪”职责内：
- 它不是一个厚重的业务领域对象（如皮肤报告、工单结果等）；
- 它记录的是因果状态：该消息最终是被“正常递送回答了 (delivered)”、“被防抖规则丢弃了 (dropped)”、
  “被后续更高优的用户插话顶替了 (superseded)”，还是“超时过期了 (expired)”；
- 记录本轮对话由 Assistant 生成的新增消息增量 (`message_delta`)；
- 提供便捷属性 `reply_text`，快速获取大模型本轮吐出的最终文本答复。
================================================================================
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from simpleclaw.core.messages import AssistantMessage, Message

# 会话单轮执行终态枚举
SessionTurnResultStatus = Literal[
    "delivered",    # 成功递送并完成生成
    "dropped",      # 触发合并防抖或忙碌策略被静默丢弃
    "superseded",   # 被后续到达的更高优先级用户输入所顶替覆写
    "expired",      # 在排队等待队列中超时过期
    "failed",       # 推理或工具执行异常崩溃
]


@dataclass(slots=True)
class SessionTurnResult:
    """会话单轮执行因果回执数据类"""

    ingress_id: str                              # 关联的会话入口入队消息 ID
    status: SessionTurnResultStatus             # 执行终态
    message_delta: list[Message] = field(default_factory=list)  # 本轮生成的新增消息列表
    error: str | None = None                     # 失败时的错误信息

    @property
    def reply_text(self) -> str:
        """从新增消息列表中提取并拼接 Assistant 助手的纯文本答复"""
        return "".join(
            str(message.content)
            for message in self.message_delta
            if isinstance(message, AssistantMessage)
        )


class SessionTurnResultStore(Protocol):
    """会话单轮回执持久化存储抽象契约 (Protocol)"""

    async def save(self, result: SessionTurnResult) -> SessionTurnResult:
        """保存单轮执行回执"""
        ...

    async def get(self, ingress_id: str) -> SessionTurnResult | None:
        """根据 ingress_id 查询对应的单轮执行回执"""
        ...


class InMemorySessionTurnResultStore:
    """内存型单轮执行回执存储库（用于单元测试、轻量独立运行或本地 Demo）"""

    def __init__(self) -> None:
        """初始化内存表与线程锁"""
        self._results: dict[str, SessionTurnResult] = {}
        self._lock = asyncio.Lock()

    async def save(self, result: SessionTurnResult) -> SessionTurnResult:
        """浅拷贝防外部并发篡改后存入内存表"""
        stored = replace(result, message_delta=list(result.message_delta))
        async with self._lock:
            self._results[stored.ingress_id] = stored
        return stored

    async def get(self, ingress_id: str) -> SessionTurnResult | None:
        """根据入口消息 ID 查找回执"""
        async with self._lock:
            result = self._results.get(str(ingress_id or "").strip())
            if result is None:
                return None
            return replace(result, message_delta=list(result.message_delta))
