"""
【SessionMemory — 纯内存非持久化记忆实现】

================================================================================
【设计背景与适用场景】
在真实企业级大模型项目开发中,搭建一套完整的向量数据库(如 Milvus/PgVector)或云端数据库
往往需要复杂的 Docker 容器或网络凭据。
'SessionMemory' 使用纯 Python 原生字典('dict')实现 'Memory' 抽象契约:
1. 「轻量免运维」: 零外部依赖,随起随用,进程销毁即自动清理,天然具有沙盒隔离特性。
2. 「单元测试利器」: 编写 CI/CD 单元测试时,毫秒级启动,无需任何 Mock 桩代码。
3. 「基准性能对照」: 提供纯内存操作的纳秒级检索极限,用于测量真实网络存储后端带来的延迟损耗。

【注意与限制】:
由于所有数据仅驻留在进程内存中:
- 进程重启、服务部署升级、容器缩容后,所有记忆数据将彻底丢失。
- 仅适用于单机单进程场景;在多实例水平扩展(K8s 多 Pod)时,请切换为分布式存储实现(如 Redis/PostgreSQL)。
"""

from __future__ import annotations

from Mojing.memory.base import Memory, MemoryItem


class SessionMemory(Memory):
    """以内存字典为底座的纯内存 Memory 实现。

    在 Python 单进程事件循环('asyncio')的协作式调度模型下,普通字典的读写具有原子性,
    因此在无外部 IO 穿插的异步协同场景下天然是安全的。
    """

    def __init__(self) -> None:
        # 内存存储字典: {key: MemoryItem}
        # Python 3.7+ 字典天然保持插入顺序(Insertion Order),这一特性用于支持尾部切片(最新优先)
        self._store: dict[str, MemoryItem] = {}

    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
    ) -> None:
        """向内存字典写入一条记忆。相同 key 会直接覆盖替换旧条目。"""
        self._store[key] = MemoryItem(
            key=key,
            content=content,
            description=description,
            metadata=metadata or {},
        )

    async def retrieve(self, query: str = "", top_k: int = 20) -> list[MemoryItem]:
        """从内存字典检索匹配的记忆条目。

        【多层级文本子串匹配算法】:
        1. 若指定了 'query':
           - 将查询词转化为全小写;
           - 依次在记忆的 'key'(键名)、'description'(摘要)、'content'(正文) 中进行子串命中搜索;
           - 只要任意一处包含该关键词,即判定为命中。
        2. 若 'query' 为空:
           - 默认按插入顺序取尾部切片 'items[-top_k:]',将最近刚存入的记忆优先召回。

        【参数】:
            query (str): 关键词查询串。
            top_k (int): 最多召回条目上限(默认 20)。

        【返回值】:
            list[MemoryItem]: 命中的记忆条目切片。
        """
        items = list(self._store.values())

        if query:
            q = query.lower()
            # 宽容的多字段大小写不敏感匹配
            items = [
                i
                for i in items
                if q in i.key.lower()
                or q in i.description.lower()
                or q in i.content.lower()
            ]

        # 取尾部最多 top_k 条(如果总数不足 top_k,Python 负索引切片会自动安全返回全部项)
        return items[-top_k:]
