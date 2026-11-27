"""
【会话单轮执行回执协议 (Session Turn Result Protocol)】

================================================================================
【一、模块定位与设计哲学】
'SessionTurnResult' 是一个会话入口消息('SessionIngressItem')经过调度器消费执行完毕后，
生成的**最小化因果关系运行时回执(Minimal Causality Runtime Receipt)**。

【二、与业务实体的清晰边界解耦】
本回执严格限定在“运行时链路追踪”职责内：
- 它不是一个厚重的业务领域对象(如皮肤报告、工单结果等)；
- 它记录的是因果状态：该消息最终是被“正常递送回答了 (delivered)”、“被防抖规则丢弃了 (dropped)”、
  “被后续更高优的用户插话顶替了 (superseded)”，还是“超时过期了 (expired)”；
- 记录本轮对话由 Assistant 生成的新增消息增量 ('message_delta')；
- 提供便捷属性 'reply_text'，快速获取大模型本轮吐出的最终文本答复。
================================================================================
"""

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
    """会话单轮执行因果回执数据类"""

    ingress_id: str
    status: SessionTurnResultStatus
    message_delta: list[Message] = field(default_factory=list)
    error: str | None = None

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
