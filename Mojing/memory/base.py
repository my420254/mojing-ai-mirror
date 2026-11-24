"""
【Memory 记忆抽象契约模块 (Memory Abstract Interface)】

================================================================================
【设计理念与冷热读写分离架构】
本模块定义了所有长效记忆后端(Memory Backend)必须遵循的基类契约。
在微服务工业级实践中,记忆的读写通常呈现出极端的不对称性,因此架构上强制采用冷热分离:

1. 读路径 (热路径 / Hot Path —— 极度敏感于延迟):
   - 触发时机: 每一轮对话开始时,'ContextBuilder' 组装提示词的阶段。
   - 行为: 调用 'retrieve()' 或 'as_section()',检索与当前话题最相关的 Top-K 条记忆。
   - 延迟要求: 必须在 10~50 毫秒内极速返回!否则会直接拖慢用户的首次等待时间(TTFT)。
   - 注入位置: 注入到 System Prompt 的动态尾部(Dynamic Tail),或作为可缓存记忆片段。

2. 写路径 (冷路径 / Cold Path —— 极度宽容于耗时):
   - 触发时机: 一轮对话彻底结束、回答已向用户流式推送完毕之后。
   - 行为: 由 'PostrunHook' 或异步 Durable Worker 消费执行,调用 'store()' 进行增删改。
   - 耗时特性: 可以在后台慢慢推演几秒钟,绝不阻塞用户主响应流!

================================================================================
【存储后端的多样性】
框架只定义协议 'Memory',具体底层存储完全由应用层自由实现:
- 关系型存储: 如 PostgreSQL(以主键 key 建立唯一索引与全量模糊查询)。
- 向量数据库: 如 Milvus / Qdrant / PgVector(通过语义 embedding 计算余弦相似度)。
- 内存字典: 如 'SessionMemory'(用于测试或本地单机极简运行)。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class MemoryItem:
    """单条长效记忆条目数据载体 (Memory Item DTO)。

    【属性详解】:
        key (str):
            【作用】记忆的唯一主题标识符(Topic / Subject)。
            【命名规范】通常使用层级化或语义化的英文下划线键,例如:
            '"user.skin.barrier_status"'(皮肤屏障状态)、'"user.allergy.alcohol"'(酒精过敏史)。
            【核心作用】用于唯一索引与等值覆盖更新(Upsert)。

        content (str):
            【作用】该条记忆的完整事实文本内容。
            【示例】'"用户自述为轻度玫瑰痤疮,极易泛红发烫,严禁使用任何水杨酸和高浓度酒精类护肤品。"'

        description (str):
            【作用】用于在 Prompt 目录区快速展示的一句话超短摘要(单行索引)。
            【示例】'"轻度玫瑰痤疮,泛红禁用酸类"'。
            【意义】在大模型做粗筛或者在 Token 紧张时,仅展示 description 可以节约 80% Token!

        metadata (dict):
            【作用】附加扩展元数据字典(如置信度 score、来源消息 seq、过期时间 TTL、标签 tags 等)。
    """

    key: str              # 主题 / 唯一标识符
    content: str          # 完整内容文本
    description: str = "" # 用于索引区域的单行摘要
    metadata: dict = field(default_factory=dict)


class Memory(ABC):
    """所有长效记忆持久化后端必须实现的抽象基类契约。"""

    @abstractmethod
    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
    ) -> None:
        """写入或更新一条长效记忆条目 (Upsert 语义)。

        【幂等性与覆盖原则】:
        若系统中已存在相同 'key' 的条目,必须使用最新内容直接覆盖,确保同一事实在全局只有一份权威定义,
        防止记忆产生自相矛盾的冲突(如一条记着"喜欢冷水洗脸",另一条记着"喜欢温水洗脸")。

        【参数】:
            key (str): 记忆主题键。
            content (str): 记忆完整正文。
            description (str): 单行简述摘要(选填)。
            metadata (dict | None): 扩展元数据(选填)。
        """
        ...

    @abstractmethod
    async def retrieve(self, query: str = "", top_k: int = 20) -> list[MemoryItem]:
        """按相关性检索与当前上下文匹配的记忆条目列表。

        【查询策略】:
        1. 若传入了具体的 'query'(如当前用户的提问):
           - 向量存储实现: 计算 embedding 语义相似度,返回距离最近的 Top-K 条。
           - 关系数据库实现: 进行全文检索(Full-text Search)或关键词匹配。
        2. 若 'query' 为空:
           - 默认按最近更新或最近访问时间(LRU/MRU)返回最新沉淀的条目。

        【参数】:
            query (str): 检索提示词或当前用户问题。
            top_k (int): 最大召回条数(默认 20 条)。
        """
        ...

    async def as_section(self, query: str = "", top_k: int = 20) -> str:
        """将检索到的记忆条目渲染为结构化的 Markdown 文本区块,便于直接注入提示词。

        【默认组装格式】:
            # Memory

            - topic_a — 单行描述
            - topic_b — 单行描述

        【容错特性】:
        若系统当前没有任何相关的长效记忆,安全返回空字符串 '""',绝不输出无意义的空标题 '# Memory',
        避免给大模型造成困惑。
        """
        items = await self.retrieve(query=query, top_k=top_k)
        if not items:
            return ""
        lines = [
            f"- {item.key} — {item.description or item.content[:80]}"
            for item in items
        ]
        return "# Memory\n\n" + "\n".join(lines)
