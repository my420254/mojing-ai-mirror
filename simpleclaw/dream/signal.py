"""
【DreamSignal 梦境触发信号协议 (Dream Signal Protocol)】

================================================================================
【设计思想: 观察者溯源与执行解耦 (Provenance vs Execution)】
在企业级异步事件驱动架构中,很多系统容易犯一个错误:
一检测到某个事件(比如用户 30 分钟没说话),就立刻无脑起一个后台耗电耗 Token 的大任务。
这会导致频繁引发雪崩、并发风暴与云厂商账单爆炸。

`DreamSignal` 的设计精髓在于:
1. 「它只记录事实与溯源,不直接触发执行 (Provenance, not execution)」:
   当系统监控到业务状态变更时(如面部测肤完成、记忆被压缩了一批、会话进入空闲),
   它只负责优雅地发射一个轻量的 `DreamSignal`。
2. 「精准去重与合并 (Deduplication & Merge Keys)」:
   通过 `dedupe_key` 与 `merge_key`,将短时间内同一用户、同一主题的多个密集信号进行去重和折叠,
   避免为一个用户连发 5 次梦境分析。
3. 「沙箱与资产权限界定 (Asset Governance)」:
   信号中明确声明了本次分析允许读取的资产(`read_assets`)、允许覆写的资产(`write_assets`)
   以及严禁触碰的资产(`forbidden_assets`),从源头保障安全性。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, TYPE_CHECKING

from simpleclaw.dream.protocol import DreamTrigger, dream_scope_key, make_dream_id, now_ms

if TYPE_CHECKING:
    from simpleclaw.dream.protocol import DreamCandidate


# 信号优先级 (DreamSignalPriority):
# - "low": 低优先级(如常规例行闲时巡检)。
# - "normal": 普通优先级(如正常完成一轮复杂诊断后的沉淀)。
# - "high": 高优先级(如突发严重报错后的故障复盘,需优先做梦吸取教训)。
DreamSignalPriority = Literal["low", "normal", "high"]


@dataclass(slots=True)
class DreamSignal:
    """业务或运行时状态变更的梦境潜质信号 (Dream Signal)。

    【属性详解】:
        tenant_key (str):
            【作用】多租户隔离标识。
        signal_type (str):
            【作用】信号类型(例如 `"memory_ledger_pending"` 记忆账本待提炼、
            `"session_idle"` 会话空闲、`"user_skin_updated"` 肤质数据更新)。
        reason (str):
            【作用】人类可读的触发原因陈述(如"用户会话已闲置超30分钟,且产生了2条未归纳记忆")。
        session_key (str | None):
            【作用】所关联的会话隔离键。若为 None 表示租户全局级别。
        namespace (str):
            【作用】业务命名空间,默认为 "default",便于在大型系统内多业务线共用同一套底层。
        subject_type (str | None):
            【作用】信号涉及的核心主体类型(如 "memory_ledger", "order", "skin_profile")。
        subject_id (str | None):
            【作用】核心主体的主键 ID。
        source_type (str | None):
            【作用】发射该信号的源头组件类型(如 "background_hook", "system_monitor")。
        source_id (str | None):
            【作用】发射源头实例 ID。
        input_cursor (str | None):
            【作用】输入数据的游标范围(如账本的消息序号区间 `"10:25"`)。
        payload (dict[str, Any]):
            【作用】附带的结构化事实上下文。
        read_assets (list[str]):
            【作用】本次梦境允许读取的数据资产路径/标识列表。
        write_assets (list[str]):
            【作用】本次梦境允许更新的数据资产路径/标识列表。
        forbidden_assets (list[str]):
            【作用】严防越权的黑名单资产(例如涉密支付密钥、其他租户的隐私数据)。
        priority (DreamSignalPriority):
            【作用】优先级("low" | "normal" | "high")。
        signal_id (str):
            【作用】信号唯一 ID,自动生成,带 `dreamsig_` 前缀。
        created_at_ms (int):
            【作用】信号发射时间戳(毫秒)。
    """

    tenant_key: str
    signal_type: str
    reason: str
    session_key: str | None = None
    namespace: str = "default"
    subject_type: str | None = None
    subject_id: str | None = None
    source_type: str | None = None
    source_id: str | None = None
    input_cursor: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    read_assets: list[str] = field(default_factory=list)
    write_assets: list[str] = field(default_factory=list)
    forbidden_assets: list[str] = field(default_factory=list)
    priority: DreamSignalPriority = "low"
    signal_id: str = field(default_factory=lambda: make_dream_id("dreamsig"))
    created_at_ms: int = field(default_factory=now_ms)

    @property
    def scope_key(self) -> str:
        """生成梦境作用域键 (Scope Key),格式: `dream:{tenant}:{session}:{namespace}`。"""
        return dream_scope_key(
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            namespace=self.namespace,
        )

    @property
    def dedupe_key(self) -> str:
        """精确去重键 (Exact Deduplication Key)。

        用于防止同一作用域下针对同一具体对象(如同一个账本 ID 或同一个游标)重复发出信号。
        """
        subject = self.subject_id or self.source_id or self.input_cursor or self.reason
        return f"{self.scope_key}:{self.signal_type}:{subject}"

    @property
    def merge_key(self) -> str:
        """归并折叠键 (Aggregation Merge Key)。

        用于将同一作用域、同一主体大类的多个离散信号合并为批处理任务。
        """
        subject = self.subject_type or self.signal_type
        return f"{self.scope_key}:{subject}"

    def to_candidate(self, *, trigger: DreamTrigger = "system_monitor") -> "DreamCandidate":
        """将信号升级物化为一个准入候选人 (DreamCandidate)。

        【执行动作】:
        将信号内的资产权限清单(读、写、禁)以及源头信息完好打包进 candidate 的 payload,
        递交给后续的准入策略引擎进行放行评估。
        """
        from simpleclaw.dream.protocol import DreamCandidate

        payload = dict(self.payload or {})
        payload.setdefault("signal", self.to_dict())
        payload.setdefault("read_assets", list(self.read_assets))
        payload.setdefault("write_assets", list(self.write_assets))
        payload.setdefault("forbidden_assets", list(self.forbidden_assets))
        return DreamCandidate(
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            namespace=self.namespace,
            trigger=trigger,
            reason=self.reason,
            source_id=self.source_id or self.subject_id or self.signal_id,
            input_cursor=self.input_cursor,
            payload=payload,
            created_at_ms=self.created_at_ms,
            updated_at_ms=self.created_at_ms,
        )

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为字典结构。"""
        return asdict(self)
