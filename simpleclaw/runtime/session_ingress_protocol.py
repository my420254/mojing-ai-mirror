"""
【会话入口统一调度协议 (Session Ingress Protocol)】

================================================================================
【一、模块定位与设计哲学】
在多用户、全双工的大模型智能体应用中，会话输入不是单一线性的：
- 用户可能以每秒 3 条的速度连续打字（如“在吗”、“帮我看看这个”、“算了我改主意了”）；
- 后台异步任务、Cron 定时提醒可能在任意时刻并发尝试敲门唤醒会话；
- 如果直接让每次输入都并发启动一个 ReActLoop，会话状态必然错乱崩溃！

【二、分层架构职责】
本模块是会话所有输入的“收口与调度总闸门”：
1. 它不关心具体的业务逻辑（不关心是查天气还是算护肤报告）；
2. 它严格定义：谁能申请开一轮对话？以何种优先级排队？遭遇抢占时该保全还是丢弃？
3. 状态机完备性：清晰界定 `queued -> dispatching -> delivered / dropped / superseded / expired / failed`
   的完整生命周期流转，杜绝因调度歧义导致的请求丢失。
================================================================================
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

# 消息入口类型：真实人类用户发言 vs 系统主动唤醒事件
SessionIngressMessageType = Literal["user_message", "system_activation"]

# 调度优先级：用户发言默认为 high，系统后台通知默认为 low
SessionIngressPriority = Literal["high", "low"]

# 轮次类型：面向用户的对话轮次 vs 面向系统的静默/主动交互轮次
SessionIngressTurnKind = Literal["user_turn", "system_turn"]

# 投递可靠性保障策略：必须保证执行 (must_run) vs 尽力而为可丢弃 (best_effort)
SessionIngressDeliveryPolicy = Literal["must_run", "best_effort"]

# 抢占与冲突淘汰策略：
# - keep: 绝不丢弃，顽强排队等待；
# - drop_if_session_busy: 如果当前会话正在被大模型占用输出，则主动放弃；
# - drop_if_user_arrives: 如果真实用户进场发言，本条系统通知立刻让路放弃；
# - drop_if_session_busy_or_user_arrives: 只要会话忙碌或者有用户消息到达，立刻自动淘汰。
SessionIngressPreemptPolicy = Literal[
    "keep",
    "drop_if_session_busy",
    "drop_if_user_arrives",
    "drop_if_session_busy_or_user_arrives",
]

# 会话入口消息状态机终态与流转态
SessionIngressStatus = Literal[
    "queued",  # 已进入等待队列，等待调度器评估并捞取
    "dispatching",  # 调度器已选中本条消息，正准备派发给 turn runner 执行
    "delivered",  # 消息已成功派发并驱动一轮对话完成
    "dropped",  # 触发防抖或抢占策略被预期内主动放弃（正常调度决策，非系统异常）
    "superseded",  # 被同类型更新的消息（如用户发了更新的修改意图）顶替覆盖
    "expired",  # 超过了设定的最大等待时间 (expires_at_ms) 未被消费，超时失效
    "failed",  # 在派发调度或执行过程中抛出未捕获异常
]

# 单条调度执行结果状态
SessionIngressDispatchStatus = Literal["delivered", "dropped"]


def _now_ms() -> int:
    """获取当前系统毫秒时间戳"""
    return int(time.time() * 1000)


def make_ingress_id() -> str:
    """生成全局唯一的会话入口消息追踪 ID (UUID4 纯十六进制小写)"""
    return uuid.uuid4().hex


@dataclass(slots=True)
class SessionIngressItem:
    """进入会话等待调度的标准输入项实体

    【属性详解】:
        session_key (str): 归属的目标会话 ID。
        message_type (SessionIngressMessageType): 消息类别 ("user_message" / "system_activation")。
        payload_json (dict[str, Any]): 消息的具体业务载荷字典（如 {"content": "用户发言"}）。
        tenant_key (str | None): 归属的多租户隔离标识。
        priority (SessionIngressPriority): 调度优先级（默认 "high"）。
        turn_kind (SessionIngressTurnKind): 触发的轮次类型（默认 "user_turn"）。
        delivery_policy (SessionIngressDeliveryPolicy): 投递要求（默认 "must_run" 必达）。
        preempt_policy (SessionIngressPreemptPolicy): 抢占策略（默认 "keep" 保持等待）。
        source (str): 请求发起来源（如 "app", "cron", "wechat", "websocket"）。
        dedupe_key (str | None): 去重业务指纹（相同 dedupe_key 的消息防重复入队）。
        expires_at_ms (int | None): 毫秒过期时间戳，超时自动失效。
        status (SessionIngressStatus): 当前状态机阶段（默认 "queued"）。
        summary (str | None): 可读摘要（审计与日志呈现）。
        error (str | None): 调度失败时的错误描述堆栈。
        ingress_id (str): 唯一流水号。
        created_at_ms (int): 入队创建时间戳。
        updated_at_ms (int): 最近状态刷新时间戳。
    """

    session_key: str
    message_type: SessionIngressMessageType
    payload_json: dict[str, Any]
    tenant_key: str | None = None
    priority: SessionIngressPriority = "high"
    turn_kind: SessionIngressTurnKind = "user_turn"
    delivery_policy: SessionIngressDeliveryPolicy = "must_run"
    preempt_policy: SessionIngressPreemptPolicy = "keep"
    source: str = "unknown"
    dedupe_key: str | None = None
    expires_at_ms: int | None = None
    status: SessionIngressStatus = "queued"
    summary: str | None = None
    error: str | None = None
    ingress_id: str = field(default_factory=make_ingress_id)
    created_at_ms: int = field(default_factory=_now_ms)
    updated_at_ms: int = field(default_factory=_now_ms)

    @classmethod
    def user_message(
        cls,
        *,
        session_key: str,
        tenant_key: str | None,
        content: str,
        source: str = "app",
        payload_json: dict[str, Any] | None = None,
    ) -> SessionIngressItem:
        """快捷工厂方法：构造高优先级、必达、不可丢弃的真实用户发言消息项"""
        payload = {"content": content}
        if payload_json:
            payload.update(payload_json)
        return cls(
            session_key=session_key,
            tenant_key=tenant_key,
            message_type="user_message",
            priority="high",
            turn_kind="user_turn",
            delivery_policy="must_run",
            preempt_policy="keep",
            source=source,
            payload_json=payload,
        )

    @classmethod
    def system_activation(
        cls,
        *,
        session_key: str,
        tenant_key: str | None,
        payload_json: dict[str, Any],
        source: str,
        priority: SessionIngressPriority = "low",
        delivery_policy: SessionIngressDeliveryPolicy = "best_effort",
        preempt_policy: SessionIngressPreemptPolicy = "drop_if_session_busy_or_user_arrives",
        dedupe_key: str | None = None,
        expires_at_ms: int | None = None,
        summary: str | None = None,
    ) -> SessionIngressItem:
        """快捷工厂方法：构造低优先级、尽力而为、可被用户抢占让路的系统主动唤醒项"""
        return cls(
            session_key=session_key,
            tenant_key=tenant_key,
            message_type="system_activation",
            priority=priority,
            turn_kind="system_turn",
            delivery_policy=delivery_policy,
            preempt_policy=preempt_policy,
            source=source,
            payload_json=dict(payload_json or {}),
            dedupe_key=dedupe_key,
            expires_at_ms=expires_at_ms,
            summary=summary,
        )

    def is_terminal(self) -> bool:
        """判定当前消息是否已达到不可逆的生命周期终态"""
        return self.status in {
            "delivered",
            "dropped",
            "superseded",
            "expired",
            "failed",
        }

    def is_expired(self, now_ms: int | None = None) -> bool:
        """判定当前消息是否已超过预设的失效时间戳"""
        if self.expires_at_ms is None:
            return False
        current = _now_ms() if now_ms is None else now_ms
        return current >= self.expires_at_ms

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典字典结构"""
        return asdict(self)


@dataclass(slots=True)
class SessionIngressDispatchResult:
    """Turn 运行器在尝试派发消费某条 ingress 项后的执行收据"""

    status: SessionIngressDispatchStatus  # 调度执行状态 ("delivered" 成功递送 或 "dropped" 决定放弃)
    summary: str | None = None  # 调度决策备注说明

    @classmethod
    def delivered(cls, summary: str | None = None) -> SessionIngressDispatchResult:
        """快捷工厂：成功派发并驱动一轮对话"""
        return cls(status="delivered", summary=summary)

    @classmethod
    def dropped(cls, summary: str | None = None) -> SessionIngressDispatchResult:
        """快捷工厂：按调度规则主动放弃消费本条消息"""
        return cls(status="dropped", summary=summary)


@dataclass(slots=True)
class SessionIngressReceipt:
    """入队操作完成后立即同步返回给调用方的凭据回执 (Asynchronous Acceptance Receipt)

    【设计考量】
    当调用方选择异步排队模式时，不能同步阻塞等待大模型思考回答，
    系统会立刻向其颁发本凭据，包含当前的 `ingress_id` 和 `status="queued"`。
    调用方后续可凭借该 ID 轮询或通过 WebSocket 监听后续执行进度。
    """

    ingress_id: str
    session_key: str
    status: SessionIngressStatus
    message_type: SessionIngressMessageType
    turn_kind: SessionIngressTurnKind
    source: str = "unknown"
    summary: str | None = None
    error: str | None = None
    created_at_ms: int = 0
    updated_at_ms: int = 0

    @classmethod
    def from_item(cls, item: SessionIngressItem) -> SessionIngressReceipt:
        """从 SessionIngressItem 镜像提取只读公开回执字段"""
        return cls(
            ingress_id=item.ingress_id,
            session_key=item.session_key,
            status=item.status,
            message_type=item.message_type,
            turn_kind=item.turn_kind,
            source=item.source,
            summary=item.summary,
            error=item.error,
            created_at_ms=item.created_at_ms,
            updated_at_ms=item.updated_at_ms,
        )
