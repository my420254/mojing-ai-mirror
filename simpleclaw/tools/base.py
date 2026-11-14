"""
【SimpleClaw 工具核心协议模块】

定义了智能体(Agent)所能调用的所有工具抽象基类(Tool)与执行结果容器(ToolResult)。
在 SimpleClaw 体系中,任何想要让大模型调用的工具(如查证据、发通知、调微服务、生成报告),
都必须继承本模块的 Tool 抽象基类。

================================================================================
核心设计精髓:两个正交调度维度(Execution Mode x Needs Followup)
================================================================================

维度一:执行模式(execution_mode —— 任务在哪里跑、跑多久？)
--------------------------------------------------------------------------------
1. inline(默认,进程内同步执行):
   - 行为:直接在当前 Agent 进程中调用 tool.execute()。
   - 耗时:通常极快(几毫秒到几百毫秒)。
   - 适用场景:本地轻量查询、计算器、读本地文件、查向量数据库。

2. durable(持久化后台任务):
   - 行为:不直接在主流程中傻等!调用 tool.prepare_task() 生成任务信封(TaskEnvelope),
     交由 ToolExecutionRuntime 写入数据库任务队列表(如 PostgreSQL/Redis),
     立即给主流程返回一个轻量级“已提交”流水回执(ACK)。真实耗时工作由独立 Worker 慢慢算。
   - 耗时:整个任务可能耗时 30 秒至数分钟,但主流程入队只需 5 毫秒。
   - 适用场景:长耗时深度计算、面部图片大模型分析、异步生成深度护肤报告。

--------------------------------------------------------------------------------
维度二:循环耦合标志(needs_followup —— 结果需不需要喂回给大模型？)
--------------------------------------------------------------------------------
1. needs_followup = True(默认,循环耦合):
   - 核心逻辑:大模型接下来写答案,必须依赖这个工具的产出!
   - 执行链路:LLM 调工具 -> 工具返回结果 -> 结果包装为 ToolResultMessage 塞入对话历史 ->
     再次发起一次网络请求唤醒 LLM 生成下一轮回答。
   - 典型代表:
     - 同步查资料(search、retrieve_evidence):模型必须看查出来的资料才能回答。
     - 异步任务提交(analyze_image、deep_report):模型拿到入队回执后,在下一轮
       向用户自然汇报:“任务已提交,出结果后同步您”。

2. needs_followup = False(循环解耦 / Fire-and-Forget 发射后不管):
   - 核心逻辑:纯副作用操作,大模型在第一轮就已经把想对用户说的话说完了,
     工具执行结果无需给大模型复命,也不需要大模型多嘴再说废话。
   - 执行链路:LLM 调工具并生成对用户说的话 -> 工具在后台执行 -> 主循环直接结束(yield DoneEvent)!
   - 收益:秒级响应,白白省下了一整轮大模型推理耗时与大几百 Token!
   - 典型代表:
     - unload_skill:卸载技能,纯内存清理,无需大模型二次确认。
     - log_audit_event:安全审计打点。
     - trigger_async_pipeline:离线数据归档。

--------------------------------------------------------------------------------
四象限全景对照矩阵:
--------------------------------------------------------------------------------
  inline  + needs_followup=True   → 【经典同步查询】(查知识库、查天气、计算器)
  inline  + needs_followup=False  → 【本地纯副作用】(如 unload_skill 卸载技能,清理完即走)
  durable + needs_followup=True   → 【异步任务派发+回执交代】(图片分析、深度报告,模型拿到回执向用户报备进度)
  durable + needs_followup=False  → 【纯后台派发】(离线数据归档,首轮已说完告别语,无需模型二次复命)
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ValidationError

from simpleclaw.core.messages import MediaRef

if TYPE_CHECKING:
    from simpleclaw.runtime.task_protocol import TaskEnvelope


def compute_tool_call_fingerprint(name: str, arguments: Any) -> str:
    """计算工具调用指纹 (tool_name + 规范化 JSON 参数的 SHA-256 哈希)。"""
    if isinstance(arguments, dict):
        canonical_args = json.dumps(
            arguments,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
    elif isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
            if isinstance(parsed, dict):
                canonical_args = json.dumps(
                    parsed,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str,
                )
            else:
                canonical_args = arguments.strip()
        except Exception:
            canonical_args = arguments.strip()
    else:
        canonical_args = str(arguments)
    payload = f"{name}:{canonical_args}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _schema_from_pydantic(model: type[BaseModel]) -> dict[str, Any]:
    """Generate clean OpenAI/Volcengine-compatible JSON Schema from a Pydantic model."""
    schema = model.model_json_schema()
    schema.pop("title", None)
    if "type" not in schema:
        schema["type"] = "object"
    schema.setdefault("properties", {})
    return schema


# 工具执行位置:inline(进程内同步) 或 durable(持久化后台任务队列)
ToolExecutionMode = Literal["inline", "durable"]

# 工具风险等级:用于权限管控与安全护栏(高危工具如涉及资金、删除数据需人工审批)
ToolRiskLevel = Literal["low", "medium", "high"]

# 工具暴露作用域:决定工具何时对大模型可见(如仅在某个租户、某个技能场景内暴露)
ToolExposureScope = Literal["global", "tenant", "session", "agent", "skill"]


@dataclass
class ToolResult:
    """
    【单次工具执行的结果载体】

    工具执行完毕后,所有产出均封装在此对象中。它同时承载着三条通道的职责:
    1. content: 向上汇报给大模型(作为下一轮 LLM 推理的参考依据)
    2. ok: 向旁路汇报给调度引擎(告知工具是否正常执行,还是内部报错崩溃)
    3. metadata / media: 向下透传给系统运维与前端界面(耗时监控、链路追踪、图片渲染)

    【关于 JSON 结果与状态归一化(Normalization)的特别说明】:
    当工具返回的 content 是一段结构化 JSON 时,底层运行时(ToolExecutionRuntime)会解析
    里面的 action / status 字段,将百花齐放的业务状态做统一归类:
    - 成功放行类:submitted(已提交)、queued(已排队)、wait_external(等待外部系统)、
      accepted(已接受)、deduped(已去重未重复执行)、blocked/deferred(被前置护栏优雅阻断)。
      这些状态说明业务逻辑完全受控,在系统眼里均视作“正常执行成功”。
    - 故障报错类:只有显式返回 ok=False 或 JSON 包含未捕获的 fatal error 时,
      才会被判定为“工具翻车”,便于触发警报或大模型自愈纠错。
    """

    # 1. 给大模型看的文本信息(核心数据):
    # 当 needs_followup=True 时,这串文本会原封不动装进 ToolResultMessage 塞入 Prompt 给模型看；
    # 如果是普通查询(如查天气),里面就是查询结果；如果是长任务,里面就是任务流水号回执(JSON 字符串)。
    content: str

    # 2. 工具状态红绿灯:
    # True = 工具成功跑通(绿灯)；
    # False = 工具抛出业务级或代码级错误(红灯)。
    # 【注意】:即使是 False,框架依然会把 content 里的报错文本注入给模型,
    # 这样模型能看到报错原因(例如缺少必填参数),从而在下一轮自动尝试自我纠错(Self-Correction)!
    ok: bool = True

    # 3. 记账开关(历史消息持久化标志):
    # True(默认)= 将本次工具调用和返回结果,永久保存进数据库的对话历史表中(跨轮次可查)；
    # False = 临时幽灵结果!仅供当轮推理使用,绝不存入历史记录库(如 unload_skill 卸载技能,
    # 纯属内部环境打扫,若存入历史库会严重污染后续上下文)。
    persist_to_history: bool = True

    # 4. 后台隐藏工牌(系统级元数据字典,大模型不可见):
    # 专门给运维监控、数据埋点、APM 链路追踪(Jaeger/Sentry)使用。
    # 常见存入内容:工具实际耗时 {"elapsed_ms": 15}、追踪号 {"trace_id": "req-102"}、任务ID {"task_id": "99"}。
    metadata: dict[str, Any] = field(default_factory=dict)

    # 5. 战利品附件(多媒体资源引用列表):
    # 如果工具生成或查到了非纯文本数据(如生成的肤况对比图、医学报告扫描件、拍照截图),
    # 把图片或文件路径以 MediaRef 对象存入本列表,前端客户端即可据此渲染出可视化富文本气泡。
    media: list[MediaRef] = field(default_factory=list)


class Tool(ABC):
    """
    【所有 Agent 工具的抽象基类】

    在 SimpleClaw 体系中,每一个工具(Python 类)都必须继承此类并实现相应方法。
    框架通过反射读取本类声明的属性,全自动搞定 JSON Schema 生成、权限校验、
    并发控制、异步解耦调度等全生命周期。
    """

    # ==========================================================================
    # 1. 基础标识信息(面向大模型,告诉大模型你是谁、怎么用)
    # ==========================================================================

    # 工具唯一英文名称(如 "retrieve_evidence"、"analyze_image"、"unload_skill")
    name: str

    # 工具用途描述(大模型依靠这段自然语言判断“什么时候该调你”)
    description: str

    # 工具入参的 JSON Schema 规约字典(声明工具需要接收哪些参数、什么类型、哪些必填)
    parameters: dict

    # 可选 Pydantic 参数模型：声明后自动派生 parameters JSON Schema，并自动承担类型转换与校验
    args_schema: type[BaseModel] | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        schema_cls = cls.__dict__.get("args_schema")
        if (
            schema_cls is not None
            and isinstance(schema_cls, type)
            and issubclass(schema_cls, BaseModel)
            and "parameters" not in cls.__dict__
        ):
            cls.parameters = _schema_from_pydantic(schema_cls)

    # ==========================================================================
    # 2. 调度与生命周期行为(面向框架引擎,控制执行行为与流转模式)
    # ==========================================================================

    # 循环耦合标志:
    # True(默认)= 必须把工具结果喂回给大模型,驱动模型在下一轮继续回答；
    # False = 纯副作用操作,执行完后直接结束当轮,不再唤醒大模型。
    needs_followup: bool = True

    # 执行模式:
    # "inline"(默认)= 进程内同步直接执行 execute()；
    # "durable" = 异步长耗时任务,调用 prepare_task() 入库排队。
    execution_mode: ToolExecutionMode = "inline"

    # durable 模式下的默认动作标签(如 "queued" 排队中、"submitted" 已提交)
    durable_action: str = "queued"

    # 工具分类标识,用于统计监控与打断策略判定:
    # "sync_read"(同步只读查询)、"sync_write"(同步写入修改)、"async_task"(异步长任务)
    # 【Fail-Closed 默认安全原则】:默认按 "sync_write" 对待,防止新工具漏标类别时被误放入只读缓存或自动超时重试!
    tool_category: str = "sync_write"

    # 绑定的业务实体类型(例如 "skincare_cabinet_product"、"image_analysis_job"、"evidence")
    # 【设计模式:多态关联 / 通用外键 (Polymorphic Association)】:
    # 智能体的底座通用表(如 agent_tool_invocations、agent_runtime_tasks)需要关联各种不同的业务表。
    # 严禁在通用表里写死 50 个空外键列(如 product_id, image_id, report_id, 这叫稀疏列反模式)。
    # 采用 (business_ref_type, business_ref_id) 复合通用外键,上层 Python 代码走单表主键索引精准点查,
    # 既实现微服务解耦,又保证跨 Session 资产查询(如查上周的护肤柜商品)与夜间睡梦治理。
    business_ref_type: str | None = None

    # 从参数字典或工具返回中提取实体主键的字段名(例如 "product_id"、"job_id")
    # 运行时会自动读取该字段的值,作为 business_ref_id 一并落盘。
    business_ref_id_field: str | None = None

    # 用户中途打断(Interrupt / 取消)时的防御策略说明:
    # 1. sync_read(读操作):直接取消协程或丢弃等待,完全无害；
    # 2. async_task / durable(异步长任务):若尚未提交到队列则拦截不提交；
    #    若已提交进数据库队列,则让后台 Worker 继续跑完(保证数据一致性),但当前对话轮次不再傻等；
    # 3. sync_write(写操作):已经发出的请求必须确认落地,不回滚、不重复发送,当前对话不再等。

    # ==========================================================================
    # 3. 治理、权限与安全元数据(面向安全与渐进式暴露)
    # ==========================================================================

    # 是否常驻加载:True 表示无论会话状态如何,始终暴露在大模型的 Tools 列表中
    always_load: bool = False

    # 是否延迟暴露(渐进式披露):True 表示默认不暴露给大模型,
    # 只有当特定技能(Skill)激活,或明确需要该重量级工具时才按需展开
    should_defer: bool = False

    # 语义检索匹配提示词(工具的“SEO搜索标签与同义词库”):
    # 1. 当前工程落地:在 ToolCatalog 启发式字段加权打分中拥有极高权重(命中 search_hint 加 25 分,
    #    远高于长文本 description 偶然命中的 15 分),配合 CJK N-gram 保证口语别名 100% 召回；
    # 2. 架构前瞻预留:未来工具若暴增到上千个,可直接作为向量模型(Embedding)的核心特征输入,
    #    将工具语义强行拉向高频搜索词,平滑升级到 Tool-Vector 检索。
    search_hint: str = ""

    # 风险等级:"low"(安全)、"medium"(敏感)、"high"(高危,如扣款、清空数据)
    risk_level: ToolRiskLevel = "low"

    # 是否纯只读(只读工具天生并发安全,绝不修改任何持久化数据)
    read_only: bool = False

    # 是否允许跨调用缓存结果(默认 False 遵循 Fail-Closed,仅无副作用且不依赖易变上下文的纯读工具可显式开启)
    cacheable: bool = False

    # 是否具备破坏性(如删除文件、注销账户、重置数据库)
    destructive: bool = False

    # 并发安全锁开关(默认 False):
    # 遵循安全闭环原则(Fail closed)——默认工具只能单线程串行执行；
    # 只有显式声明 concurrency_safe = True 的工具,才允许在一个轮次中与其它工具并行并发跑。
    concurrency_safe: bool = False

    # 是否需要人工审批(HITL - Human in the Loop):
    # True 表示大模型发起调用后,系统会挂起,等待人类在管理后台点击“批准”后方可真正执行。
    requires_approval: bool = False

    # 暴露作用域:限制工具在什么层级可见("global" 全局可见、"session" 会话可见、"skill" 技能绑定可见)
    exposure_scope: ToolExposureScope = "session"

    # ==========================================================================
    # 4. 参数预处理与校验钩子(可选钩子,父类已提供默认实现,子类按需重写)
    # ==========================================================================
    # 【关于为什么本节方法不加 @abstractmethod 的设计原则】:
    # 这些钩子方法在父类中均已提供了开箱即用的默认实现(如默认原样返回、默认通过校验、默认读类属性)。
    # 工业级面向对象设计中,绝对不能给自带默认实现的方法加 @abstractmethod,
    # 否则子类写一个最简单的工具,也会被 Python 强制逼着把所有这些钩子抄一遍空代码(接口污染)。
    # 子类只需按需重写:想定制逻辑就重写,不想定制直接继承即可,一行都不用多写。

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """
        【参数类型强制规整(防御性清洗)】
        大模型有时会把数字以字符串形式传入(如 '102' 而非 102),
        若声明了 `args_schema` 则自动通过 Pydantic 进行类型规整；否则原样返回。
        """
        if self.args_schema is None or not isinstance(params, dict):
            return params
        try:
            validated = self.args_schema.model_validate(params)
            return validated.model_dump(mode="python")
        except ValidationError:
            return params

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """
        【业务级参数前置校验】
        返回发现的错误原因字符串列表；若列表为空表示校验通过。
        若声明了 `args_schema`，自动运行 Pydantic 校验并输出可读错误；否则默认通过。
        """
        if self.args_schema is None:
            return []
        try:
            self.args_schema.model_validate(params)
            return []
        except ValidationError as exc:
            errors: list[str] = []
            for item in exc.errors():
                loc = ".".join(str(part) for part in item.get("loc") or ()) or "params"
                errors.append(f"{loc}: {item.get('msg', 'invalid value')}")
            return errors

    def concurrency_safe_for(self, params: dict[str, Any]) -> bool:
        """
        【细粒度动态并发安全判定】
        根据本次调用的具体入参判断是否允许并发(例如:读不同用户的数据可并发,改同一条数据必须加锁)。
        默认直接返回类的静态配置 self.concurrency_safe。

        【常见疑问与设计说明】:
        1. 为什么名字里有个 for？
           这里的 for 是英语介词“针对……”(Is it concurrency safe FOR these params?)，
           而不是 Python 的循环关键字！它表示“针对本次传入的这组特定参数，是否安全”。
        2. params 到底传进来了什么？
           params 是大模型在本次工具调用中亲口传给工具的实参字典(call.arguments)！
        3. 既然有类属性 concurrency_safe，为何还要多此一举传 params？
           因为很多复合型工具“既能读数据、又能删数据/改数据”。
           如果只靠静态配置:写死 False 会导致纯读操作也无法并发,吞吐暴跌;写死 True 会导致删改操作并发写坏数据。
           传入 params 就能让工具看碟下菜:若 params['action'] == 'read' 则放行并发,若写操作则加锁串行。
        4. 为什么要在基类写 del params？子类也必须写吗？
           在基类写 del params 纯粹是为了堵住静态检查工具(Ruff/Flake8/Pylint)报“变量未使用(Unused argument)”的告警；
           子类因为在重写该方法时要真正使用 params 提取字段,因此【子类绝不需要写 del params】！
        """
        del params
        return bool(self.concurrency_safe)

    # ==========================================================================
    # 5. 执行入口方法(核心业务逻辑落地处)
    # ==========================================================================
    # 【关于为什么 execute 与 prepare_task 不加 @abstractmethod 的深层原因】:
    # 因为 execution_mode 的 "inline"(同步内联) 与 "durable"(异步持久化) 是互斥的二选一模式！
    # Python 规定只要方法标记了 @abstractmethod,子类在实例化时就必须 100% 全部实现。
    # 如果两个方法都加了 @abstractmethod:
    # - 写 inline 工具(如查天气)的开发者,会被迫写一个完全用不上的 prepare_task() 垃圾空方法;
    # - 写 durable 工具(如测肤发图)的开发者,会被迫写一个完全用不上的 execute() 垃圾空方法。
    # 因此基类继承 ABC 表明抽象契约,但采用 raise NotImplementedError 代替 @abstractmethod,
    # 优雅支持“按执行模式二选一按需实现”。

    async def execute(self, **kwargs) -> ToolResult:
        """
        【执行 inline 同步工具的核心入口】

        当 execution_mode == "inline" 时,系统会直接在当前进程同步调用此方法(原地执行)。
        【注意】:inline 工具既不进 Redis 也不进 Kafka,执行完直接把结果喂回大模型！
        入参 kwargs 即为大模型根据 self.parameters 生成的实参字典。

        【编写规范 (这是写给子类开发者的施工守则，而非基类自己)】:
        - 始终且必须返回 ToolResult 实例!
        - 绝对不要在此方法中直接向外 throw 崩溃异常；
        - 若发生任何异常,请用 try...except 捕获,并包装成 ToolResult(ok=False, content=str(err)) 返回。
        """
        # 基类写 raise NotImplementedError 是为了当质检员:
        # 防止开发者继承了 Tool 却粗心漏写了 execute() 方法,避免系统带着假实现上线引发静默 Bug！
        raise NotImplementedError(f"Tool '{self.name}' does not implement execute()")

    async def prepare_task(self, **kwargs) -> TaskEnvelope | ToolResult:
        """
        【为 durable 持久化异步任务准备打包信封 (投递前封信封)】

        当 execution_mode == "durable" 时触发。
        【核心认知】:
        1. 本方法绝对不是 asyncio.create_task！内存协程一断电就丢了,不能称为 durable；
        2. prepare 意思是“打包信封”:校验入参合法性,并将参数打包成一个可持久化落盘的 TaskEnvelope(信封对象)；
        3. 若涉及大文件(如自拍照片),应先直传火山引擎 TOS 对象存储,信封里只装轻量的 TOS URL,绝不把大图塞入信封；
        4. 【返回值规范】:
           - 正常成功时:必须返回 TaskEnvelope(信封对象)！此时任务尚未进入队列,也没有 queue_id；
           - 入参明显非法时:可提前返回 ToolResult(ok=False, content=...) 进行“短路拦截”,中止提交。
        """
        raise NotImplementedError(
            f"Tool '{self.name}' does not implement prepare_task()"
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        """
        【durable 任务成功入库后的生命周期事件钩子 (Post-Submission Lifecycle Hook)】

        【1. 触发时序与执行链路】
        本方法在 durable 模式工具的完整生命周期中严格位于以下位置：
            1. prepare_task(**kwargs) -> 验证入参并打包生成 TaskEnvelope (尚未进队列，此时无 queue_id)
            2. runtime._submit_runtime_task(task) -> 先落盘写入 PostgreSQL 通用事实表 (agent_runtime_tasks, status='queued')，
                                                   再通过 XADD/Producer 推入持久化队列 (Redis Streams / Kafka)，
                                                   并取得全局唯一的排队流水号 `queue_id`
            3. ★ await tool.on_task_submitted(task, queue_id) -> 【正是在此处触发本钩子！】
            4. tool.durable_result(task, queue_id) -> 生成供大模型在下一轮 ReAct 对话中使用的 ToolResult 回执单

        【2. 为什么需要这个方法？解决的核心架构痛点是什么？】
        核心目的：“关注点分离 (Separation of Concerns)”与“多表状态协同 (业务实体反向关联)”。
        - 通用框架层 (simpleclaw):
          框架是领域无关的通用调度器，它只负责维护通用事实表 `agent_runtime_tasks`，完全不知道也不应该知道
          各个具体业务域的表结构（如魔镜的媒体资源表 agent_media_assets、图片分析记录 image_jobs 等）。
        - 具体业务工具层 (如 Mojing 的 AnalyzeImageTool):
          业务端往往有自己的领域数据库。以魔镜测肤为例：
          当用户上传图片时，业务表 `agent_media_assets` 的初始状态是 `uploaded`；
          当框架确认任务真正入队、排队号 `queue_id` 生成后，业务域必须同步将该图片记录更新为：
            - `status = 'queued'` (排队中)
            - `runtime_task_id = task.task_id` (关联通用任务ID)
            - `queue_id = queue_id` (关联物理队列消息ID)
          如果将这段业务逻辑硬编码在通用框架中，就会严重破坏分层边界；
          如果写在 `prepare_task` 中，此时任务根本还没入队，一旦后面入队抛错，业务表就会变成脏状态！
          因此，`on_task_submitted` 是通用调度器向具体业务工具下发的唯一“已成功入队握手凭证”。

        【3. 为什么基类实现写的是 `del task, queue_id`，而不是 `@abstractmethod` 或 `pass`？】
        - 为什么不加 `@abstractmethod`？
          因为本方法属于【可选生命周期钩子 (Optional Hook)】，而非必填契约。
          许多工具只需依赖通用事实表，并不维护自己的私有业务表。如果加了 `@abstractmethod`，
          每一个子类都要被迫实现一段毫无意义的样板代码。
        - 为什么写 `del task, queue_id` 而不是 `pass`？
          在静态代码检查工具 (如 Ruff, Flake8, Pyright 等) 中，函数声明了实参却完全不使用会被判定为
          “Unused parameter (未使用的变量)”。写 `del task, queue_id` 能在不产生任何运行时开销的前提下，
          优雅地消除 linter 报警，明确表达“基类默认无操作 (No-op)”。

        【4. 容错保障机制】
        在 `execution_runtime` 中，调用 `await tool.on_task_submitted(...)` 时外层包裹了严格的 `try...except`。
        即使具体业务表更新失败或监控打点网络超时，框架仅记录 Warning 日志，而不会向外抛崩整体流程，
        确保已成功入队落盘的 durable 任务和回执单能够顺利推进到下一步。

        【5. 魔镜工程落地参考 (Mojing/tools/image_tools.py)】:
        ```python
        async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
            await self._image_repo.mark_queued(
                str(task.payload.get("job_id") or ""),
                task_id=task.task_id,
                queue_id=queue_id,
                payload=task.payload,
            )
            logger.info("analyze_image queued: job_id={} queue_id={}", task.payload.get("job_id"), queue_id)
        ```
        """
        del task, queue_id

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        """
        【durable 任务入队成功后,生成返回给大模型 ReAct 循环的官方回执单】

        【为什么有了 prepare_task 还需要 durable_result？】
        因为执行时序与数据状态截然不同！
        - prepare_task 发生在投递前(封信封),此时任务还没进队列,根本不可能预知 queue_id；
        - 框架拿到信封后,先落盘 PostgreSQL,再用 XADD 塞入 Redis Streams,此时 Redis 才会生成排队号 queue_id；
        - 拿到新鲜出炉的 queue_id 之后,框架调用本方法 durable_result,把 task_id、queue_id 盖上官方印章,
          组装成 ToolResult(ok=True) 汇报给大模型。
        - 大模型看到此回执单,便可在下一轮自然安抚用户:“已帮您提交测肤,排队流水号为 #task_id,稍后出结果”。
        - 子类可重写本方法,为大模型注入贴心的 model_guidance 提示词(如叮嘱模型不要谎称任务已做完)。
        """
        import json

        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": self.durable_action,
                    "task_id": task.task_id,
                    "task_type": task.task_type,
                    "trace_id": task.trace_id,
                    "queue_id": queue_id,
                },
                ensure_ascii=False,
            )
        )
