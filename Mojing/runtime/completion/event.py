"""
【任务完工事实事件协议 (Runtime Completion Event Protocol)】

================================================================================
【一、模块定位与设计哲学】
'RuntimeCompletionEvent' 是后台异步作业执行到达终态(成功、失败、超时、取消)时产出的
“标准化完工事实契约”。

【二、与底层 MQ/Worker 的清晰解耦】
- 本协议不关心底层 Worker 是通过 Celery、Kafka 还是 Redis Streams 执行的；
- 它只负责完整描述：哪个任务完成、针对哪个租户和会话、最终结果摘要是什么、智能体如果通知用户该说什么('reminder_text')；
- 最关键的是：它携带了 'delivery_policy'(递送策略)，指导下游路由器决定是“主动弹窗打扰用户”
  还是“等用户下次发话时悄悄提醒”。
================================================================================
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from Mojing.runtime.snowflake import next_uuidv7_str
from Mojing.runtime.system_activation import SystemActivationRequest
from Mojing.runtime.timing import now_ms as _now_ms

# 异步任务物理执行结果状态
RuntimeCompletionStatus = Literal[
    "succeeded",  # 后台任务成功完成，业务结果已可用
    "failed",  # 后台任务最终失败，包含错误日志
    "cancelled",  # 后台任务被用户主动取消或策略熔断
    "timed_out",  # 后台任务执行超时
]

# 完工事实在路由器中的消费阶段
RuntimeCompletionConsumeStatus = Literal[
    "pending",  # 完工事实已入库，等待评估路由
    "routed",  # 已成功生成主动唤醒请求 (system activation) 送往入口队列
    "consumed",  # 已被某种方式(主动唤醒或上下文注意力包)正式消费入账
    "dropped",  # 被策略主动放弃(例如发现不需要提醒用户)
    "expired",  # 超出有效期未被消费，自动失效
]

# 完工事实递送给用户的策略选项
RuntimeCompletionDeliveryPolicy = Literal[
    "record_only",  # 仅在后台落盘存档，不打扰用户，也不进入模型 Prompt
    "next_turn_context",  # 绝不主动唤醒；只在用户下次主动说话时，作为注意力数据包 (AttentionPacket) 注入模型
    "notify_when_idle",  # 仅当会话空闲时才主动敲门提醒；若会话正在聊天中，保持 pending 等待空闲
    "notify_or_next_turn",  # 【默认策略】会话空闲时主动敲门通知；若会话正忙，智能降级为用户下一轮说话时注入！
    "force_notify",  # 无论会话多忙，强行尝试发起主动提醒排队
    "external_only",  # 仅供外部前端 UI 轮询展示，不进入大模型大脑
]


def make_completion_event_id(
    *,
    tenant_key: str,
    dedupe_key: str | None = None,
) -> str:
    """根据租户和去重指纹生成确定性的事件 ID (SHA256 前 32 位)，无去重键则使用随机 UUID"""
    tenant = str(tenant_key or "").strip()
    dedupe = str(dedupe_key or "").strip()
    if tenant and dedupe:
        return hashlib.sha256(f"{tenant}:{dedupe}".encode()).hexdigest()[:32]
    return next_uuidv7_str("cevt")


@dataclass(slots=True)
class RuntimeCompletionEvent:
    """待向会话递送的异步任务完工事实对象数据类

    【属性详解】:
        tenant_key (str): 归属租户唯一标识。
        session_key (str): 归属会话唯一标识。
        task_id (str): 关联的异步任务唯一 ID。
        task_type (str): 业务任务类型。
        status (RuntimeCompletionStatus): 任务完工状态 (succeeded / failed / cancelled 等)。
        summary (str): 结果摘要(内部审计与日志)。
        reminder_text (str): 提醒话术指引(供模型参考如何开口告诉用户)。
        source_session_key (str | None): 跨会话调度时的源会话标识。
        source_type (str): 来源实体类型(默认 "runtime_task")。
        source_id (str | None): 来源实体 ID(默认同 task_id)。
        business_ref_type (str | None): 关联的业务对象类型(如 "skin_report")。
        business_ref_id (str | None): 关联的业务对象 ID。
        trace_id (str | None): 链路追踪 ID。
        dedupe_key (str | None): 幂等防重键。
        delivery_policy (RuntimeCompletionDeliveryPolicy): 递送策略(默认 notify_or_next_turn)。
        payload_json (dict[str, Any]): 任务产出的完整结果字典。
        consume_status (RuntimeCompletionConsumeStatus): 当前消费状态(默认 pending)。
        activation_kind (str | None): 转化为主动唤醒请求时的动作细类名。
        activation_ingress_id (str | None): 若转化为了主动唤醒入队，记录对应的 ingress_id。
        consumed_by (str | None): 最终被谁消费(如 "attention_provider" 或 "system_activation")。
        error (str | None): 失败错误日志。
        event_id (str): 事件唯一标识。
        created_at_ms (int): 创建毫秒时间戳。
        updated_at_ms (int): 更新毫秒时间戳。
        expires_at_ms (int | None): 过期失效毫秒时间戳。
    """

    tenant_key: str
    session_key: str
    task_id: str
    task_type: str
    status: RuntimeCompletionStatus
    summary: str
    reminder_text: str
    source_session_key: str | None = None
    source_type: str = "runtime_task"
    source_id: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    trace_id: str | None = None
    dedupe_key: str | None = None
    delivery_policy: RuntimeCompletionDeliveryPolicy = "notify_or_next_turn"
    payload_json: dict[str, Any] = field(default_factory=dict)
    consume_status: RuntimeCompletionConsumeStatus = "pending"
    activation_kind: str | None = None
    activation_ingress_id: str | None = None
    consumed_by: str | None = None
    error: str | None = None
    event_id: str = ""
    created_at_ms: int = field(default_factory=_now_ms)
    updated_at_ms: int = field(default_factory=_now_ms)
    expires_at_ms: int | None = None

    def __post_init__(self) -> None:
        """初始化后校验与默认值自动推导"""
        self.tenant_key = str(self.tenant_key or "").strip()
        self.session_key = str(self.session_key or "").strip()
        self.task_id = str(self.task_id or "").strip()
        self.task_type = str(self.task_type or "").strip()
        self.summary = str(self.summary or "").strip()
        self.reminder_text = str(self.reminder_text or "").strip()
        self.source_type = (
            str(self.source_type or "runtime_task").strip() or "runtime_task"
        )
        if self.source_id is None:
            self.source_id = self.task_id
        if self.activation_kind is None:
            suffix = "completion" if self.status == "succeeded" else self.status
            self.activation_kind = (
                f"{self.task_type}_{suffix}" if self.task_type else suffix
            )
        if not self.event_id:
            self.event_id = make_completion_event_id(
                tenant_key=self.tenant_key,
                dedupe_key=self.dedupe_key,
            )
        # 严格防御校验：四项核心上下文必须完整，绝不允许出现无主事件
        if not self.tenant_key:
            raise ValueError("RuntimeCompletionEvent.tenant_key is required")
        if not self.session_key:
            raise ValueError("RuntimeCompletionEvent.session_key is required")
        if not self.task_id:
            raise ValueError("RuntimeCompletionEvent.task_id is required")
        if not self.task_type:
            raise ValueError("RuntimeCompletionEvent.task_type is required")

    @property
    def effective_source_id(self) -> str:
        """获取有效来源 ID"""
        return str(self.source_id or self.task_id or "").strip()

    def is_expired(self, now_ms: int | None = None) -> bool:
        """检查本完工事件是否已超过有效期"""
        if self.expires_at_ms is None:
            return False
        return (now_ms if now_ms is not None else _now_ms()) >= self.expires_at_ms

    def to_activation_request(self) -> SystemActivationRequest:
        """将完工事件包装转化为主动的会话唤醒请求 (SystemActivationRequest)"""
        payload = dict(self.payload_json or {})
        payload.update(
            {
                "completion_event_id": self.event_id,
                "completion_status": self.status,
                "task_id": self.task_id,
                "task_type": self.task_type,
                "trace_id": self.trace_id,
            }
        )
        return SystemActivationRequest(
            session_key=self.session_key,
            tenant_key=self.tenant_key,
            activation_kind=str(self.activation_kind or ""),
            task_id=self.task_id,
            summary=self.summary,
            reminder_text=self.reminder_text,
            source_type="runtime_task",
            source_id=self.effective_source_id,
            source_session_key=self.source_session_key,
            business_ref_type=self.business_ref_type,
            business_ref_id=self.business_ref_id,
            dedupe_key=self.dedupe_key or self.event_id,
            expires_at_ms=self.expires_at_ms,
            persist_completion_event=False,
            payload_json=payload,
        )

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典字典"""
        return asdict(self)
