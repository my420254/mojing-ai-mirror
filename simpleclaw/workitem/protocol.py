"""
【WorkItem 任务治理协议对象 (Protocol & Data Transfer Objects)】

================================================================================
【设计哲学与核心理念】
本模块定义的全部是「纯数据对象」(Dataclasses),充当框架内部的「事实数据载体」:
1. 「只描述事实,不越俎代庖做业务决策」:
   这些协议对象不是状态机节点(Workflow Graph Nodes),它们不会强制规定模型下一步必须先调 A 工具
   还是先调 B 工具。它们只记录客观发生的任务事实(目标是什么、当前步骤是什么、谁提供了什么证据)。
2. 「不可变性与线程安全」:
   数据流转清晰明确,每个对象均提供全局唯一的实体 ID(带业务前缀,如 `wi_`, `check_`, `evidence_`),
   配合毫秒级时间戳,便于分布式排障、审计追踪与落盘恢复。
3. 「大厂标准化与防劣化设计」:
   - 全面启用 Python 3.10+ 的 `@dataclass(slots=True)`,杜绝动态属性滥用,压榨极致内存利用率。
   - 所有的状态与风险等级均采用 `typing.Literal` 严格静态类型枚举约束,IDE 与 mypy 编译期拦截拼写错误。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

# ------------------------------------------------------------------------------
# 状态与风险枚举类型定义 (Literal Type Aliases)
# ------------------------------------------------------------------------------

# 任务主状态 (WorkItemStatus):
# - "open": 任务已立项创建,尚未正式动工。
# - "in_progress": 正在推进执行中,已有步骤在处理。
# - "blocked": 遇到阻塞障碍(如缺少用户前置输入、第三方外部接口报错、依赖资源未就绪)。
# - "completed": 验收标准已全部达成,且客观证据已挂载,正式履约完成。
# - "failed": 任务执行不可逆失败(如用户撤单、重试次数耗尽、严重逻辑矛盾)。
# - "cancelled": 用户主动取消或会话提前终止。
WorkItemStatus = Literal[
    "open",
    "in_progress",
    "blocked",
    "completed",
    "failed",
    "cancelled",
]

# 清单子项状态 (ChecklistItemStatus):
# - "pending": 待办待执行。
# - "in_progress": 正在执行该细分步骤。
# - "done": 该细分步骤已完成。
# - "skipped": 因业务分支变化或用户要求,安全跳过本步骤。
# - "blocked": 本步骤遇到阻塞,暂时无法推进。
ChecklistItemStatus = Literal[
    "pending",
    "in_progress",
    "done",
    "skipped",
    "blocked",
]

# 任务风险级别 (WorkItemRiskLevel):
# 辅助大模型与风控系统识别任务的破坏性或重要性。
# - "low": 低风险(只读查询、普通生成)。
# - "medium": 中风险(创建本地草稿、轻量配置修改)。
# - "high": 高风险(涉及外部资金扣减、硬件指令控制、批量删除资产等具有不可逆副作用的操作)。
WorkItemRiskLevel = Literal["low", "medium", "high"]


def make_id(prefix: str) -> str:
    """生成带有业务语义前缀的全局唯一实体 ID。

    【参数】:
        prefix (str): 业务前缀,例如 "wi"(任务)、"check"(清单项)、"evidence"(证据)等。

    【生成结果示例】:
        `"wi_9b1deb4d3b7d4bad9bdd6eb89578326a"`
        `"evidence_8f14e45fceea4b0a88ffb3401fa91702"`

    【设计意义】:
        纯 UUID 无法在日志和数据库排障中一眼看出是任务 ID 还是证据 ID;
        带前缀的 ID(Stripe、GitHub、OpenAI 大厂规范)极大降低了排错与关联调试成本。
    """
    return f"{prefix}_{uuid.uuid4().hex}"


def now_ms() -> int:
    """获取当前 UNIX 时间戳的毫秒数(整数)。

    【设计意义】:
        相比秒级时间戳,毫秒级时间戳能完美支撑高并发高频调用下的精确时序排序,
        避免并发生成的审计流水出现时间戳相同而乱序的问题。
    """
    return int(time.time() * 1000)


@dataclass(slots=True)
class UserIntentRecord:
    """用户意图记录 (User Intent Record)。

    【业务定位】:
    将用户自然语言表达的诉求,结构化提取并固化为权威事实。
    例如用户说:"帮我分析这张自拍皮肤情况,并给出一周护肤计划,我皮肤容易泛红,不要推荐含酒精的产品"。
    对应的 UserIntentRecord 将精准记录其核心目标、隐式约束条件与交付期望。

    【属性详解】:
        goal (str):
            【作用】用户本次对话的核心业务目标(如"生成7天温和抗敏修护方案")。
        tenant_key (str | None):
            【作用】多租户场景下的租户隔离键(如机构 ID / 品牌 ID)。
        session_key (str | None):
            【作用】会话隔离键,防止跨会话串门。
        source_message_id (str | None):
            【作用】引发出该意图的原始用户消息 ID,便于上下文溯源与审计回溯。
        constraints (list[str]):
            【作用】用户明示或暗示的硬性约束条件列表。
            【示例】`["皮肤易泛红", "严禁推荐含酒精成分的产品", "预算控制在500元以内"]`。
        expected_output (str | None):
            【作用】预期的最终交付物形态(如"包含日夜流程的 Markdown 表格")。
        risk_notes (str | None):
            【作用】意图识别时评估出的潜在风险提示(如"用户可能正处于严重过敏期,需提示就医")。
        intent_id (str):
            【作用】本意图记录全局唯一 ID,自动生成,前缀为 "intent_"。
        created_at_ms (int):
            【作用】意图创建时间(毫秒)。
    """

    goal: str
    tenant_key: str | None = None
    session_key: str | None = None
    source_message_id: str | None = None
    constraints: list[str] = field(default_factory=list)
    expected_output: str | None = None
    risk_notes: str | None = None
    intent_id: str = field(default_factory=lambda: make_id("intent"))
    created_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典,便于 JSON 序列化与跨进程传输。"""
        return asdict(self)


@dataclass(slots=True)
class ChecklistItem:
    """任务细分清单项 (Checklist Item)。

    【业务定位】:
    长任务拆解出来的单一具体动作单元。每一个清单项都应该清晰具体、颗粒度适中。

    【属性详解】:
        text (str):
            【作用】该步骤的具体执行内容说明(如"调用 analyze_image 提取皮肤多维度指标")。
        status (ChecklistItemStatus):
            【作用】当前子项的状态("pending" | "in_progress" | "done" | "skipped" | "blocked")。
        note (str | None):
            【作用】补充说明或进度备注(如"用户图片偏暗,降级使用基础轮廓检测模型")。
        item_id (str):
            【作用】清单项唯一标识,自动生成,前缀为 "check_"。
        updated_at_ms (int):
            【作用】本子项最后更新时间戳(毫秒)。
    """

    text: str
    status: ChecklistItemStatus = "pending"
    note: str | None = None
    item_id: str = field(default_factory=lambda: make_id("check"))
    updated_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class ChecklistRecord:
    """任务局部步骤清单容器 (Checklist Record)。

    【业务定位】:
    将属于同一个 WorkItem 的所有清单项聚合在一起。
    大模型在执行过程中可以随时覆写更新这份清单(增减步骤、勾选完成、修改备注)。

    【属性详解】:
        work_item_id (str):
            【作用】所归属的主任务 ID。
        items (list[ChecklistItem]):
            【作用】有序的步骤项列表。
        checklist_id (str):
            【作用】清单容器唯一标识,自动生成,前缀为 "checklist_"。
        updated_at_ms (int):
            【作用】清单容器最后更新时间(毫秒)。
    """

    work_item_id: str
    items: list[ChecklistItem] = field(default_factory=list)
    checklist_id: str = field(default_factory=lambda: make_id("checklist"))
    updated_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class WorkItemRecord:
    """用户可见的任务主记录 (WorkItem Record)。

    【业务定位】:
    Agent 运行时的「任务单元」核心主干实体。它是系统内追踪任务承诺、
    执行生命周期、跨轮恢复与最终交付的最核心实体。

    【属性详解】:
        title (str):
            【作用】任务标题,精炼醒目(如"全流程面部测肤与护肤配方定制")。
        goal (str):
            【作用】任务履约目标(如"生成包含图片检测数据+医生复核级别的专业护肤报告")。
        tenant_key (str | None):
            【作用】租户隔离键。
        session_key (str | None):
            【作用】会话隔离键。
        intent_id (str | None):
            【作用】关联的 UserIntentRecord ID,将高层诉求与本任务绑定。
        status (WorkItemStatus):
            【作用】任务生命周期状态("open", "in_progress", "blocked", "completed", "failed", "cancelled")。
        priority (int):
            【作用】任务优先级,数值越小优先级越高(默认 100)。在并发或列表过滤时控制呈现次序。
        acceptance_criteria (list[str]):
            【作用】验收准则列表。大模型在将任务标为 completed 前,必须逐条自检是否满足。
            【示例】`["必须包含T区油份指数", "必须匹配用户既往过敏史", "推荐产品不少于3款"]`。
        current_summary (str | None):
            【作用】当前进展最新一句话总结,用于在 Attention 通知中一目了然提示模型或前端。
        risk_level (WorkItemRiskLevel):
            【作用】风险评级("low" | "medium" | "high")。
        work_item_id (str):
            【作用】主任务全局唯一 ID,自动生成,前缀为 "wi_"。
        created_at_ms (int):
            【作用】立项创建时间(毫秒)。
        updated_at_ms (int):
            【作用】最后状态更新时间(毫秒)。
        completed_at_ms (int | None):
            【作用】履约完成(或终态)时间戳。未完结前保持为 None。
    """

    title: str
    goal: str
    tenant_key: str | None = None
    session_key: str | None = None
    intent_id: str | None = None
    status: WorkItemStatus = "open"
    priority: int = 100
    acceptance_criteria: list[str] = field(default_factory=list)
    current_summary: str | None = None
    risk_level: WorkItemRiskLevel = "low"
    work_item_id: str = field(default_factory=lambda: make_id("wi"))
    created_at_ms: int = field(default_factory=now_ms)
    updated_at_ms: int = field(default_factory=now_ms)
    completed_at_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class ActionEventRecord:
    """任务执行过程中的动作审计流水事件 (Action Event Record)。

    【业务定位】:
    记录 Agent 在推进该任务时发生的关键事件(例如:模型调用了工具、触发了风控、更新了状态)。
    用于后期对 Agent 行为进行全链路追溯与 Replay(回放)。

    【属性详解】:
        work_item_id (str):
            【作用】所挂载归属的主任务 ID。
        event_type (str):
            【作用】事件类型枚举/字符串(如 "tool_invoked", "status_changed", "checkpoint")。
        summary (str):
            【作用】人类可读的事件摘要说明。
        source (str):
            【作用】事件触发来源(默认 "runtime",亦可是 "human_intervention" 人工干预)。
        tool_name (str | None):
            【作用】若本事件由工具调用产生,记录工具名称。
        runtime_task_id (str | None):
            【作用】若触发了后台异步 Durable 任务,关联其 Task ID。
        payload (dict[str, Any] | None):
            【作用】附加的详细结构化数据载荷(如工具入参或返回值局部片段)。
        event_id (str):
            【作用】事件唯一 ID,自动生成,前缀为 "event_"。
        created_at_ms (int):
            【作用】事件发生时间(毫秒)。
    """

    work_item_id: str
    event_type: str
    summary: str
    source: str = "runtime"
    tool_name: str | None = None
    runtime_task_id: str | None = None
    payload: dict[str, Any] | None = None
    event_id: str = field(default_factory=lambda: make_id("event"))
    created_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class WorkEvidenceRecord:
    """任务进展或履约完成的客观证据记录 (Work Evidence Record)。

    【核心架构意义——防模型假完成的关键卡点】:
    传统 Agent 经常出现"欺骗完成"现象(模型自己在文本里输出"任务完成",但实际业务数据库根本没落盘)。
    通过 WorkEvidenceRecord,我们要求:
    - 任何被标记为 `completed` 的任务,都必须在 Store 中关联具体的证据记录!
    - 证据记录包含业务系统的真实主键(如 `skin_report_id="rep_98765"`)或异步任务流水号。
    - 只有铁证如山,任务履约才被业务系统所认可。

    【属性详解】:
        work_item_id (str):
            【作用】所挂载归属的主任务 ID。
        evidence_type (str):
            【作用】证据类型(如 "database_record" 数据库落盘记录、"file_asset" 生成的文件资产、
            "api_receipt" 外部微服务调用凭证)。
        summary (str):
            【作用】证据描述摘要(如"面部测肤报告已成功生成并存库")。
        business_ref_type (str | None):
            【作用】外部业务资产类型(如 "skin_report", "order_id", "recipe_doc")。
        business_ref_id (str | None):
            【作用】外部业务资产主键 ID(如具体的报表 ID、订单号)。
        runtime_task_id (str | None):
            【作用】产生该证据的后台 Durable 任务 ID。
        payload (dict[str, Any] | None):
            【作用】证据的结构化附加证明信息(如哈希签名、URL、文件大小等)。
        evidence_id (str):
            【作用】证据记录唯一 ID,自动生成,前缀为 "evidence_"。
        created_at_ms (int):
            【作用】证据生成时间戳(毫秒)。
    """

    work_item_id: str
    evidence_type: str
    summary: str
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    runtime_task_id: str | None = None
    payload: dict[str, Any] | None = None
    evidence_id: str = field(default_factory=lambda: make_id("evidence"))
    created_at_ms: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)
