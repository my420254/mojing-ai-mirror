from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
async def test_research_skincare_product_ignores_consumed_selfie_and_picks_unconsumed_session_image() -> None:
    from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool

    image_repo = MagicMock()
    image_repo.get_latest = AsyncMock(return_value="https://cdn.example.com/selfie.jpg")
    image_repo.get_latest_unconsumed_for_session = AsyncMock(return_value=None)
    submitted_envs: list[object] = []

    async def _submit(env):
        submitted_envs.append(env)
        return "q-1"

    tool = MutateSkincareCabinetTool(
        cabinet_repo=MagicMock(),
        image_repo=image_repo,
        runtime_services=MagicMock(submit_task=_submit),
    )
    res_no_img = await tool.execute(
        action="research_and_add",
        brand="理肤泉",
        product_name="新B5多效修复霜",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        media=None,
    )
    assert res_no_img.ok is True
    assert submitted_envs[0].payload["imageUrl"] == ""
    image_repo.get_latest.assert_not_called()
    image_repo.get_latest_unconsumed_for_session.assert_awaited_once()

    image_repo.get_latest_unconsumed_for_session = AsyncMock(
        return_value="data:image/jpeg;base64,/9j/4AAQ"
    )
    res_with_unconsumed = await tool.execute(
        action="research_and_add",
        brand="理肤泉",
        product_name="新B5多效修复霜",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        media=None,
    )
    assert res_with_unconsumed.ok is True
    assert submitted_envs[1].payload["imageUrl"] == "data:image/jpeg;base64,/9j/4AAQ"
