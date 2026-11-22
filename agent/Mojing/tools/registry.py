"""ToolRegistry —— Agent 系统的统一工具分发与并发门禁层。

==============================================================================
[模块核心架构与设计哲学]
==============================================================================
在复杂的 AI Agent 系统(如 ReAct 单循环或多 Agent 协作系统)中,大模型经常需要调用工具与外界交互
(例如:查询天气、控制硬件调光、查询皮肤档案、派发深度调研长任务)。

如果让主循环(ReactLoop)直接面对数十个具体的 Tool 对象,会导致严重的代码耦合和系统不稳定:
1. [模型注意力分散与工具越权]:给大模型暴露 50 个工具,模型很容易选错工具,甚至越权调用后台长任务。
   ToolRegistry 引入了[动态暴露与可用性管理(ToolExposureState / ToolAvailabilityState)],
   支持按当前场景(主交互 vs 深度调研子代理)动态剪裁工具清单。
2. [并发读写冲突与竞态条件(Race Condition)]:
   大模型一次可能并行输出 3~4 个工具调用(ToolCall)。
   - 如果是多个“只读工具”(如查天气、查肤况、读档案),完全可以**高并发并行执行**,缩短总时延;
   - 但如果是“写工具”(如向护肤柜添加产品、修改用户长期人设),并发写会导致数据库脏写！
   ToolRegistry 内置了[工具并发读写门禁(_ToolConcurrencyGate)]:
   允许多个安全读操作并发执行,遇到写操作时强制独占排它锁,彻底杜绝数据竞态。
3. [全链路审计与生命周期钩子(Observability & Lifecycle Hooks)]:
   任何工具的执行都被 ToolExecutionRuntime 接管,统一记录开始/完成状态,持久化审计流水,
   并支持中断信号(Interrupt Event),当用户中途打断时能够安全取消未执行的工具。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from Mojing.context.types import ToolCall
from Mojing.harness.approval import ToolApprovalStore, ToolPermissionPolicy
from Mojing.harness.tool_gates import ToolLifecycle
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.catalog import ToolAvailabilityState, ToolCatalog, ToolExposureState
from Mojing.tools.execution_runtime import ToolExecutionRuntime
from Mojing.tools.interrupt import InterruptPolicy, interrupt_policy_for

if TYPE_CHECKING:
    from Mojing.runtime.services import RuntimeServices
    from Mojing.tools.invocation import ToolInvocationStore


class ToolRegistry:
    """ReactLoop 对话会话中所有可用工具的统一注册表与调度中枢。

    核心职责:
    1. Schema 导出(schemas):根据当前场景过滤并返回合规的工具定义,供 LLM 的 `tools` 入参使用。
    2. 安全分发执行(execute):负责并发门禁控制、权限校验、中断检测,并将 ToolCall 分发给具体工具。
    3. 循环耦合查询(needs_followup):告知 React 主循环某次工具执行后是否必须把结果灌回给模型生成下文。
    """

    def __init__(
        self,
        runtime_services: RuntimeServices | None = None,
        tool_lifecycle: ToolLifecycle | None = None,
        invocation_store: ToolInvocationStore | None = None,
        permission_policy: ToolPermissionPolicy | None = None,
        approval_store: ToolApprovalStore | None = None,
        *,
        tool_catalog: ToolCatalog | None = None,
        exposure_state: ToolExposureState | None = None,
        availability_state: ToolAvailabilityState | None = None,
        tool_cache: object | None = None,
    ) -> None:
        """初始化工具注册表实例。

        [参数详解与意义]:
        Args:
            runtime_services:
                [类型]RuntimeServices | None,后台长任务异步运行时服务。
                [用法]当工具是 DurableTool(需要往异步队列发任务,如图片分析、深度调研)时,
                通过该服务提交 TaskEnvelope。
            tool_lifecycle:
                [类型]ToolLifecycle | None,工具生命周期拦截器(前置/后置 Gate)。
                [用法]在工具真正执行前做参数二次校验或业务门禁判断(如未确认不可写入)。
            invocation_store:
                [类型]ToolInvocationStore | None,工具调用记录持久化存储。
                [用法]记录每次调用的输入参数、返回值、耗时、TraceId,用于线上全链路排障。
            permission_policy:
                [类型]ToolPermissionPolicy | None,敏感工具操作的权限鉴定策略。
            approval_store:
                [类型]ToolApprovalStore | None,人工审批流状态存储(高风险写操作时使用)。
            tool_catalog:
                [类型]ToolCatalog | None,底层工具实体目录容器,默认新建一个空的 ToolCatalog。
            exposure_state:
                [类型]ToolExposureState | None,工具动态暴露状态控制器(控制模型当前能看到哪些工具)。
            availability_state:
                [类型]ToolAvailabilityState | None,工具可用性策略控制器。
        """
        self._catalog = tool_catalog or ToolCatalog()
        self._exposure_state = exposure_state
        self._availability_state = availability_state or ToolAvailabilityState()

        # 封装工具的具体执行时、生命周期与持久化逻辑
        self._execution_runtime = ToolExecutionRuntime(
            runtime_services=runtime_services,
            tool_lifecycle=tool_lifecycle,
            invocation_store=invocation_store,
            permission_policy=permission_policy,
            approval_store=approval_store,
            tool_cache=tool_cache,
        )

        # 并发读写门禁:只读工具并发执行,写工具互斥排他
        self._concurrency_gate = _ToolConcurrencyGate()

    @property
    def tool_cache(self) -> object | None:
        """获取工具结果与写状态缓存器。"""
        return self._execution_runtime.tool_cache

    def set_tool_cache(self, tool_cache: object | None) -> None:
        """设置工具结果与写状态缓存器。"""
        self._execution_runtime.set_tool_cache(tool_cache)

    @property
    def catalog(self) -> ToolCatalog:
        """获取底层工具目录对象。"""
        return self._catalog

    @property
    def exposure_state(self) -> ToolExposureState | None:
        """获取当前配置的工具动态暴露状态。"""
        return self._exposure_state

    def set_exposure_state(self, exposure_state: ToolExposureState | None) -> None:
        """动态切换当前会话的工具暴露状态(例如进入特定子场景后收窄可见工具)。"""
        self._exposure_state = exposure_state

    @property
    def availability_state(self) -> ToolAvailabilityState:
        """获取当前工具可用性状态。"""
        return self._availability_state

    def set_availability_state(self, availability_state: ToolAvailabilityState) -> None:
        """设置工具可用性状态。"""
        self._availability_state = availability_state

    @property
    def runtime_services(self) -> RuntimeServices | None:
        """获取后台任务运行时服务引用。"""
        return self._execution_runtime.runtime_services

    def set_runtime_services(self, runtime_services: RuntimeServices | None) -> None:
        """动态配置后台任务运行时服务。"""
        self._execution_runtime.set_runtime_services(runtime_services)

    @property
    def tool_lifecycle(self) -> ToolLifecycle | None:
        """获取工具生命周期管理器。"""
        return self._execution_runtime.tool_lifecycle

    def set_tool_lifecycle(self, tool_lifecycle: ToolLifecycle | None) -> None:
        """动态配置工具生命周期拦截器。"""
        self._execution_runtime.set_tool_lifecycle(tool_lifecycle)

    @property
    def invocation_store(self) -> ToolInvocationStore | None:
        """获取工具调用历史存储器。"""
        return self._execution_runtime.invocation_store

    def set_invocation_store(
        self, invocation_store: ToolInvocationStore | None
    ) -> None:
        """动态配置工具调用历史存储器。"""
        self._execution_runtime.set_invocation_store(invocation_store)

    @property
    def permission_policy(self) -> ToolPermissionPolicy:
        """获取权限策略对象。"""
        return self._execution_runtime.permission_policy

    @property
    def approval_store(self) -> ToolApprovalStore:
        """获取人工审批流存储。"""
        return self._execution_runtime.approval_store

    @property
    def tool_names(self) -> list[str]:
        """获取已注册的所有工具名称列表。"""
        return self._catalog.tool_names

    @property
    def tools(self) -> list[Tool]:
        """返回已注册的所有 Tool 实例列表。

        [注意]:
        调用方可以遍历此列表为每个工具注入会话级上下文(如 tenant_key/session_key),
        但不应该破坏性修改工具内部的共享状态。
        """
        return self._catalog.tools

    # ------------------------------------------------------------------
    # 注册方法
    # ------------------------------------------------------------------

    def register(self, tool: Tool) -> None:
        """向注册表中添加一个工具实例。

        [异常]:
        若同名工具已存在,则抛出 ValueError,防止同名工具覆盖引发逻辑混乱。
        """
        self._catalog.register(tool)

    # ------------------------------------------------------------------
    # Schema 导出(供大模型理解)
    # ------------------------------------------------------------------

    def schemas(
        self, exposure: ToolExposureState | Iterable[str] | None = None
    ) -> list[dict]:
        """[核心方法]:导出当前对模型可见的工具 JSON Schema 定义列表。

        ======================================================================
        [业务场景与设计好处]:
        导出的 Schema 列表会直接塞入大模型 API 请求的 `tools=[...]` 参数中。
        通过 `exposure` 过滤机制,我们可以实现:
        - 主 Agent 只暴露查肤质、调灯光、查柜子等交互工具;
        - 把昂贵的后台长任务(生图、深度调研)隐藏掉,防止大模型注意力分散或误触越权调用。
        """
        return self._catalog.schemas_for(self.visible_tool_names(exposure))

    def eligible_tool_names(self) -> list[str]:
        """返回当前运行时泳道允许分发执行的所有工具名称列表(包括当前轮次可见和按需延迟调用的工具)。"""
        return self._availability_state.eligible_tool_names(self._catalog)

    def visible_tool_names(
        self, exposure: ToolExposureState | Iterable[str] | None = None
    ) -> list[str]:
        """根据当前的暴露策略,精准计算出本轮允许下发给大模型的可见工具名称子集。"""
        effective = exposure if exposure is not None else self._exposure_state
        eligible = set(self.eligible_tool_names())
        # 若未配置暴露限制,默认所有可用工具均可见
        if effective is None:
            return [name for name in self.tool_names if name in eligible]
        # 若传入了结构化的 ToolExposureState,按其内部逻辑过滤
        if isinstance(effective, ToolExposureState):
            return [
                name
                for name in effective.visible_tool_names(self._catalog)
                if name in eligible
            ]
        # 若传入的是白名单名称列表,取交集过滤
        allowed = set(str(name).strip() for name in effective if str(name).strip())
        return [
            name for name in self.tool_names if name in allowed and name in eligible
        ]

    # ------------------------------------------------------------------
    # 工具分发与安全执行
    # ------------------------------------------------------------------

    async def execute(
        self,
        call: ToolCall,
        interrupt_event: asyncio.Event | None = None,
        *,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolResult:
        """[核心方法]:将大模型的 ToolCall 分发给对应的目标工具,并返回执行结果。

        ======================================================================
        [执行流程与工程保障]:
        1. 合法性检查:判断该工具是否在当前泳道的可用列表中。
        2. 并发安全性判断:通过 `tool.concurrency_safe_for(...)` 判断本次调用是“安全只读”还是“独占写入”。
        3. 申请并发门禁:
           - 读操作:允许多个读工具并发并行执行;
           - 写操作:排队等待所有读操作完成后,独占执行,执行完毕后释放锁。
        4. 异常安全降级:若工具名未知或执行失败,**绝不粗暴抛出异常崩溃主进程**,
           而是包装为一个 `ToolResult(ok=False, content="...")` 返回给 React 主循环,
           让大模型能看到错误提示,并进行自我修正(Self-Correction)。
        """
        eligible_names = self.eligible_tool_names()
        # 校验工具是否在允许派发的白名单内
        tool = (
            self._catalog.get(call.name) if call.name in set(eligible_names) else None
        )
        is_safe = False
        if tool is not None:
            try:
                # 检查本次参数组合是否为并发安全(默认纯读工具为 True,写工具为 False)
                is_safe = bool(tool.concurrency_safe_for(dict(call.arguments or {})))
            except Exception:
                is_safe = False

        # 进入并发门禁控制块
        async with self._concurrency_gate.hold(is_safe):
            return await self._execution_runtime.invoke(
                call,
                tool,
                eligible_names,
                interrupt_event=interrupt_event,
                runtime_context=runtime_context,
            )

    # ------------------------------------------------------------------
    # 循环耦合查询
    # ------------------------------------------------------------------

    def needs_followup(self, call: ToolCall) -> bool:
        """查询某次工具调用执行后,是否需要触发下一轮大模型生成(循环耦合判断)。

        [业务场景]:
        - 大多数工具(如查天气、查肤况)执行后,必须将结果反馈给模型生成最终回答,返回 True;
        - 某些纯动作或单向确认型工具,可能不需要再次触发大模型推理,返回 False,提前终结 ReAct 循环节约 Token。
        - 遇未知工具默认返回 True(安全原则:把错误消息反馈给模型解释给用户)。
        """
        tool = (
            self._catalog.get(call.name)
            if call.name in set(self.eligible_tool_names())
            else None
        )
        return tool.needs_followup if tool is not None else True

    def interrupt_policy(self, call: ToolCall) -> InterruptPolicy:
        """查询当用户中途打断(Barge-in)时,当前正在运行的工具应采取何种中断行为。"""
        tool = (
            self._catalog.get(call.name)
            if call.name in set(self.eligible_tool_names())
            else None
        )
        return interrupt_policy_for(tool)


class _ToolConcurrencyGate:
    """工具并发读写门禁(Read-Write Lock 模式变体)。

    ==========================================================================
    [设计意义与并发安全]:
    在大模型支持 Parallel Function Calling 时,模型单轮可能并发返回 3~4 个工具调用。
    - 如果全是读工具(如查用户、查天气):`is_safe=True`,门禁允许多个协程同时并行(加速 3~4 倍);
    - 如果有写工具(如向数据库添加护肤品柜):`is_safe=False`,写工具会排队等待所有活动读协程结束,
      然后独占运行;在写工具运行期间,后续的所有新读工具必须挂起等待。
    """

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active_safe = 0  # 当前正在并发执行的只读工具数量
        self._unsafe_active = False  # 当前是否有互斥写工具正在执行
        self._waiting_unsafe = (
            0  # 正在排队等待写锁的写工具数量(优先照顾写工具,防止写饥饿)
        )

    @asynccontextmanager
    async def hold(self, is_safe: bool):
        """异步上下文管理器:进入前获取锁,退出后自动归还锁并唤醒等待者。

        【并发安全与异常防护】:
        1. 跟踪 acquired 状态，仅在真正成功获取到锁后才在 finally 中递减计数，
           彻底消除协程在 wait_for 期间遭遇取消导致 _active_safe 沦为负数的死锁硬伤；
        2. 写等待计数 _waiting_unsafe 无论成功还是取消均在 finally 中平衡释放并唤醒，杜绝写饥饿阻塞。
        """
        acquired = False
        if is_safe:
            # 申请读锁:当前不能有写工具在运行,且不能有写工具在排队(避免写饥饿)
            async with self._condition:
                await self._condition.wait_for(
                    lambda: not self._unsafe_active and self._waiting_unsafe == 0
                )
                self._active_safe += 1
                acquired = True
        else:
            # 申请写锁:必须等待当前没有写工具在跑,且所有正在跑的读工具全部归零
            async with self._condition:
                self._waiting_unsafe += 1
                try:
                    await self._condition.wait_for(
                        lambda: not self._unsafe_active and self._active_safe == 0
                    )
                    self._unsafe_active = True
                    acquired = True
                finally:
                    self._waiting_unsafe -= 1
                    if not acquired:
                        self._condition.notify_all()

        try:
            yield  # 成功拿到锁,交出控制权给业务工具执行
        finally:
            if acquired:
                # 释放锁并广播唤醒所有等待协程
                async with self._condition:
                    if is_safe:
                        self._active_safe = max(0, self._active_safe - 1)
                    else:
                        self._unsafe_active = False
                    self._condition.notify_all()
