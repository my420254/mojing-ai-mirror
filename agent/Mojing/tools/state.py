"""
【ToolStateStore 工具可用性与暴露状态管理 (Tool State Management)】

================================================================================
【设计职责与两层状态机模型】
在复杂对话治理中,工具的可见性受控于两个正交维度:
1. `ToolAvailabilityPolicy`(静态/策略级可用性):
   - 基于会话上下文判断某类工具是否有资格使用(如根据当前用户的付费套餐、权限角色封禁或开启工具)。
   - 产出物为 `ToolAvailabilityState`。
2. `ToolExposureState`(会话动态暴露状态):
   - 大模型在上一轮通过 `tool_search` 搜索并加载了工具 B,这一状态需要在会话的多轮间持久化保留!
   - `ToolStateStore` 负责在多轮对话之间保存并还原 `ToolExposureState`,
     确保用户下一轮继续使用该工具时无需重新搜索一遍!
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from Mojing.tools.base import Tool
from Mojing.tools.catalog import ToolAvailabilityState, ToolExposureState

if TYPE_CHECKING:
    from Mojing.runtime.sdk.assembler import AgentTurnContext


class ToolAvailabilityPolicy(Protocol):
    """单轮工具可用性决议策略协议契约。"""

    async def resolve(
        self,
        turn_context: AgentTurnContext,
        tools: Sequence[Tool],
    ) -> ToolAvailabilityState:
        """评估并返回针对本轮会话的工具可用性状态快照。"""
        ...


@dataclass(slots=True)
class DefaultToolAvailabilityPolicy:
    """默认的静态工具可用性策略: 除显式指定的静态黑名单外,其余工具均具备使用资格。"""

    disabled_tools: set[str]

    def __init__(self, disabled_tools: set[str] | None = None) -> None:
        self.disabled_tools = set(disabled_tools or set())

    async def resolve(
        self,
        turn_context: AgentTurnContext,
        tools: Sequence[Tool],
    ) -> ToolAvailabilityState:
        del turn_context, tools
        return ToolAvailabilityState(disabled_tools=set(self.disabled_tools))


class ToolStateStore(Protocol):
    """会话级工具曝光状态的持久化存储协议契约 (Storage Protocol Contract)。"""

    async def load_exposure(
        self,
        *,
        tenant_key: str,
        session_key: str,
        agent_name: str,
    ) -> ToolExposureState | None:
        """读取指定会话下已固化的工具暴露状态。"""
        ...

    async def save_exposure(
        self,
        *,
        tenant_key: str,
        session_key: str,
        agent_name: str,
        state: ToolExposureState,
    ) -> None:
        """持久化保存会话的最新工具暴露状态。"""
        ...


class InMemoryToolStateStore:
    """基于进程内内存字典的工具状态存储实现 (In-Memory Store)。

    【适用场景】:
    本地单元测试与免运维轻量开发环境。使用 `asyncio.Lock()` 确保协程安全。
    """

    def __init__(self) -> None:
        # 内存映射: {(tenant_key, session_key, agent_name): ToolExposureState}
        self._states: dict[tuple[str, str, str], ToolExposureState] = {}
        self._lock = asyncio.Lock()

    async def load_exposure(
        self,
        *,
        tenant_key: str,
        session_key: str,
        agent_name: str,
    ) -> ToolExposureState | None:
        """加载状态并返回深克隆对象,防止调用方直接篡改缓存。"""
        key = _state_key(tenant_key, session_key, agent_name)
        async with self._lock:
            state = self._states.get(key)
            return _clone_exposure(state) if state is not None else None

    async def save_exposure(
        self,
        *,
        tenant_key: str,
        session_key: str,
        agent_name: str,
        state: ToolExposureState,
    ) -> None:
        """克隆状态后存入内存字典。"""
        key = _state_key(tenant_key, session_key, agent_name)
        async with self._lock:
            self._states[key] = _clone_exposure(state)


def _state_key(
    tenant_key: str, session_key: str, agent_name: str
) -> tuple[str, str, str]:
    """生成状态存储的三元唯一组合键。"""
    return (
        str(tenant_key or "").strip(),
        str(session_key or "").strip(),
        str(agent_name or "").strip(),
    )


def _clone_exposure(state: ToolExposureState) -> ToolExposureState:
    """对工具暴露状态进行无状态独立克隆。"""
    return ToolExposureState(
        exposed_tools=set(state.exposed_tools),
        discovered_tools=set(state.discovered_tools),
        version=state.version,
    )
