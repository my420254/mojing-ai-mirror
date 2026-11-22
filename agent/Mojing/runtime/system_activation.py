"""
【系统主动唤醒协议 (System Activation Protocol)】

================================================================================
【一、模块定位与设计哲学】
在传统被动型聊天机器人中，智能体只有在用户敲击回车发消息时才会工作。
但在高阶企业级自主智能体（Autonomous Agent）体系中，智能体需要具备**“主动敲门（Proactive Activation）”**的能力：
- 场景 1（后台任务完成）：用户 5 分钟前触发的深度护肤报告生成好了，系统需要主动通知用户；
- 场景 2（定时定时器 Cron）：早上 8 点整，定时提醒用户晨间护肤或执行每日待办检查；
- 场景 3（做梦离线反思 Dream）：夜间离线记忆反思完成，发现了一条关键冲突需要向用户复核；
- 场景 4（外部系统 Webhook 回调）：第三方支付或快递状态更新主动推流进会话。

【二、为什么不能直接调用 `ReactLoop.run()`？】
如果外部每个定时器或回调都各自去调用 `ReactLoop.run()`，会导致致命灾难：
1. 用户此刻正在打字聊天，定时器突然插进来抢占事件循环，产生严重的竞态混乱；
2. 缺乏防抖与去重（例如定时器 1 秒触发了两次，导致给用户重复发两条一模一样的问候）；
3. 缺乏优先级与抢占策略控制。

【三、规范化设计：SystemActivationRequest】
所有“非用户主动发送的事件”全部统一度量衡为 `SystemActivationRequest`，
统一提交进会话入口调度中心（`SessionIngressQueue`），由调度器根据优先级、抢占策略和用户当前忙碌状态优雅分流！
================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from Mojing.runtime.session_ingress_protocol import (
    SessionIngressDeliveryPolicy,
    SessionIngressPreemptPolicy,
    SessionIngressPriority,
)

# 系统主动唤醒事件源枚举
SystemActivationSourceType = Literal[
    "runtime_task",  # 来自后台持久化异步任务完成
    "cron",  # 来自定时任务调度器（如早安提醒）
    "dream",  # 来自离线做梦记忆沉淀反思
    "hook",  # 来自外部业务钩子
    "external_callback",  # 来自第三方系统 Webhook 回调
    "manual",  # 来自运营管理后台手动触发
    "system_monitor",  # 来自系统健康度巡检报警
]


@dataclass(slots=True)
class SystemActivationRequest:
    """系统主动唤醒会话标准请求对象 (Proactive Activation Request)

    【核心属性详解】:
        session_key (str): 目标唤醒的会话标识。
        tenant_key (str): 目标租户标识。
        activation_kind (str): 唤醒业务细分类别（如 "task_completed", "morning_reminder"）。
        summary (str): 唤醒事件简要概述（内部审计使用）。
        reminder_text (str): 注入到智能体提示词中的真实指导语（例如：“后台任务已完成，请通知用户”）。
        task_id (str): 若由异步任务触发，关联的 task_id。
        source_type (SystemActivationSourceType): 来源类型，默认 "runtime_task"。
        source_id (str | None): 来源实体的唯一标识。
        source_session_key (str | None): 发起唤醒的源会话标识（用于跨会话跨智能体联动）。
        business_ref_type (str | None): 关联业务类型（如 "skin_diary"）。
        business_ref_id (str | None): 关联业务 ID。
        priority (SessionIngressPriority): 排队优先级（默认 "low"，绝不抢占真实用户的高优输入）。
        delivery_policy (SessionIngressDeliveryPolicy): 投递策略（默认 "best_effort" 尽力而为）。
        preempt_policy (SessionIngressPreemptPolicy): 抢占策略
            （默认 "drop_if_session_busy_or_user_arrives"，如果用户正在说话则主动放弃，绝不打扰用户）。
        expires_at_ms (int | None): 过期失效时间戳（毫秒），超时未被消费则自动丢弃。
        dedupe_key (str | None): 业务去重键（防止短时间内重复投递相同事件）。
        persist_completion_event (bool): 是否持久化沉淀到完工事件库（用于长期可观测性）。
        payload_json (dict[str, Any]): 附加的业务自定义数据载荷字典。
    """

    session_key: str
    tenant_key: str
    activation_kind: str
    summary: str
    reminder_text: str
    task_id: str = ""
    source_type: SystemActivationSourceType = "runtime_task"
    source_id: str | None = None
    source_session_key: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    priority: SessionIngressPriority = "low"
    delivery_policy: SessionIngressDeliveryPolicy = "best_effort"
    preempt_policy: SessionIngressPreemptPolicy = "drop_if_session_busy_or_user_arrives"
    expires_at_ms: int | None = None
    dedupe_key: str | None = None
    persist_completion_event: bool = True
    payload_json: dict[str, Any] = field(default_factory=dict)

    @property
    def effective_source_id(self) -> str:
        """获取有效来源 ID（优先取 source_id，降级取 task_id）"""
        return str(self.source_id or self.task_id or "").strip()

    def to_payload(self) -> dict[str, Any]:
        """将对象全量转换为无损的字典载荷，供序列化或入队使用"""
        payload = dict(self.payload_json or {})
        payload.update(
            {
                "activation_kind": self.activation_kind,
                "task_id": self.task_id,
                "summary": self.summary,
                "reminder_text": self.reminder_text,
                "source_type": self.source_type,
                "source_id": self.effective_source_id,
                "source_session_key": self.source_session_key,
                "target_session_key": self.session_key,
                "business_ref_type": self.business_ref_type,
                "business_ref_id": self.business_ref_id,
                "dedupe_key": self.dedupe_key,
            }
        )
        return payload
