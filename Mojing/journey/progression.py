"""用户护肤旅程阶段跃迁编排与活跃会话热更新服务。

在魔镜 AI 系统的多智能体协同运行期间，后台异步任务(如肌肤日记生成任务)
完成后需要通知主系统更新用户的当前阶段。
本服务不仅负责持久化推进用户的旅程阶段，更核心的是能够无缝热更新当前在线会话中的
提示词覆盖配置(Overlay)，使得用户在下一轮对话中立即体验到与成长阶段相符的个性化人设，
无需用户重新登录或重建会话。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.journey.rules import record_journey_event


@dataclass(frozen=True, slots=True)
class JourneyProgressionResult:
    """用户旅程跃迁操作执行结果的不可变数据载体。

    字段说明:
        tenant_key: 租户唯一标识。
        event: 触发本轮检查的业务事件名称。
        stage_before: 跃迁前的旅程阶段名称。
        stage_after: 跃迁后的旅程阶段名称。
        overlay_swapped: 本次更新中成功完成提示词覆盖层热替换的活跃会话数量。
    """

    tenant_key: str
    event: str
    stage_before: str
    stage_after: str
    overlay_swapped: int = 0

    @property
    def promoted(self) -> bool:
        """只读计算属性: 判断本轮事件是否导致用户旅程阶段发生了实质性升级。"""
        return self.stage_before != self.stage_after


class JourneyProgressionService:
    """用户旅程状态流转服务: 负责事件记录、持久化升级与活跃会话提示词动态同步。"""

    def __init__(
        self,
        *,
        tenant_state_repo: Any,
        sessions: Any | None = None,
    ) -> None:
        """初始化旅程编排服务。

        入参说明:
            tenant_state_repo: 租户状态仓库，负责读取与更新用户旅程元数据。
            sessions: 会话注册管理器实例，可选；若提供则在阶段变更时自动热替换活跃会话的提示词。
        """
        self._tenant_state_repo = tenant_state_repo
        self._sessions = sessions

    async def record_skin_diary_generated(self, tenant_key: str) -> JourneyProgressionResult | None:
        """记录肌肤日记成功生成事件的高层语义包装方法。

        入参说明:
            tenant_key: 目标用户的租户标识。

        返回值:
            跃迁结果对象；如果租户参数为空则返回 None。
        """
        return await self.record_event(tenant_key, "skin_diary_generated")

    async def record_event(self, tenant_key: str, event: str) -> JourneyProgressionResult | None:
        """核心流转入口: 记录任意里程碑事件，计算阶段跃迁并按需触发会话提示词热替换。

        入参说明:
            tenant_key: 目标用户的租户标识，不能为空。
            event: 业务事件名称，不能为空。

        返回值:
            包含前后阶段与热更新数量的 JourneyProgressionResult 对象；输入非法时安全返回 None。

        真实线上场景考虑:
            异步执行器生成日记后通过本方法上报，若阶段发生跃迁且用户当前正在聊天界面，
            后台通过 session 管理器原子切换提示词模板，保证用户获得即时平滑的进阶反馈。
        """
        tenant_key = str(tenant_key or "").strip()
        event = str(event or "").strip()
        if not tenant_key or not event:
            return None

        stage_before, stage_after = await record_journey_event(
            self._tenant_state_repo,
            tenant_key,
            event,
        )
        overlay_swapped = 0
        if stage_after != stage_before and self._sessions is not None:
            overlay_swapped = await self._sessions.swap_tenant_overlay(tenant_key, stage_after)
            logger.info(
                "journey progressed: tenant={} event={} {} -> {} overlay_swapped={}",
                tenant_key,
                event,
                stage_before,
                stage_after,
                overlay_swapped,
            )
        else:
            logger.info(
                "journey event recorded: tenant={} event={} stage={}",
                tenant_key,
                event,
                stage_after,
            )
        return JourneyProgressionResult(
            tenant_key=tenant_key,
            event=event,
            stage_before=stage_before,
            stage_after=stage_after,
            overlay_swapped=overlay_swapped,
        )
