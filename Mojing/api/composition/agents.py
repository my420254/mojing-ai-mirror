"""Mojing 主从 Agent 与工具注册表(ToolRegistry)依赖装配模块。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.agent.main.main_agent import MainAgent
from Mojing.api.composition.infrastructure import InfrastructureBundle
from Mojing.config import (
    make_device_command_timeout_s,
    make_device_command_url,
    make_device_status_timeout_s,
    make_device_status_url,
)
from Mojing.journey.stages import (
    JOURNEY_STAGE_EXPLORE,
    JOURNEY_STAGE_MATURE,
    JOURNEY_STAGE_NOVICE,
    VALID_JOURNEY_STAGE_SET,
)
from Mojing.storage.memory_repo import AgentMemory
from Mojing.subagent.deep_report import DeepReportSubagent
from Mojing.subagent.skin_diary import SkinDiarySubagent
from Mojing.tools.builtin.skill import LoadSkillTool, UnloadSkillTool
from Mojing.tools.cron_tools import (
    CronListTool,
    CronRemoveTool,
    CronScheduleTool,
)
from Mojing.tools.deep_research import DeepResearchTool
from Mojing.tools.device_command import DeviceCommandTool
from Mojing.tools.device_status import DeviceStatusTool
from Mojing.tools.image_tools import AnalyzeImageTool
from Mojing.tools.remember import RememberTool
from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool
from Mojing.tools.runtime_status import CheckRuntimeStatusTool
from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
from Mojing.tools.skin_diary_generation import GenerateSkinDiaryTool
from Mojing.tools.skincare_cabinet import (
    ConfirmSkincareCabinetRecordTool,
    DeleteSkincareCabinetProductTool,
    ListSkincareCabinetProductsTool,
    LookupSkincareCabinetProductStatusTool,
    ReplaceSkincareCabinetProductTool,
    ResearchSkincareProductTool,
)
from Mojing.tools.weather import QueryWeatherTool


@dataclass(slots=True)
class AgentBundle:
    main_agent: MainAgent
    skin_diary_subagent: SkinDiarySubagent
    deep_report_subagent: DeepReportSubagent
    subagents: list[Any]


def build_agents(infra: InfrastructureBundle) -> AgentBundle:
    skin_diary_subagent = SkinDiarySubagent(
        db=infra.db,
        document_repo=infra.document_repo,
        llm=infra.llm,
        hook_llm=infra.hook_llm,
        obligation_repo=infra.obligation_repo,
        session_repo=infra.session_repo,
        llm_cache_repo=infra.llm_cache_repo,
        image_repo=infra.image_repo,
        runtime_task_repo=infra.runtime_task_repo,
        skincare_cabinet_repo=infra.skincare_cabinet_service,
        weather_service=infra.weather_service,
        skin_diary_service=infra.skin_diary_service,
        skin_profile_repo=infra.skin_profile_service,
    )
    deep_report_subagent = DeepReportSubagent(
        db=infra.db,
        document_repo=infra.document_repo,
        llm=infra.llm,
        hook_llm=infra.hook_llm,
        obligation_repo=infra.obligation_repo,
        session_repo=infra.session_repo,
        llm_cache_repo=infra.llm_cache_repo,
        runtime_task_repo=infra.runtime_task_repo,
        image_repo=infra.image_repo,
        skin_profile_repo=infra.skin_profile_service,
        deep_research_service=infra.deep_research_service,
    )

    all_stages = VALID_JOURNEY_STAGE_SET
    novice_only = frozenset({JOURNEY_STAGE_NOVICE})
    explore_and_above = frozenset({JOURNEY_STAGE_EXPLORE, JOURNEY_STAGE_MATURE})

    def runtime_status_tool(
        *, include_deep_report: bool, include_skin_diary: bool
    ) -> CheckRuntimeStatusTool:
        return CheckRuntimeStatusTool(
            runtime_task_repo=infra.runtime_task_repo,
            image_repo=infra.image_repo,
            include_deep_report=include_deep_report,
            include_skin_diary=include_skin_diary,
        )

    device_command_url = make_device_command_url()
    device_command_timeout_s = make_device_command_timeout_s()
    device_status_url = make_device_status_url()
    device_status_timeout_s = make_device_status_timeout_s()
    mcp_hub = getattr(infra, "mcp_hub", None)
    main_agent = MainAgent(
        db=infra.db,
        document_repo=infra.document_repo,
        image_repo=infra.image_repo,
        base_registry=infra.registry,
        runtime_task_repo=infra.runtime_task_repo,
        action_usage_repo=infra.action_usage_repo,
        completion_event_repo=infra.completion_event_repo,
        skincare_cabinet_repo=infra.skincare_cabinet_service,
        skin_profile_repo=infra.skin_profile_service,
        tenant_state_repo=infra.tenant_state_repo,
        tool_invocation_store=infra.tool_invocation_repo,
        redis_client=infra.redis_client,
        weather_service=infra.weather_service,
        tool_factories=[
            lambda tenant_key: RetrieveEvidenceTool(
                llm=getattr(infra, "mini_llm", None) or getattr(infra, "lite_llm", None) or infra.llm,
                memory=AgentMemory(infra.db, tenant_key=tenant_key, source="main"),
                image_repo=infra.image_repo,
            ),
            lambda _: SearchSkincareKnowledgeTool(db=infra.db, mcp_hub=mcp_hub),
            lambda _: AnalyzeImageTool(
                image_repo=infra.image_repo,
                runtime_task_repo=infra.runtime_task_repo,
            ),
            lambda _: LoadSkillTool(),
            lambda _: UnloadSkillTool(),
            lambda _: _with_quota(
                ResearchSkincareProductTool(
                    image_repo=infra.image_repo,
                    runtime_task_repo=infra.runtime_task_repo,
                ),
                infra,
            ),
            lambda _: ListSkincareCabinetProductsTool(
                cabinet_repo=infra.skincare_cabinet_service
            ),
            lambda _: LookupSkincareCabinetProductStatusTool(
                cabinet_repo=infra.skincare_cabinet_service,
                runtime_task_repo=infra.runtime_task_repo,
            ),
            lambda _: ConfirmSkincareCabinetRecordTool(
                cabinet_repo=infra.skincare_cabinet_service
            ),
            lambda _: DeleteSkincareCabinetProductTool(
                cabinet_repo=infra.skincare_cabinet_service,
                db=infra.db,
            ),
            lambda _: ReplaceSkincareCabinetProductTool(
                cabinet_repo=infra.skincare_cabinet_service,
                db=infra.db,
            ),
            lambda _: QueryWeatherTool(
                weather_service=infra.weather_service, mcp_hub=mcp_hub
            ),
            lambda _: RememberTool(db=infra.db),
            lambda _: CronScheduleTool(infra.cron_repo),
            lambda _: CronListTool(infra.cron_repo),
            lambda _: CronRemoveTool(infra.cron_repo),
        ],
        device_tool_factories=[
            lambda _: DeviceCommandTool(
                api_url=device_command_url,
                timeout_s=device_command_timeout_s,
                image_repo=infra.image_repo,
                action_usage_repo=infra.action_usage_repo,
                mcp_hub=getattr(infra, "device_mcp_hub", None),
            ),
            lambda _: DeviceStatusTool(
                api_url=device_status_url,
                timeout_s=device_status_timeout_s,
                mcp_hub=getattr(infra, "device_mcp_hub", None),
            ),
        ],
        staged_tool_factories=[
            (
                all_stages,
                lambda _: runtime_status_tool(
                    include_deep_report=True, include_skin_diary=True
                ),
            ),
            (
                all_stages,
                lambda _: GenerateSkinDiaryTool(
                    document_repo=infra.document_repo,
                    runtime_task_repo=infra.runtime_task_repo,
                    skin_profile_repo=infra.skin_profile_service,
                ),
            ),
            (
                all_stages,
                lambda _: DeepResearchTool(
                    document_repo=infra.document_repo,
                    image_repo=infra.image_repo,
                    runtime_task_repo=infra.runtime_task_repo,
                    skin_profile_repo=infra.skin_profile_service,
                ),
            ),
        ],
    )
    logger.info("MainAgent 就绪")

    return AgentBundle(
        main_agent=main_agent,
        skin_diary_subagent=skin_diary_subagent,
        deep_report_subagent=deep_report_subagent,
        subagents=[skin_diary_subagent, deep_report_subagent],
    )


def _with_quota(tool: Any, infra: Any) -> Any:
    from Mojing.infra.daily_quota_ledger import DailyQuotaService

    tool._quota_service = DailyQuotaService(
        redis_client=getattr(infra, "redis_client", None)
    )
    return tool


__all__ = ["AgentBundle", "build_agents"]
