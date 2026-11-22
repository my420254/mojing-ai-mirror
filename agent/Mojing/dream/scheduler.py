"""
【DreamScheduler 梦境总调度器 (Dream Scheduler)】

================================================================================
【设计职责与协作链路】
调度器是连接「候选人 (Candidate)」、「策略裁决 (Policy)」与「异步任务队列 (Task Queue)」的枢纽:
1. 候选人持久化与上下文补全:
   接收上游产生的 `DreamCandidate`,首先存入 Store 备案,确保状态有痕迹;
   若调用方未传入上下文,调度器会自动从 Store 查询当前全系统正在运行的作用域列表及冷却时间。
2. 委托策略评估:
   调用 `DreamAdmissionPolicy.admit()` 获取决策。若被拒签,将候选人标记为 `skipped`,直接结束。
3. 晋级为正式任务 (Job Promotion):
   若获准准入,将候选人状态推进为 `admitted`,紧接着基于候选人实例化一个强类型的 `DreamJob`,
   并将候选人标记为 `superseded`(已被正式任务替代)。
4. 投递异步执行队列 (Task Queue Integration):
   若配置了底层分布式运行时(`_runtime`),将 Job 打包为符合 SimpleClaw 规范的标准信封(`TaskEnvelope`),
   调用 `submit_task` 推入后台低优先级流(`BACKGROUND_STREAM`),将 Job 状态推进为 `queued`。
"""

from __future__ import annotations

from dataclasses import dataclass

from Mojing.dream.policy import (
    DreamAdmissionContext,
    DreamAdmissionDecision,
    DreamAdmissionPolicy,
)
from Mojing.dream.protocol import DreamCandidate, DreamJob, now_ms
from Mojing.dream.store import DreamStore
from Mojing.runtime.task_protocol import BACKGROUND_STREAM, TaskStream


@dataclass(slots=True)
class DreamScheduleResult:
    """调度执行的最终综合结果封装 (Schedule Result DTO)。

    【属性详解】:
        decision (DreamAdmissionDecision):
            【作用】海关策略签发的裁决结果(包含是否准入、拒签原因)。
        job (DreamJob | None):
            【作用】若获准准入,返回生成的正式任务实体;若被拒签则为 None。
        queue_message_id (str | None):
            【作用】若成功投递进分布式消息队列(如 Kafka / Redis / Celery),记录其消息流水号。
    """

    decision: DreamAdmissionDecision
    job: DreamJob | None = None
    queue_message_id: str | None = None

    @property
    def admitted(self) -> bool:
        """快捷属性: 判断该候选人是否真正准入且成功生成了正式任务。"""
        return self.decision.allowed and self.job is not None


class DreamScheduler:
    """梦境任务准入、建单与入队协调调度器。"""

    def __init__(
        self,
        *,
        store: DreamStore,
        policy: DreamAdmissionPolicy | None = None,
        runtime: object | None = None,
        stream: TaskStream = BACKGROUND_STREAM,
        task_type: str = "dream",
    ) -> None:
        """初始化调度器。

        【参数详解】:
            store (DreamStore): 梦境事实存储库(内存版或数据库版)。
            policy (DreamAdmissionPolicy | None): 准入策略引擎(若不传默认使用标准防抖避让策略)。
            runtime (object | None): 底层分布式任务运行时(可选,若提供则会自动进行投递入队)。
            stream (TaskStream): 任务投递的流量通道,默认使用后台流 `BACKGROUND_STREAM`。
            task_type (str): 投递的任务类型标签,默认为 "dream"。
        """
        self._store = store
        self._policy = policy or DreamAdmissionPolicy()
        self._runtime = runtime
        self._stream = stream
        self._task_type = task_type

    async def schedule(
        self,
        candidate: DreamCandidate,
        *,
        context: DreamAdmissionContext | None = None,
    ) -> DreamScheduleResult:
        """全流程调度评估与建单入队方法。

        【执行步骤】:
        1. 持久化候选人对象;
        2. 组装/补全准入事实上下文(拉取并发中的作用域集合与冷却时间戳);
        3. 策略评估: 拒签则记录 skipped 并退出;
        4. 放行: 生成 DreamJob,更新候选人为 superseded;
        5. 入队: 若存在 runtime,打包为 TaskEnvelope 投递入队并更新状态为 queued。
        """
        # 1. 存档候选人
        await self._store.save_candidate(candidate)

        # 2. 补全准入事实环境
        ctx = context
        if ctx is None:
            ctx = DreamAdmissionContext(
                running_scope_keys=await self._store.running_scope_keys(),
                last_succeeded_at_ms=await self._store.last_succeeded_at_ms(
                    candidate.scope_key
                ),
            )
        elif not ctx.running_scope_keys:
            ctx.running_scope_keys.update(await self._store.running_scope_keys())
            if ctx.last_succeeded_at_ms is None:
                ctx.last_succeeded_at_ms = await self._store.last_succeeded_at_ms(
                    candidate.scope_key
                )

        # 3. 策略准入判定
        decision = self._policy.admit(candidate, ctx)
        if not decision.allowed:
            await self._store.update_candidate_status(candidate.candidate_id, "skipped")
            return DreamScheduleResult(decision=decision)

        # 4. 准入放行并建单
        await self._store.update_candidate_status(candidate.candidate_id, "admitted")
        job = DreamJob.from_candidate(candidate)
        await self._store.save_job(job)
        await self._store.update_candidate_status(candidate.candidate_id, "superseded")

        # 5. 投递后台异步执行队列
        queue_message_id: str | None = None
        if self._runtime is not None:
            task = job.to_task_envelope(stream=self._stream, task_type=self._task_type)
            submit_task = getattr(self._runtime, "submit_task", None)
            if submit_task is None:
                raise RuntimeError("dream runtime must expose submit_task(task, ...)")
            queue_message_id = await submit_task(
                task, summary=f"dream admitted: {candidate.reason}"
            )
            # 更新任务为已入队排队中
            await self._store.update_job_status(
                job.job_id, "queued", queued_at_ms=now_ms()
            )
            job = await self._store.get_job(job.job_id) or job

        return DreamScheduleResult(
            decision=decision,
            job=job,
            queue_message_id=queue_message_id,
        )
