"""
【注意力发射持久化协议模块】

核心设计分工：
- 框架层(Framework)掌管生命周期语义(比如：判定什么叫“直到变更 until_changed”、什么叫“周期性 periodic”)。
- 应用业务层(Applications)掌管存储后端落地：可以是 PostgreSQL、Redis、日志系统,或者本文件中提供的默认内存存储实现。
"""

# 启用未来注解特性：延迟解析类型注解,支持在类定义内部或前向引用自身类型,防止循环导入
from __future__ import annotations

import time

# replace: 用于对 dataclass 实例进行浅拷贝并安全替换指定字段
from dataclasses import dataclass, field, replace
from typing import Any, Protocol


def now_ms() -> int:
    """获取当前 UNIX 时间戳(毫秒级精度)。"""
    return int(time.time() * 1000)


@dataclass(slots=True)
class AttentionEmissionRecord:
    """
    【注意力发射持久化游标记录】

    用于记录某一个特定注意力数据包(Attention Packet)在历史流转中的状态游标(Cursor),
    以便框架据此判断“本轮对话该不该把这条信息发送给大模型”。
    """

    # 该条注意力单元的唯一标识键(如: "tenantA:session1:user_preference_packet")
    key: str

    # 多租户系统中的租户标识符,默认值为 "__default__"
    tenant_key: str = "__default__"

    # 当前绑定的会话 ID / 会话标识符
    session_key: str = ""

    # 缓存通道标识(用于区分不同 Agent 或业务通道的缓存池)
    cache_lane: str = "agent"

    # 数据来源标识,默认标记为 "attention"
    source: str = "attention"

    # 摆放位置(如: "before_last_user" 放在最后一条用户输入之前)
    placement: str = "before_last_user"

    # 注入该消息时的角色身份(如: "system" 系统指令 或 "user" 用户身份)
    role: str = "system"

    # 内容的签名/哈希指纹(Signature)：
    # 用于检测数据内容是否发生变化。如果新数据的签名与此处的 signature 一致,说明内容没变,
    # 在 "until_changed" 生命周期下就可以跳过发射,避免重复消耗 Token。
    signature: str = ""

    # 该数据包被上游扫描/检测到的累计总次数(不管最终有没有实际发给大模型)
    seen_count: int = 0

    # 该数据包真正被成功注入/发射给大模型(LLM)的累计总次数
    emitted_count: int = 0

    # 最近一次被检测/扫描到的时间戳(毫秒),默认为创建记录时的当前时间
    # default_factory 保证每次实例化时动态调用 now_ms()
    last_seen_at_ms: int = field(default_factory=now_ms)

    # 最近一次真正发送给大模型的时间戳(毫秒)；如果从未发送过则为 None
    last_emitted_at_ms: int | None = None

    # 附加的自定义元数据字典
    # default_factory=dict 保证每个对象拥有独立的新字典,避免不同实例间共享可变对象
    metadata: dict[str, Any] = field(default_factory=dict)


class AttentionEmissionStore(Protocol):
    """
    【注意力发射存储抽象协议(接口契约)】

    规定了任何存储后端(如 RedisAttentionStore、PostgresAttentionStore)都必须实现的接口规范。
    属于结构化子类型(鸭子类型),实现类无需显式继承此类,只需实现以下异步方法即可。
    """

    async def get(self, key: str) -> AttentionEmissionRecord | None:
        """
        根据唯一标识 key 查询对应的注意力发射记录。
        如果不存在则返回 None。
        """
        ...

    async def save(self, record: AttentionEmissionRecord) -> AttentionEmissionRecord:
        """
        保存或更新指定的注意力发射记录,并返回保存后的记录对象。
        """
        ...


class InMemoryAttentionEmissionStore:
    """
    【进程内内存存储实现】

    AttentionEmissionStore 协议的内置落地实现。
    数据保存在当前进程的内存字典中,适用于单元测试(Tests)或单进程运行环境(Single-process runtimes)。
    注意：跨进程或多服务副本部署时状态无法共享,生产多实例场景需替换为 Redis 或数据库实现。
    """

    def __init__(self) -> None:
        # 使用内存字典保存所有发射记录,键为 record.key,值为 AttentionEmissionRecord 对象
        self.records: dict[str, AttentionEmissionRecord] = {}

    async def get(self, key: str) -> AttentionEmissionRecord | None:
        """从内存字典中检索记录,兼容 key 为 None 或包含多余首尾空格的情况。"""
        return self.records.get(str(key or "").strip())

    async def save(self, record: AttentionEmissionRecord) -> AttentionEmissionRecord:
        """
        保存记录到内存字典中：
        1. 使用 replace 浅拷贝 record 对象,并对 metadata 执行 dict(...) 深拷贝/副本隔离,
           防止外部调用者在后续执行中修改 metadata 字典而影响已存入的数据；
        2. 以 record.key 为索引写入内存字典；
        3. 返回持久化后的副本对象。
        """
        stored = replace(record, metadata=dict(record.metadata or {}))
        self.records[stored.key] = stored
        return stored
