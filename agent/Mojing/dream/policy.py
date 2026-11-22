"""
【DreamAdmissionPolicy 梦境准入风控策略 (Dream Admission Policy)】

================================================================================
【核心设计铁律: 梦境永远向用户让道 (Dream Yields to User Work)】
在设计自主进化的 Agent 系统时,必须守住一个绝对底线:
- 「用户体验与即时响应永远是第一优先级的!」
- 绝对不能出现"后台正在做梦反思,导致前台用户提问卡顿或被拒绝"的恶劣情况。

准入策略引擎(Admission Policy)充当了梦境系统的"严格海关":
1. 实时嗅探当前会话状态:
   - 会话忙碌中 (`session_busy`)? -> 拒签 (`deny`)!
   - 用户正在输入队列中 (`user_ingress_pending`)? -> 拒签 (`deny`)!
   - 存在更高优先级的系统激活事件 (`higher_priority_activation_pending`)? -> 拒签 (`deny`)!
2. 并发度与重入防护:
   - 同一个作用域已有任务正在运行 (`scope_already_running`)? -> 拒签,严防并发冲突与脏读脏写!
3. 冷却时间保护机制 (`cooldown`):
   - 距上一次成功做梦的时间是否小于冷却门槛(默认 30 分钟)?
   - 如果刚做完梦不到 5 分钟,即使有信号也坚决拒签,彻底杜绝频繁调用大模型造成的算力浪费。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from Mojing.dream.protocol import DreamCandidate, now_ms


@dataclass(slots=True)
class DreamAdmissionContext:
    """准入裁决时所依据的即时运行时事实环境 (Runtime Admission Facts)。

    【属性详解】:
        session_busy (bool):
            【作用】当前会话是否正忙(例如正在流式吐字给用户,或正处于 ReAct 思考循环中)。
        user_ingress_pending (bool):
            【作用】前端用户的最新消息是否已经到达网关消息队列,等待被 Agent 处理。
        higher_priority_activation_pending (bool):
            【作用】是否有系统级关键任务(如硬件指令下发、支付回调)处于待命中。
        running_scope_keys (set[str]):
            【作用】当前全系统正在运行中的所有梦境作用域键集合。
        last_succeeded_at_ms (int | None):
            【作用】本作用域上一次成功完结梦境任务的时间戳(毫秒)。
        min_interval_ms (int):
            【作用】两次成功梦境之间的最小防抖冷却间隔,默认为 30 分钟 (30 * 60 * 1000 毫秒)。
        force (bool):
            【作用】是否为管理员强制触发模式(若是,则无视一切检查强制放行)。
        now_ms (int):
            【作用】当前判断基准时间戳(毫秒)。
        metadata (dict[str, Any]):
            【作用】附加扩展判定事实。
    """

    session_busy: bool = False
    user_ingress_pending: bool = False
    higher_priority_activation_pending: bool = False
    running_scope_keys: set[str] = field(default_factory=set)
    last_succeeded_at_ms: int | None = None
    min_interval_ms: int = 30 * 60 * 1000
    force: bool = False
    now_ms: int = field(default_factory=now_ms)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DreamAdmissionDecision:
    """准入控制评估给出的最终正式裁决书 (Admission Decision Record)。

    【属性详解】:
        allowed (bool):
            【作用】是否获准执行。True 为放行准入,False 为拦截驳回。
        reason (str):
            【作用】标准机器可读判定原因标签(如 `"admitted"`, `"session_busy"`, `"cooldown"` 等)。
        candidate_id (str):
            【作用】被裁决的候选人 ID。
        scope_key (str):
            【作用】候选人所属的作用域键。
        notes (list[str]):
            【作用】人类可读的补充调试注记(如 `["elapsed_ms=120000", "min_interval_ms=1800000"]`)。
    """

    allowed: bool
    reason: str
    candidate_id: str
    scope_key: str
    notes: list[str] = field(default_factory=list)

    @classmethod
    def allow(
        cls, candidate: DreamCandidate, *, reason: str = "admitted"
    ) -> DreamAdmissionDecision:
        """工厂方法: 快速签署放行准入裁决。"""
        return cls(
            allowed=True,
            reason=reason,
            candidate_id=candidate.candidate_id,
            scope_key=candidate.scope_key,
        )

    @classmethod
    def deny(
        cls,
        candidate: DreamCandidate,
        *,
        reason: str,
        notes: list[str] | None = None,
    ) -> DreamAdmissionDecision:
        """工厂方法: 快速签署驳回拦截裁决。"""
        return cls(
            allowed=False,
            reason=reason,
            candidate_id=candidate.candidate_id,
            scope_key=candidate.scope_key,
            notes=list(notes or []),
        )


class DreamAdmissionPolicy:
    """默认的低优先级梦境准入策略守门员。

    【执行评估流水线 (Admission Pipeline)】:
    1. 强制通道: 若 `ctx.force=True`,一律直接开辟绿灯特批放行;
    2. 避让清醒用户: 检查会话是否忙碌、是否有用户输入排队、是否有高优激活事件,任一为真立即拒签;
    3. 避免作用域并发: 若本作用域当前已有正在运行的任务,立即拒签;
    4. 冷却防抖拦截: 检查距离上次成功完成的时间差,不足冷却时间阈值立即拒签;
    5. 全部通过: 颁发放行批文 `allowed=True`。
    """

    def admit(
        self,
        candidate: DreamCandidate,
        ctx: DreamAdmissionContext,
    ) -> DreamAdmissionDecision:
        # 1. 强制模式特批
        if ctx.force:
            return DreamAdmissionDecision.allow(candidate, reason="forced")

        # 2. 会话忙碌保护
        if ctx.session_busy:
            return DreamAdmissionDecision.deny(candidate, reason="session_busy")

        # 3. 优先响应前台用户消息
        if ctx.user_ingress_pending:
            return DreamAdmissionDecision.deny(candidate, reason="user_ingress_pending")

        # 4. 高优系统任务让道
        if ctx.higher_priority_activation_pending:
            return DreamAdmissionDecision.deny(
                candidate, reason="higher_priority_activation_pending"
            )

        # 5. 作用域互斥并发防踩踏
        if candidate.scope_key in ctx.running_scope_keys:
            return DreamAdmissionDecision.deny(
                candidate, reason="scope_already_running"
            )

        # 6. 冷却时间(Cooldown)防抖过滤
        if ctx.last_succeeded_at_ms is not None and ctx.min_interval_ms > 0:
            elapsed = max(0, ctx.now_ms - int(ctx.last_succeeded_at_ms))
            if elapsed < ctx.min_interval_ms:
                return DreamAdmissionDecision.deny(
                    candidate,
                    reason="cooldown",
                    notes=[
                        f"elapsed_ms={elapsed}",
                        f"min_interval_ms={ctx.min_interval_ms}",
                    ],
                )

        # 7. 全票通过,准予做梦
        return DreamAdmissionDecision.allow(candidate)
