"""
【Dream 梦境运行时协议与核心实体 (Dream Runtime Protocol)】

================================================================================
【设计职责与实体关系】
本模块定义了梦境离线治理子系统中的全部核心数据结构与契约:
1. 触发源 (DreamTrigger):
   定义了何时启动梦境的 7 大契机(会话闲置、记忆滑窗阈值、长任务完成、定时调度等)。
2. 候选人 (DreamCandidate):
   信号到达后的第一站实体,等待准入策略(`DreamAdmissionPolicy`)裁决。
3. 正式任务 (DreamJob):
   准入通过后升华生成的正式工单,包含完整的追踪 ID(`trace_id`)与任务生命周期时间戳,
   可与分布式后台信封(`TaskEnvelope`)进行双向无缝转换。
4. 认知成果物 (DreamArtifact):
   做梦过程提炼出的长效知识资产(记忆总结、偏好画像、踩坑经验、技能候选)。
5. 结果容器 (DreamResult):
   承载梦境任务终态与成果物列表。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from simpleclaw.runtime.task_protocol import BACKGROUND_STREAM, TaskEnvelope, TaskStream

if TYPE_CHECKING:
    from simpleclaw.dream.signal import DreamSignal


# 梦境启动触发源枚举 (DreamTrigger):
# - "idle_session": 会话超时闲置(如用户 30 分钟未发言)。
# - "memory_threshold": 记忆滑窗积压超阈值,需要触发深度归纳。
# - "runtime_task_completed": 某个耗时长任务(如深度测肤报告)刚执行完毕。
# - "subagent_completed": 某个专项子智能体汇报完成。
# - "cron": 夜间定时调度(如凌晨 3 点例行维护)。
# - "manual": 运营人员或用户显式手动触发。
# - "system_monitor": 系统巡检监控器发现异常数据。
DreamTrigger = Literal[
    "idle_session",
    "memory_threshold",
    "runtime_task_completed",
    "subagent_completed",
    "cron",
    "manual",
    "system_monitor",
]

# 梦境任务全生命周期状态枚举 (DreamStatus):
# - "candidate": 候选阶段,等待准入海关评估。
# - "admitted": 准入通过,已获准建单。
# - "queued": 已进入分布式后台队列排队。
# - "running": Worker 正在执行做梦计算中。
# - "succeeded": 梦境反思成功完结,产物已暂存。
# - "failed": 执行异常失败。
# - "skipped": 策略评估或执行中发现无需做梦,安全跳过。
# - "cancelled": 被前台紧急用户消息打断取消。
# - "superseded": 候选人已被正式 Job 取代而废弃。
DreamStatus = Literal[
    "candidate",
    "admitted",
    "queued",
    "running",
    "succeeded",
    "failed",
    "skipped",
    "cancelled",
    "superseded",
]

# 梦境产出物类型枚举 (DreamArtifactType):
# - "memory_summary": 全局长期记忆综合摘要。
# - "preference_profile": 提炼的用户长期偏好画像(如品牌喜好、成分禁忌)。
# - "task_lesson": 复杂任务规划执行经验教训。
# - "tool_usage_lesson": 针对特定工具调用失败的反思与正确用法修正。
# - "failure_lesson": 严重故障复盘教训。
# - "skill_candidate": 发现的高频对话套路,提炼为新技能草稿(Self-Evolving Skills)。
# - "context_cleanup": 上下文冗余垃圾信息清理指令。
DreamArtifactType = Literal[
    "memory_summary",
    "preference_profile",
    "task_lesson",
    "tool_usage_lesson",
    "failure_lesson",
    "skill_candidate",
    "context_cleanup",
]

# 产物审批生效状态枚举 (DreamArtifactStatus):
# - "draft": 初始草稿(刚梦出来的原始文本)。
# - "validated": 经过 Guardrail 护栏检测或次级模型交叉验证通过。
# - "applied": 已正式合并写入生产环境(例如写入了生产持久化记忆表或生效了新技能)。
# - "rejected": 存在事实幻觉或逻辑矛盾,被风控驳回。
# - "expired": 过期失效。
DreamArtifactStatus = Literal["draft", "validated", "applied", "rejected", "expired"]


def now_ms() -> int:
    """获取当前 UNIX 毫秒时间戳。"""
    return int(time.time() * 1000)


def make_dream_id(prefix: str) -> str:
    """生成带有业务语义前缀的梦境实体唯一 ID。"""
    return f"{prefix}_{uuid.uuid4().hex}"


def dream_scope_key(*, tenant_key: str, session_key: str | None = None, namespace: str = "default") -> str:
    """生成跨组件统一的梦境作用域键 (Scope Key)。

    【格式规范】:
        `dream:{tenant_key}:{session_key}:{namespace}`
    【示例】:
        `"dream:tenant_a:session_123:default"`
        `"dream:tenant_a:__global__:default"`

    【设计意义】:
        在分布式环境下,作为分布式锁、冷却时间计算、并发去重的唯一命名空间隔离基石。
    """
    tenant = str(tenant_key or "").strip() or "__default__"
    session = str(session_key or "").strip() or "__global__"
    ns = str(namespace or "default").strip() or "default"
    return f"dream:{tenant}:{session}:{ns}"


@dataclass(slots=True)
class DreamCandidate:
    """等待准入海关评估的梦境候选人记录 (Dream Candidate)。

    【属性详解】:
        tenant_key (str): 租户隔离标识。
        trigger (DreamTrigger): 触发动力源。
        reason (str): 触发原因人读文本。
        session_key (str | None): 会话隔离标识。
        namespace (str): 命名空间。
        source_id (str | None): 溯源 ID(如信号 ID 或原始账本 ID)。
        input_cursor (str | None): 数据输入游标。
        payload (dict[str, Any]): 附加上下文。
        status (DreamStatus): 候选人当前状态(默认为 "candidate")。
        candidate_id (str): 候选人唯一 ID,带 `dreamcand_` 前缀。
        created_at_ms (int): 创建时间。
        updated_at_ms (int): 更新时间。
    """

    tenant_key: str
    trigger: DreamTrigger
    reason: str
    session_key: str | None = None
    namespace: str = "default"
    source_id: str | None = None
    input_cursor: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    status: DreamStatus = "candidate"
    candidate_id: str = field(default_factory=lambda: make_dream_id("dreamcand"))
    created_at_ms: int = field(default_factory=now_ms)
    updated_at_ms: int = field(default_factory=now_ms)

    @classmethod
    def from_signal(
        cls,
        signal: DreamSignal,
        *,
        trigger: DreamTrigger = "system_monitor",
    ) -> "DreamCandidate":
        """工厂方法: 从 DreamSignal 信号转换为候选人。"""
        return signal.to_candidate(trigger=trigger)

    @property
    def scope_key(self) -> str:
        """获取所属作用域隔离键。"""
        return dream_scope_key(
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            namespace=self.namespace,
        )

    @property
    def dedupe_key(self) -> str:
        """生成精确去重键。"""
        source = self.input_cursor or self.source_id or self.reason
        return f"{self.scope_key}:{self.trigger}:{source}"

    def to_dict(self) -> dict[str, Any]:
        """序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class DreamJob:
    """已获准入、可由后台 Worker 执行的正式梦境任务实体 (Dream Job)。

    【属性详解】:
        tenant_key (str): 租户标识。
        trigger (DreamTrigger): 触发类型。
        reason (str): 任务执行原因。
        candidate_id (str): 衍生出本任务的候选人 ID。
        session_key (str | None): 会话标识。
        namespace (str): 命名空间。
        source_id (str | None): 溯源标识。
        input_cursor (str | None): 输入数据游标。
        payload (dict[str, Any]): 载荷数据。
        status (DreamStatus): 任务流转状态(默认为 "admitted")。
        job_id (str): 任务唯一 ID,带 `dreamjob_` 前缀。
        trace_id (str): 全链路追踪 Trace ID。
        admitted_at_ms (int): 准入放行时间戳。
        queued_at_ms (int | None): 投递入队时间戳。
        started_at_ms (int | None): 正式开始执行时间戳。
        completed_at_ms (int | None): 执行完毕终态时间戳。
        last_error (str | None): 错误异常信息。
    """

    tenant_key: str
    trigger: DreamTrigger
    reason: str
    candidate_id: str
    session_key: str | None = None
    namespace: str = "default"
    source_id: str | None = None
    input_cursor: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    status: DreamStatus = "admitted"
    job_id: str = field(default_factory=lambda: make_dream_id("dreamjob"))
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    admitted_at_ms: int = field(default_factory=now_ms)
    queued_at_ms: int | None = None
    started_at_ms: int | None = None
    completed_at_ms: int | None = None
    last_error: str | None = None

    @classmethod
    def from_candidate(cls, candidate: DreamCandidate) -> "DreamJob":
        """工厂方法: 从准入放行的候选人直接实例化正式任务。"""
        return cls(
            tenant_key=candidate.tenant_key,
            session_key=candidate.session_key,
            namespace=candidate.namespace,
            trigger=candidate.trigger,
            reason=candidate.reason,
            candidate_id=candidate.candidate_id,
            source_id=candidate.source_id,
            input_cursor=candidate.input_cursor,
            payload=dict(candidate.payload or {}),
        )

    @property
    def scope_key(self) -> str:
        """获取所属作用域隔离键。"""
        return dream_scope_key(
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            namespace=self.namespace,
        )

    def to_task_envelope(
        self,
        *,
        stream: TaskStream = BACKGROUND_STREAM,
        task_type: str = "dream",
        service_role: str = "simpleclaw:dream",
    ) -> TaskEnvelope:
        """将 DreamJob 封包为 SimpleClaw 通用底层任务信封 (TaskEnvelope)。

        【分布式微服务价值】:
        使得梦境任务可以无差别地通过 Redis Stream / RabbitMQ / Kafka 投递给远程 Worker。
        """
        payload = dict(self.payload or {})
        payload.update({
            "dream_job": self.to_dict(),
            "trigger": self.trigger,
            "reason": self.reason,
            "namespace": self.namespace,
            "source_id": self.source_id,
            "input_cursor": self.input_cursor,
        })
        return TaskEnvelope(
            task_type=task_type,
            payload=payload,
            stream=stream,
            tenant_key=self.tenant_key,
            session_key=self.session_key,
            scope_key=self.scope_key,
            trace_id=self.trace_id,
            task_id=self.job_id,
            service_role=service_role,
        )

    @classmethod
    def from_task_envelope(cls, task: TaskEnvelope) -> "DreamJob":
        """工厂方法: 从通用的 TaskEnvelope 信封中解包还原 DreamJob 实体。"""
        raw = dict(task.payload.get("dream_job") or {})
        if not raw:
            raw = {
                "tenant_key": task.tenant_key or task.payload.get("tenant_key") or "",
                "session_key": task.session_key or task.payload.get("session_key"),
                "namespace": task.payload.get("namespace") or "default",
                "trigger": task.payload.get("trigger") or "manual",
                "reason": task.payload.get("reason") or "dream task",
                "candidate_id": task.payload.get("candidate_id") or task.task_id,
                "source_id": task.payload.get("source_id"),
                "input_cursor": task.payload.get("input_cursor"),
                "payload": dict(task.payload or {}),
                "job_id": task.task_id,
                "trace_id": task.trace_id,
            }
        raw["payload"] = dict(raw.get("payload") or {})
        return cls(**raw)

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典。"""
        return asdict(self)


@dataclass(slots=True)
class DreamArtifact:
    """梦境执行后产出的持久化认知成果物 (Dream Artifact)。

    【属性详解】:
        job_id (str): 产出该资产的 DreamJob ID。
        artifact_type (DreamArtifactType): 资产类型("preference_profile", "failure_lesson" 等)。
        content (str): 资产正文(如 Markdown 报告、结构化偏好 JSON 字符串、技能代码等)。
        key (str | None): 资产业务键(如更新记忆时的 `topic` 或画像键)。
        metadata (dict[str, Any]): 扩展元数据。
        status (DreamArtifactStatus): 审批生效状态(默认为 "draft")。
        artifact_id (str): 资产唯一 ID,带 `dreamart_` 前缀。
        created_at_ms (int): 创建时间。
        updated_at_ms (int): 更新时间。
    """

    job_id: str
    artifact_type: DreamArtifactType
    content: str
    key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    status: DreamArtifactStatus = "draft"
    artifact_id: str = field(default_factory=lambda: make_dream_id("dreamart"))
    created_at_ms: int = field(default_factory=now_ms)
    updated_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典。"""
        return asdict(self)


@dataclass(slots=True)
class DreamResult:
    """梦境任务执行结束后的结果汇总容器 (Dream Execution Result)。

    【属性详解】:
        job_id (str): 关联的任务 ID。
        status (DreamStatus): 最终执行状态("succeeded", "failed", "skipped")。
        summary (str): 结果一句话总结陈述。
        artifacts (list[DreamArtifact]): 产出的全部成果物列表。
        last_error (str | None): 错误堆栈信息。
        metadata (dict[str, Any]): 扩展元数据。
        completed_at_ms (int): 完成时间戳。
    """

    job_id: str
    status: DreamStatus
    summary: str = ""
    artifacts: list[DreamArtifact] = field(default_factory=list)
    last_error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    completed_at_ms: int = field(default_factory=now_ms)

    @classmethod
    def succeeded(
        cls,
        job_id: str,
        *,
        summary: str = "",
        artifacts: list[DreamArtifact] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "DreamResult":
        """快捷工厂方法: 构造成功结果容器。"""
        return cls(
            job_id=job_id,
            status="succeeded",
            summary=summary,
            artifacts=list(artifacts or []),
            metadata=dict(metadata or {}),
        )

    @classmethod
    def skipped(cls, job_id: str, *, summary: str = "") -> "DreamResult":
        """快捷工厂方法: 构造跳过结果容器。"""
        return cls(job_id=job_id, status="skipped", summary=summary)

    @classmethod
    def failed(cls, job_id: str, error: str, *, summary: str = "") -> "DreamResult":
        """快捷工厂方法: 构造失败结果容器。"""
        return cls(
            job_id=job_id,
            status="failed",
            summary=summary or error,
            last_error=error,
        )

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典。"""
        return asdict(self)
