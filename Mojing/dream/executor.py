"""
【DreamExecutor 梦境任务运行时执行器 (Dream Runtime Executor)】

================================================================================
【设计职责与双轨执行模式】
'DreamExecutor' 负责接收派发下来的具体任务,驱动真正的业务执行函数('DreamRunner')跑完整个
"梦境反思与认知提炼"过程,并妥善落盘所有产出物('artifacts')与终态:

1. 双轨执行设计 (Dual-Track Architecture):
   - 模式一: 分布式 Worker 消费模式 (通过 'execute(task)'):
     在生产环境,作为后台独立 Worker 进程的消费入口,解析由消息队列派发的 'TaskEnvelope',
     推进状态从 'queued' -> 'running' -> 'succeeded' / 'failed'。
   - 模式二: 框架自驱动批处理排空模式 (通过 'drain_ready()'):
     在单机开发、本地测试或不需要部署独立 MQ 的轻量级场景下,直接从 Store 扫描处于 'admitted' / 'queued'
     状态的待办 Job,在当前进程就地串行排空执行!

2. 严密的资产留存与异常兜底:
   - 无论业务执行器('DreamRunner')内部调用大模型发生什么未知异常(网络超时、Token 超限、JSON 崩溃),
     执行器都会稳稳接住('try...except'),将 Job 状态推进为 'failed' 并落盘 'last_error',
     坚决防止 Worker 进程意外崩溃退出(OOM 或 Crash Loop)!
   - 执行成功后,自动将产出的所有认知沉淀资产('result.artifacts')批量落库。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from Mojing.dream.protocol import DreamJob, DreamResult, DreamStatus, now_ms
from Mojing.dream.store import DreamStore
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


class DreamRunner(Protocol):
    """业务应用层提供的梦境核心算法执行协议契约。

    应用层需要实现一个异步可调用对象(如子智能体 Subagent 或专项总结函数),入参为 DreamJob,
    出参为包含认知资产的 DreamResult。
    """

    async def __call__(self, job: DreamJob) -> DreamResult:
        ...


class DreamExecutor:
    """梦境任务适配与执行协调器。"""

    def __init__(
        self,
        *,
        store: DreamStore,
        runner: DreamRunner | Callable[[DreamJob], Awaitable[DreamResult]],
    ) -> None:
        """初始化执行器。

        【参数】:
            store (DreamStore): 梦境存储库。
            runner: 具体的业务梦境处理函数/子智能体。
        """
        self._store = store
        self._runner = runner

    async def __call__(self, task: TaskEnvelope) -> TaskExecutionResult:
        """支持将实例作为标准异步可调用对象(Callable)直接传递给底层 Worker。"""
        return await self.execute(task)

    async def drain_ready(
        self,
        *,
        limit: int = 10,
        statuses: set[DreamStatus] | None = None,
    ) -> list[TaskExecutionResult]:
        """从存储库中主动拉取就绪任务并就地执行 (框架内排空模式)。

        【适用场景】:
        本地 SDK 运行、单元测试、或者无需部署分布式消息队列的极简部署环境。
        """
        selected = set(statuses or {"admitted", "queued"})
        jobs = await self._store.list_jobs(statuses=selected, limit=limit)
        results: list[TaskExecutionResult] = []
        for job in jobs:
            if job.status == "admitted":
                # 将状态明确推进入队
                await self._store.update_job_status(
                    job.job_id, "queued", queued_at_ms=now_ms()
                )
                job = await self._store.get_job(job.job_id) or job
            # 顺序就地执行
            results.append(await self.execute(job.to_task_envelope()))
        return results

    async def execute(self, task: TaskEnvelope) -> TaskExecutionResult:
        """单任务正式执行主流程。

        【执行时序】:
        1. 根据 Task ID 从 Store 加载 Job,若未找到则自动从 TaskEnvelope 反向物化自愈;
        2. 推进 Job 状态为 'running',记录开始时间戳;
        3. 调用业务 Runner 跑大模型或复杂反思;
        4. 保存生成的认知成果物 ('save_artifacts');
        5. 推进状态为终态 ('succeeded' / 'skipped' / 'failed') 并向调度框架返回结果信封。
        """
        job = await self._store.get_job(task.task_id)
        if job is None:
            # 容错: 即使因消息延迟未预先落库,直接从信封中恢复出 Job 实体
            job = DreamJob.from_task_envelope(task)
            await self._store.save_job(job)

        # 标记为运行中
        await self._store.update_job_status(
            job.job_id, "running", started_at_ms=now_ms()
        )
        try:
            result = await self._runner(job)
        except Exception as exc:
            # 异常全包容防御
            error = str(exc) or exc.__class__.__name__
            await self._store.update_job_status(
                job.job_id,
                "failed",
                last_error=error,
                completed_at_ms=now_ms(),
            )
            return TaskExecutionResult.failed(error, summary="dream failed")

        # 批量保存梦境产出的认知资产(如提炼出的用户画像、提炼的经验教训等)
        if result.artifacts:
            await self._store.save_artifacts(result.artifacts)

        # 成功分支
        if result.status == "succeeded":
            await self._store.update_job_status(
                job.job_id,
                "succeeded",
                completed_at_ms=result.completed_at_ms,
            )
            return TaskExecutionResult.succeeded(
                summary=result.summary or "dream succeeded",
                details=result.to_dict(),
            )

        # 安全跳过分支(如反思评估后认为无需修改任何系统记忆)
        if result.status == "skipped":
            await self._store.update_job_status(
                job.job_id,
                "skipped",
                completed_at_ms=result.completed_at_ms,
            )
            return TaskExecutionResult.noop(
                summary=result.summary or "dream skipped",
                details=result.to_dict(),
            )

        # 失败兜底分支
        error = result.last_error or result.summary or "dream failed"
        await self._store.update_job_status(
            job.job_id,
            "failed",
            last_error=error,
            completed_at_ms=result.completed_at_ms,
        )
        return TaskExecutionResult.failed(
            error,
            summary=result.summary or "dream failed",
            details=result.to_dict(),
        )
