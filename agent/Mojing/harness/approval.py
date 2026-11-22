"""框架级工具权限判定与人工审批协议定义。"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from Mojing.harness.tool_gates import ToolInvocationContext
from Mojing.tools.base import compute_tool_call_fingerprint

ToolPermissionBehavior = Literal["allow", "ask", "deny"]
ToolApprovalStatus = Literal["pending", "approved", "denied", "consumed"]


@dataclass(frozen=True, slots=True)
class ToolPermissionDecision:
    """单次具体工具调用的框架级权限判定结果。"""

    behavior: ToolPermissionBehavior
    reason: str = ""

    @classmethod
    def allow(cls, reason: str = "") -> ToolPermissionDecision:
        return cls(behavior="allow", reason=reason)

    @classmethod
    def ask(cls, reason: str = "") -> ToolPermissionDecision:
        return cls(behavior="ask", reason=reason)

    @classmethod
    def deny(cls, reason: str = "") -> ToolPermissionDecision:
        return cls(behavior="deny", reason=reason)


class ToolPermissionPolicy(Protocol):
    """可插拔权限策略协议：业务应用可基于上下文扩展自定义准入判断。"""

    async def check(self, ctx: ToolInvocationContext) -> ToolPermissionDecision: ...


class ToolApprovalStore(Protocol):
    """待审批请求与一次性授权令牌的持久化存储边界协议。"""

    async def request(
        self,
        ctx: ToolInvocationContext,
        *,
        reason: str,
    ) -> ToolApprovalRequest: ...

    async def consume_approved(
        self,
        ctx: ToolInvocationContext,
    ) -> ToolApprovalRequest | None: ...

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
        agent_name: str | None = None,
        tenant_key: str | None = None,
        session_key: str | None = None,
    ) -> bool: ...

    async def deny(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
        agent_name: str | None = None,
        tenant_key: str | None = None,
        session_key: str | None = None,
    ) -> bool: ...


class MetadataToolPermissionPolicy:
    """最小化默认权限策略：使工具元数据中的 ``requires_approval`` 标记可直接生效。"""

    async def check(self, ctx: ToolInvocationContext) -> ToolPermissionDecision:
        if bool(getattr(ctx.tool, "requires_approval", False)):
            return ToolPermissionDecision.ask(
                f"Tool '{ctx.tool_name}' requires user approval before execution"
            )
        return ToolPermissionDecision.allow()


@dataclass(slots=True)
class ToolApprovalRequest:
    approval_id: str
    tool_name: str
    params: dict[str, Any]
    reason: str
    agent_name: str | None
    tenant_key: str | None
    session_key: str | None
    created_at: float
    status: ToolApprovalStatus = "pending"
    decided_by: str | None = None
    decided_at: float | None = None
    _fingerprint: str = ""

    def to_payload(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "tool": self.tool_name,
            "agent": self.agent_name,
            "arguments": dict(self.params),
            "reason": self.reason,
            "status": self.status,
        }


class InMemoryToolApprovalStore:
    """轻量级单进程内存审批存储，仅提供一次性授权语义。

    每次授权绑定“运行时通道 + 工具名 + 规范化参数”；若重试时参数发生变更，
    将视为全新请求并重新触发审批。生产环境可替换为基于数据库的持久化实现。
    """

    def __init__(self) -> None:
        self._requests: dict[str, ToolApprovalRequest] = {}
        self._by_fingerprint: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def request(
        self,
        ctx: ToolInvocationContext,
        *,
        reason: str,
    ) -> ToolApprovalRequest:
        fingerprint = _approval_fingerprint(ctx)
        async with self._lock:
            existing_id = self._by_fingerprint.get(fingerprint)
            existing = self._requests.get(existing_id or "")
            if existing is not None and existing.status in {"pending", "approved"}:
                return existing

            request = ToolApprovalRequest(
                approval_id=uuid.uuid4().hex,
                tool_name=ctx.tool_name,
                params=dict(ctx.params),
                reason=reason,
                agent_name=ctx.agent_name,
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                created_at=time.time(),
                _fingerprint=fingerprint,
            )
            self._requests[request.approval_id] = request
            self._by_fingerprint[fingerprint] = request.approval_id
            return request

    async def consume_approved(
        self,
        ctx: ToolInvocationContext,
    ) -> ToolApprovalRequest | None:
        fingerprint = _approval_fingerprint(ctx)
        async with self._lock:
            approval_id = self._by_fingerprint.get(fingerprint)
            request = self._requests.get(approval_id or "")
            if request is None or request.status != "approved":
                return None
            request.status = "consumed"
            self._by_fingerprint.pop(fingerprint, None)
            return request

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
        agent_name: str | None = None,
        tenant_key: str | None = None,
        session_key: str | None = None,
    ) -> bool:
        return await self._decide(
            approval_id,
            status="approved",
            decided_by=decided_by,
            agent_name=agent_name,
            tenant_key=tenant_key,
            session_key=session_key,
        )

    async def deny(
        self,
        approval_id: str,
        *,
        decided_by: str | None = None,
        agent_name: str | None = None,
        tenant_key: str | None = None,
        session_key: str | None = None,
    ) -> bool:
        return await self._decide(
            approval_id,
            status="denied",
            decided_by=decided_by,
            agent_name=agent_name,
            tenant_key=tenant_key,
            session_key=session_key,
        )

    async def get(self, approval_id: str) -> ToolApprovalRequest | None:
        async with self._lock:
            return self._requests.get(approval_id)

    async def _decide(
        self,
        approval_id: str,
        *,
        status: Literal["approved", "denied"],
        decided_by: str | None,
        agent_name: str | None,
        tenant_key: str | None,
        session_key: str | None,
    ) -> bool:
        async with self._lock:
            request = self._requests.get(str(approval_id or "").strip())
            if request is None or request.status != "pending":
                return False
            if (
                agent_name is not None
                and request.agent_name != str(agent_name or "").strip()
            ):
                return False
            if (
                tenant_key is not None
                and request.tenant_key != str(tenant_key or "").strip()
            ):
                return False
            if (
                session_key is not None
                and request.session_key != str(session_key or "").strip()
            ):
                return False
            request.status = status
            request.decided_by = decided_by
            request.decided_at = time.time()
            if status == "denied":
                self._by_fingerprint.pop(request._fingerprint, None)
            return True


def _approval_fingerprint(ctx: ToolInvocationContext) -> str:
    return compute_tool_call_fingerprint(
        ctx.tool_name,
        {
            "tenant_key": ctx.tenant_key,
            "session_key": ctx.session_key,
            "origin_session_key": ctx.origin_session_key,
            "agent_name": ctx.agent_name,
            "params": ctx.params,
        },
    )
