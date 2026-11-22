"""
【AgentSession 租户与会话级操作门面 (Tenant/Session-Scoped Operation Facade)】

================================================================================
【设计职责与门面模式 (Facade Pattern)】
在实际 Web 应用开发中(如 FastAPI / Flask / gRPC 服务),业务请求总是带着
`tenant_id`(机构 ID) 与 `session_id`(当前聊天窗口 ID) 到达后端。

`AgentSession` 是应用层研发接触最频繁的核心对象:
1. 封装了租户与会话键的强隔离校验,业务层无需在每个函数反复传递这两个参数;
2. 统一管理前台用户消息提交 (`submit_user_message`);
3. 统一管理后台系统级主动唤醒 (`submit_system_activation`);
4. 统一处理人机协同 (Human-in-the-Loop) 工具执行审批与驳回 (`approve_tool_call` / `deny_tool_call`);
5. 支持同步等待执行完毕(`drain=True`)与异步入队即返回(`drain=False`)双模无缝切换。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from Mojing.runtime.session_ingress_protocol import (
    SessionIngressItem,
    SessionIngressReceipt,
)
from Mojing.runtime.session_turn_result import (
    SessionTurnResult,
    SessionTurnResultStatus,
)
from Mojing.runtime.system_activation import SystemActivationRequest

if TYPE_CHECKING:
    from Mojing.runtime.sdk.definition import AgentDefinition
    from Mojing.runtime.sdk.runtime import AgentRuntime


class AgentSession:
    """绑定了特定租户(tenant_key)与特定会话(session_key)的智能体操作句柄。"""

    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        definition: AgentDefinition,
        tenant_key: str,
        session_key: str,
    ) -> None:
        """初始化会话句柄并校验隔离键非空。"""
        self._runtime = runtime
        self._definition = definition
        self.tenant_key = str(tenant_key or "").strip()
        self.session_key = str(session_key or "").strip()
        if not self.tenant_key:
            raise ValueError("tenant_key is required")
        if not self.session_key:
            raise ValueError("session_key is required")

    @property
    def agent_name(self) -> str:
        """获取当前绑定的智能体角色名称。"""
        return self._definition.name

    async def approve_tool_call(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
    ) -> bool:
        """【人机协同 (Human-in-the-Loop)】批准放行一个被挂起的高危工具调用。

        【参数】:
            approval_id (str): 待审批的工单 ID。
            decided_by (str | None): 审批人标识(如管理员工号、用户 ID)。

        【业务场景】:
            大模型申请执行高危转账、批量删除用户资产或控制硬件激光发射时被策略拦截,
            用户或管理员在前端点击"确认执行"后调用本方法放行。
        """
        store = self._runtime.stores.tool_approval_store
        if store is None:
            raise RuntimeError("tool approval store is not configured")
        return await store.approve(
            approval_id,
            decided_by=decided_by,
            agent_name=self.agent_name,
            tenant_key=self.tenant_key,
            session_key=self.session_key,
        )

    async def deny_tool_call(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
    ) -> bool:
        """【人机协同】驳回拒绝一个高危工具调用。驳回后模型会收到拒绝反馈并重新规划。"""
        store = self._runtime.stores.tool_approval_store
        if store is None:
            raise RuntimeError("tool approval store is not configured")
        return await store.deny(
            approval_id,
            decided_by=decided_by,
            agent_name=self.agent_name,
            tenant_key=self.tenant_key,
            session_key=self.session_key,
        )

    async def submit_user_message(
        self,
        content: str,
        *,
        source: str = "sdk",
        payload_json: dict | None = None,
        drain: bool = True,
    ) -> SessionTurnResult | SessionIngressReceipt:
        """向当前会话提交一条人类用户的新输入消息。

        【执行模式 (drain 参数)】:
        1. `drain=True` (默认同步模式):
           - 将消息推入 IngressQueue 排队防抖;
           - 立即调用 `scheduler.drain()` 驱动 ReactLoop 开始本轮思考与工具调用,直到整轮对话完结;
           - 直接返回包含模型最终回复与状态的 `SessionTurnResult`。
        2. `drain=False` (纯异步解耦模式):
           - 仅将消息存入排队队列,不就地等待执行;
           - 立即返回回执单 `SessionIngressReceipt`,实际执行交由后台 Worker 异步拉取消费。

        【参数】:
            content (str): 用户输入的自然语言文本。
            source (str): 请求来源标识(默认为 "sdk")。
            payload_json (dict | None): 携带的结构化业务负载(如图片 URL、渠道元数据)。
            drain (bool): 是否立即同步排空执行完毕。
        """
        item = SessionIngressItem.user_message(
            session_key=self.session_key,
            tenant_key=self.tenant_key,
            content=content,
            source=source,
            payload_json={
                "agent": self.agent_name,
                **dict(payload_json or {}),
            },
        )
        # 入队排队
        queued = await self._runtime.ingress_queue.enqueue(item)
        if not drain or self._runtime.scheduler is None:
            return await self._receipt_for_ingress(queued)
        # 同步驱动主调度器排空会话
        await self._runtime.scheduler.drain(self.session_key)
        return await self._result_for_ingress(queued)

    async def submit_system_activation(
        self,
        request: SystemActivationRequest,
        *,
        drain: bool = True,
    ) -> SessionTurnResult | SessionIngressReceipt:
        """向当前会话派发一个系统级主动唤醒事件 (System Activation)。

        【业务场景】:
        例如定时早报推送、IoT 硬件设备状态异常报警、或者异步测肤任务完成的主动回呼。
        """
        payload = request.to_payload()
        payload.setdefault("agent", self.agent_name)
        item = SessionIngressItem.system_activation(
            session_key=request.session_key,
            tenant_key=request.tenant_key,
            payload_json=payload,
            source=request.source_type,
            priority=request.priority,
            delivery_policy=request.delivery_policy,
            preempt_policy=request.preempt_policy,
            dedupe_key=request.dedupe_key,
            expires_at_ms=request.expires_at_ms,
            summary=request.summary,
        )
        queued = await self._runtime.ingress_queue.enqueue(item)
        if not drain or self._runtime.scheduler is None:
            return await self._receipt_for_ingress(queued)
        await self._runtime.scheduler.drain(request.session_key)
        return await self._result_for_ingress(queued)

    async def _receipt_for_ingress(
        self, item: SessionIngressItem
    ) -> SessionIngressReceipt:
        """获取入队排队回执凭证。"""
        stored = await self._runtime.ingress_queue.store.get(item.ingress_id)
        return SessionIngressReceipt.from_item(stored or item)

    async def _result_for_ingress(self, item: SessionIngressItem) -> SessionTurnResult:
        """获取本轮执行完结后的最终结果实体。"""
        result_store = self._runtime.stores.session_turn_result_store
        if result_store is not None:
            result = await result_store.get(item.ingress_id)
            if result is not None:
                return result
        stored = await self._runtime.ingress_queue.store.get(item.ingress_id)
        status = stored.status if stored is not None else item.status
        error = stored.error if stored is not None else item.error
        return SessionTurnResult(
            ingress_id=item.ingress_id,
            status=_turn_result_status(status),
            error=error,
        )


def _turn_result_status(status: str) -> SessionTurnResultStatus:
    """对轮次执行终态字符串做安全类型转换。"""
    if status in {"delivered", "dropped", "superseded", "expired", "failed"}:
        return status  # type: ignore[return-value]
    return "failed"
