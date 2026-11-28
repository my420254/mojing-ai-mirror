"""Task 5 TDD tests: USER.md volatile fact TTL, realtime location masking, and GPS coordinate guard."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from Mojing.context.providers import DocumentContextProvider, DocumentContextSpec
from Mojing.context.types import ContextBuildContext
from Mojing.memory.user_doc import update_user_section
from Mojing.tools.remember import RememberTool


SAMPLE_USER_MD = """# User Profile

## Identity
- 称呼：小阳
- 所在城市：大连
- 近期出差：深圳 [source_turn=m-10 expires_at=2026-11-10]
- 本周在杭州 [source_turn=m-15 expires_at=2026-11-25]

## Skin
- 肤质：混合偏干
- 急性泛红：前天刷酸刺痛 [source_turn=m-12 expires_at=2026-11-15T12:00:00Z]
- 近期长痘：下巴一颗闭口 [source_turn=m-18 expires_at=2026-11-26T00:00:00Z]
"""


def test_filter_expired_user_memory_drops_expired_and_masks_city_when_realtime_location_present():
    from Mojing.context.providers import filter_expired_user_memory

    now = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)

    # Ticket 06: 零位置记忆污染，即使没有实时定位也始终屏蔽历史城市行
    filtered_no_gps = filter_expired_user_memory(SAMPLE_USER_MD, now=now, has_realtime_location=False)
    assert "称呼：小阳" in filtered_no_gps
    assert "所在城市：大连" not in filtered_no_gps
    assert "本周在杭州" in filtered_no_gps
    assert "下巴一颗闭口" in filtered_no_gps
    assert "近期出差：深圳" not in filtered_no_gps
    assert "前天刷酸刺痛" not in filtered_no_gps

    # With realtime location: historical city line is masked so it never conflicts with GPS
    filtered_with_gps = filter_expired_user_memory(SAMPLE_USER_MD, now=now, has_realtime_location=True)
    assert "所在城市：大连" not in filtered_with_gps
    assert "称呼：小阳" in filtered_with_gps
    assert "肤质：混合偏干" in filtered_with_gps
    assert "下巴一颗闭口" in filtered_with_gps


@pytest.mark.asyncio
async def test_document_context_provider_filters_user_md_on_read():
    doc_repo = AsyncMock()
    doc_repo.get.return_value = SAMPLE_USER_MD

    provider = DocumentContextProvider(
        document_repo=doc_repo,
        specs=[DocumentContextSpec(doc_name="USER.md", formatter=lambda text: f"[PROFILE]\n{text}")],
    )
    ctx = ContextBuildContext(
        tenant_key="u-ttl",
        session_key="main:u-ttl",
        query="今天天气怎么样",
        metadata={"authorized_location": {"city": "沈阳", "latitude": 41.6772, "longitude": 123.4631}},
    )
    sections = await provider.collect_dynamic_context(ctx)
    assert len(sections) == 1
    rendered = sections[0].content
    assert "所在城市：大连" not in rendered
    assert "近期出差：深圳" not in rendered
    assert "前天刷酸刺痛" not in rendered
    assert "肤质：混合偏干" in rendered


@pytest.mark.asyncio
async def test_user_doc_and_remember_tool_reject_raw_gps_and_sync_ttl_facts():
    from unittest.mock import MagicMock, patch

    doc_repo = AsyncMock()
    doc_repo.get.return_value = "# User Profile\n\n## Identity\n- 称呼：小阳\n\n## Skin\n- 肤质：混干\n"

    # Raw GPS coordinates MUST be rejected fail-closed by user_doc
    with pytest.raises(ValueError, match="GPS"):
        update_user_section(
            doc_repo.get.return_value,
            "identity",
            "- 称呼：小阳\n- 位置：41.67718,123.4631",
        )

    # Valid volatile fact with TTL tag MUST be accepted
    updated = update_user_section(
        doc_repo.get.return_value,
        "skin",
        "- 肤质：混干\n- 熬夜泛红 [source_turn=m-99 expires_at=2026-11-26]",
    )
    assert "熬夜泛红" in updated

    # RememberTool deterministically syncs L1 USER.md when storing allergy/skin fact
    fake_outcome = MagicMock(status="stored", key="allergen:alcohol", superseded_keys=())
    with patch("Mojing.tools.remember.MemoryKeeper") as keeper_cls:
        keeper_cls.return_value.store_fact = AsyncMock(return_value=fake_outcome)
        tool = RememberTool(db=MagicMock(), document_repo=doc_repo)
        res = await tool.execute(
            topic="allergen:alcohol",
            content="对高浓度酒精过敏",
            memory_type="allergy",
            importance=5,
            tenant_key="u-1",
        )
    assert res.ok is True
    doc_repo.set.assert_awaited_once()
    written_md = doc_repo.set.call_args.args[2]
    assert "对高浓度酒精过敏" in written_md
