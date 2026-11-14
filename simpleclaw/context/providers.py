"""
【文件模块说明】
本文件定义了 SimpleClaw 运行时框架中通用的“上下文提供方(Context Provider)接口规范与数据协议”。

SimpleClaw(底层框架)拥有协议定义与渲染组装规则；
具体业务层(例如 Mojing 业务项目)去实现这些协议,提供具体的上下文数据。
"""

# 启用未来注解特性:让类型注解在运行时以字符串形式存储,支持类型的前向引用,避免循环引用报错
from __future__ import annotations

# 从 dataclasses 模块导入数据类装饰器和字段配置函数
# @dataclass 自动为类生成 __init__、__repr__ 等方法,无需手写模板代码
from dataclasses import dataclass, field

# 导入 Python 类型标注的核心组件:
# TYPE_CHECKING: 一个特殊的布尔常量,在代码静态检查时为 True,在实际运行时为 False
# Any: 代表任意类型(不限制类型)
# Literal: 字面量类型,用于限制变量的取值只能是指定的几个固定字符串之一
# Protocol: 协议接口类,用于实现结构化子类型(类似接口/鸭子类型)
from typing import TYPE_CHECKING, Any, Literal, Protocol

# 仅在静态类型检查阶段导入 Memory 模块
# 这样在实际代码运行(Runtime)时不会真正执行这条 import,彻底避免了两个文件互相引用导致的死锁崩溃
if TYPE_CHECKING:
    from simpleclaw.memory.base import Memory


# ==============================================================================
# 类型别名(Type Aliases):给常用的复合类型起一个通俗易懂的别名
# ==============================================================================

# 内容类型:可以是纯字符串(str),也可以是复杂的多模态消息列表(例如图文混排的列表)
Content = str | list[dict[str, Any]]

# 注入该注意力单元时的角色身份:只能是系统指令 "system" 或用户身份 "user"
AttentionRole = Literal["system", "user"]

# 注意力包在上下文中的放置位置:
# "before_last_user": 插入在最后一轮用户提问的前面(最常用,能引导模型如何理解当前问题)
# "after_history": 插入在所有历史对话记录的后面
# "tail": 强制追加在最末尾
AttentionPlacement = Literal["before_last_user", "after_history", "tail"]

# 注意力包的生命周期(何时应该被注入):
# "one_turn": 仅当前轮次有效,用完即焚
# "until_changed": 只要内容没发生改变,就不重复注入(节省 Token)
# "periodic": 周期性注入(根据时间间隔定时发给模型提醒)
# "always": 每一轮对话始终强制注入
AttentionLifetime = Literal["one_turn", "until_changed", "periodic", "always"]


# ==============================================================================
# 数据实体定义(Data Structures)
# slots=True: 优化内存占用,禁止动态向实例添加额外属性,提升访问速度
# ==============================================================================

@dataclass(slots=True)
class ContextBuildContext:
    """
    【上下文构建入参容器】
    在组装发给大模型的信息时,把当前轮次所知的所有背景状态打包传给各个 Provider。
    """

    # 历史对话记录列表(包含之前的对话消息对象)
    history: list[Any]

    # 用户在当前轮次输入的原始问题文本
    query: str = ""

    # 多租户系统中的租户唯一标识,默认是通用租户 "__default__"
    tenant_key: str = "__default__"

    # 缓存通道标识(用于区分不同 Agent 的缓存池)
    cache_lane: str = "agent"

    # 会话级缓存的 key(用于命中底层大模型供应商的 Prefix Caching 前缀缓存)
    cache_session_key: str = ""

    # 存放任意自定义业务附加信息的字典
    # default_factory=dict: 确保每个实例拥有独立的空字典,避免多个对象共享同一个字典对象
    metadata: dict[str, Any] = field(default_factory=dict)

    # 当前会话中已激活的技能/工具名称列表(例如 ['web_search', 'calculator'])
    active_skills: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PromptSection:
    """
    【静态稳定提示词片段】
    专门用于存放长期不变的内容(如核心人设、不可违背的红线规则)。
    这些内容放在最开头,能最大化利用大模型的 Prefix Caching(前缀缓存)降低延迟与成本。
    """

    # 具体的提示词文本内容
    content: str

    # 来源标识,方便在日志里追踪这块内容是由谁提供的,默认是 "static"(静态)
    source: str = "static"

    # 元数据信息(如片段版本号、优先级等附加数据)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ContextSection:
    """
    【动态背景上下文片段】
    存放根据用户当前问题动态召回的被动背景资料(例如从向量库搜出来的记忆、外部知识库文档等)。
    """

    # 召回的知识或记忆文本内容
    content: str

    # 数据来源,标识是由哪个检索系统产生的,默认是 "dynamic"
    source: str = "dynamic"

    # 相关的元数据(如检索相似度分数、文档 ID 等)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AttentionPacket:
    """
    【结构化注意力单元(数据包)】
    它是一个带有调度策略的指令包。业务层不要直接乱改 Prompt 字符串,
    而是生成一个个 Packet,交给框架根据优先级(priority)和摆放位置(placement)精准注入。
    """

    # 要传递的核心内容(可以是字符串或复杂结构)
    content: Content

    # 来源标签,默认是 "attention"
    source: str = "attention"

    # 渲染优先级:数字越小越先被处理(或者数字越大权重越高,取决于排序策略),用于控制摆放前后顺序
    priority: int = 100

    # 该数据包的生命周期策略,默认是一轮对话用完即失效("one_turn")
    lifetime: AttentionLifetime = "one_turn"

    # 发送该注意力包时的消息角色("system" 还是 "user")
    role: AttentionRole = "system"

    # 插入位置:默认放在当前用户提问的前面("before_last_user"),让大模型最清晰地看到这个约束
    placement: AttentionPlacement = "before_last_user"

    # 元数据(比如哈希签名,用于配合 until_changed 判断内容是否变化)
    metadata: dict[str, Any] = field(default_factory=dict)


# ==============================================================================
# 协议定义(Protocols):类似接口契约,规定业务类必须提供哪些方法
# ==============================================================================

class StablePromptProvider(Protocol):
    """
    【静态前缀提供方协议】
    任何想给系统开头提供“固定 Prompt”的类,都必须实现该接口。
    """

    async def collect_stable_prompt(
        self,
        ctx: ContextBuildContext,
    ) -> list[PromptSection]:
        """
        根据传入的构建上下文 ctx,异步收集并返回一组静态提示词片段。
        ...(省略号)表示接口只做签名声明,不写具体执行代码。
        """
        ...


class DynamicContextProvider(Protocol):
    """
    【动态背景上下文提供方协议】
    任何想给系统提供“检索资料、临时环境数据”的类,必须实现该接口。
    """

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        """
        根据传入的构建上下文 ctx,异步收集并返回一组动态上下文片段。
        """
        ...


class AttentionProvider(Protocol):
    """
    【注意力数据包提供方协议】
    任何想在特定时机对模型注意力进行“精准干预”的模块,必须实现该接口。
    """

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        """
        根据传入的构建上下文 ctx,异步收集并返回当前轮次需要生效的注意力包列表。
        """
        ...


# ==============================================================================
# 协议的具体实现样例(Implementation)
# ==============================================================================

@dataclass(slots=True)
class MemoryDynamicContextProvider:
    """
    【记忆模块的动态上下文提供方实现】
    这是 DynamicContextProvider 协议的一个具体落地实现。
    它的任务是:调用长期记忆组件(Memory),根据用户的提问检索最相关的记忆片段,
    并包装成 ContextSection 交付给框架。
    """

    # 具体的底层记忆系统实例(用引号包裹 "Memory",支持类型前向引用)
    memory: "Memory"

    # 检索记忆时最多返回条数,默认取最相关的 20 条
    top_k: int = 20

    # 来源标识,固定标记为 "memory"
    source: str = "memory"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        """
        实现 DynamicContextProvider 协议规定的方法:
        1. 读取用户当前轮次的提问 ctx.query
        2. 向记忆库检索相关的记忆文本
        3. 组装成 ContextSection 列表返回
        """
        # 异步调用 memory 组件的 as_section 方法,输入当前用户问题和条数进行向量相似度检索
        section = await self.memory.as_section(query=ctx.query, top_k=self.top_k)

        # 防御性判断:如果没有搜出任何记忆,或者返回的只是一堆无意义的空白字符
        if not section or not section.strip():
            # 直接返回空列表,不给大模型拼接任何空文本
            return []

        # 查到了有效的记忆文本,将其封装进 ContextSection 数据对象中返回
        return [ContextSection(content=section, source=self.source)]