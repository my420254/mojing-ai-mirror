"""Ticket 08 TDD: 工具合并砍半、MCP 去套娃、Skill 抽屉按需解锁与 HITL 确认门禁。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from Mojing.tools.catalog import ToolExposureState
from Mojing.tools.registry import ToolRegistry


def test_g_tool_01_manage_reminder_consolidates_3_cron_tools() -> None:
    from Mojing.tools.cron_tools import ManageReminderTool

    cron_repo = SimpleNamespace(
        add_job=AsyncMock(return_value="job-1"),
        list_by_tenant=AsyncMock(
            return_value=[
                {
                    "job_id": "job-1",
                    "task": "涂防晒",
                    "schedule_expr": "0 8 * * *",
                    "job_type": "cron",
                    "enabled": True,
                }
            ]
        ),
        remove_job=AsyncMock(return_value=True),
    )
    tool = ManageReminderTool(cron_repo)
    assert tool.name == "manage_reminder"
    assert tool.should_defer is True

    res_list = asyncio.run(
        tool.execute(action="list", tenant_key="00000000-0000-0000-0000-000000000001")
    )
    assert res_list.ok is True
    assert "涂防晒" in res_list.content


def test_g_tool_01_check_runtime_status_supports_skincare_cabinet() -> None:
    from Mojing.tools.runtime_status import CheckRuntimeStatusTool

    repo = SimpleNamespace(list_recent=AsyncMock(return_value=[]))
    tool = CheckRuntimeStatusTool(runtime_task_repo=repo)
    assert tool.validate_params({"target": "skincare_cabinet"}) == []


def test_g_hitl_01_mutate_skincare_cabinet_delete_requires_confirmation() -> None:
    from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool

    cab_repo = SimpleNamespace(
        get=AsyncMock(return_value={"id": "p1", "brand": "理肤泉", "product_name": "B5", "in_cabinet": 1}),
        soft_delete=AsyncMock(return_value=True),
    )
    tool = MutateSkincareCabinetTool(cabinet_repo=cab_repo)
    assert tool.name == "mutate_skincare_cabinet"
    assert tool.should_defer is True

    res = asyncio.run(
        tool.execute(
            action="delete",
            product_id="p1",
            tenant_key="00000000-0000-0000-0000-000000000001",
            session_key="main:test",
        )
    )
    payload = json.loads(res.content)
    assert payload.get("status") == "awaiting_user_confirmation"
    assert payload.get("action") == "need_confirmation"
    cab_repo.soft_delete.assert_not_awaited()


def test_g_tool_01_resident_tools_le_6_and_skill_unlocks_deferred_tools() -> None:
    from Mojing.context.assembler import estimate_text_tokens
    from Mojing.tools.builtin.skill import LoadSkillTool, SKILL_UNLOCK_TOOLS
    from Mojing.tools.cron_tools import ManageReminderTool
    from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool
    from Mojing.tools.runtime_status import CheckRuntimeStatusTool
    from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
    from Mojing.tools.skincare_cabinet import ListSkincareCabinetTool, MutateSkincareCabinetTool
    from Mojing.tools.weather import QueryWeatherTool

    assert "skincare_cabinet" in SKILL_UNLOCK_TOOLS
    assert "mutate_skincare_cabinet" in SKILL_UNLOCK_TOOLS["skincare_cabinet"]

    exposure = ToolExposureState()
    reg = ToolRegistry(exposure_state=exposure)
    reg.register(RetrieveEvidenceTool(llm=None, memory=None, image_repo=None))
    reg.register(SearchSkincareKnowledgeTool(db=None))
    reg.register(QueryWeatherTool())
    reg.register(ListSkincareCabinetTool(cabinet_repo=SimpleNamespace()))
    reg.register(LoadSkillTool())
    reg.register(CheckRuntimeStatusTool(runtime_task_repo=SimpleNamespace()))
    reg.register(MutateSkincareCabinetTool(cabinet_repo=SimpleNamespace()))
    reg.register(ManageReminderTool(cron_repo=SimpleNamespace()))

    visible = reg.visible_tool_names()
    assert len(visible) <= 6, f"expected <= 6 resident tools, got {visible}"
    schemas_json = json.dumps(reg.schemas(), ensure_ascii=False)
    schema_tokens = estimate_text_tokens(schemas_json)
    assert schema_tokens <= 2500, f"expected <= 2500 schema tokens, got {schema_tokens}"

    # Unlocking via skill exposes mutate_skincare_cabinet
    exposure.expose(*SKILL_UNLOCK_TOOLS["skincare_cabinet"])
    assert "mutate_skincare_cabinet" in reg.visible_tool_names()


def test_six_legacy_cabinet_wrapper_classes_are_deleted_and_not_importable() -> None:
    import Mojing.tools.skincare_cabinet as cab_mod
    import Mojing.tools.skincare_cabinet_mutations as mut_mod
    import Mojing.tools.skincare_cabinet_schemas as sch_mod

    deleted_tool_classes = (
        "ResearchSkincareProductTool",
        "ConfirmSkincareCabinetRecordTool",
        "DeleteSkincareCabinetProductTool",
        "ReplaceSkincareCabinetProductTool",
        "LookupSkincareCabinetProductStatusTool",
        "ListSkincareCabinetProductsTool",
    )
    deleted_arg_schemas = (
        "ResearchSkincareProductArgs",
        "ConfirmSkincareCabinetRecordArgs",
        "DeleteSkincareCabinetProductArgs",
        "ReplaceSkincareCabinetProductArgs",
        "LookupSkincareCabinetProductStatusArgs",
        "ListSkincareCabinetProductsArgs",
    )
    for cls_name in deleted_tool_classes:
        assert not hasattr(cab_mod, cls_name), f"{cls_name} must be deleted from skincare_cabinet"
        assert not hasattr(mut_mod, cls_name), f"{cls_name} must be deleted from skincare_cabinet_mutations"
    for schema_name in deleted_arg_schemas:
        assert not hasattr(sch_mod, schema_name), f"{schema_name} must be deleted from skincare_cabinet_schemas"
    assert "confirm_skincare_cabinet_record" not in sch_mod._list_products_focus("researched_not_recorded", 1)
