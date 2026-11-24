"""
【DreamStore 梦境存储契约与内存实现 (Dream Store Protocol & In-Memory Store)】

================================================================================
【设计职责与持久化分层】
梦境系统要实现"状态可审计、进度可恢复、冲突可防范",必须依赖严谨的数据持久化支撑:
1. 'save_candidate' / 'update_candidate_status':
   记录每一次从外界捕获的潜在梦境候选人,记录其流转状态(candidate -> admitted/skipped/superseded)。
2. 'save_job' / 'update_job_status':
   跟踪正式任务从入队、开始、到成功或失败的生命周期,精确记录毫秒时间戳,为冷却机制提供依据。
3. 'running_scope_keys':
   实时提供正在运行或排队中的任务作用域列表,充当并发互斥锁的前置快速过滤器。
4. 'last_succeeded_at_ms':
   记录指定作用域上一次成功完结做梦的时间戳,支撑防抖冷却逻辑。
5. 'save_artifacts':
   持久化梦境产生的认知成果物草稿(Draft Artifacts)。

本模块提供了抽象契约基类 'DreamStore',以及专为测试与单机调试打造的纯内存实现 'InMemoryDreamStore'。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import replace

from Mojing.dream.protocol import (
    DreamArtifact,
    DreamCandidate,
    DreamJob,
    DreamStatus,
    now_ms,
)


class DreamStore(ABC):
    """梦境治理事实的持久化契约抽象基类 (Abstract Persistence Contract)。"""

    @abstractmethod
    async def save_candidate(self, candidate: DreamCandidate) -> None:
        """持久化保存一条新捕获的候选人记录。"""
        ...

    @abstractmethod
    async def update_candidate_status(
        self,
        candidate_id: str,
        status: DreamStatus,
        *,
        updated_at_ms: int | None = None,
    ) -> None:
        """更新候选人的生命周期状态(如推进为 admitted, skipped, superseded)。"""
        ...

    @abstractmethod
    async def save_job(self, job: DreamJob) -> None:
        """创建并保存一个正式的梦境任务。"""
        ...

    @abstractmethod
    async def get_job(self, job_id: str) -> DreamJob | None:
        """根据 Job ID 查询任务详情。若不存在返回 None。"""
        ...

    @abstractmethod
    async def update_job_status(
        self,
        job_id: str,
        status: DreamStatus,
        *,
        last_error: str | None = None,
        queued_at_ms: int | None = None,
        started_at_ms: int | None = None,
        completed_at_ms: int | None = None,
    ) -> None:
        """更新任务状态及生命周期时间戳(queued/running/succeeded/failed)。"""
        ...

    @abstractmethod
    async def save_artifacts(self, artifacts: list[DreamArtifact]) -> None:
        """批量持久化保存梦境产生的认知沉淀资产。"""
        ...

    async def list_jobs(
        self,
        *,
        statuses: set[DreamStatus] | None = None,
        limit: int = 10,
    ) -> list[DreamJob]:
        """按状态列表查询就绪任务,用于框架自驱动的排空消费(drain_ready)。

        【源码兼容性设计】:
        基类默认安全返回空列表 '[]',保证遗留旧自定义 Store 无需强制实现该方法也能正常运行;
        持久化数据库 Store 建议覆写此方法以利用索引获得极佳查询性能。
        """
        del statuses, limit
        return []

    @abstractmethod
    async def running_scope_keys(self) -> set[str]:
        """获取当前系统中所有处于排队或运行中状态的梦境任务作用域键集合。"""
        ...

    @abstractmethod
    async def last_succeeded_at_ms(self, scope_key: str) -> int | None:
        """获取指定作用域上一次成功完结做梦的毫秒时间戳,若从未运行成功过返回 None。"""
        ...
