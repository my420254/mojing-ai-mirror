import pytest

from Mojing.context.providers import AuthorizedLocationContextProvider
from simpleclaw.context.providers import ContextBuildContext


@pytest.mark.asyncio
async def test_existing_prompt_provider_renders_authorized_district_metadata() -> None:
    sections = await AuthorizedLocationContextProvider().collect_dynamic_context(
        ContextBuildContext(
            history=[],
            metadata={"authorized_location": {
                "province": "广东省",
                "city": "广州市",
                "district": "天河区",
            }},
        )
    )

    assert len(sections) == 1
    assert sections[0].source == "authorized_user_location"
    assert "广东省广州市天河区" in sections[0].content
    assert "location 参数" in sections[0].content
    assert "无需再次询问城市" in sections[0].content
