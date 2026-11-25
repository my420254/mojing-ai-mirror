"""Ticket 06 TDD: 静默 IP 识城、私有 IP 拒猜与零位置记忆污染。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock


def test_g_loc_02_03_ip_geo_resolves_public_and_skips_private() -> None:
    from Mojing.services.ip_geo import resolve_ip_city_location

    # Private / loopback / invalid IPs must return None with zero network calls
    for bad_ip in ("127.0.0.1", "10.0.0.8", "192.168.1.10", "::1", "not-an-ip", ""):
        res = asyncio.run(resolve_ip_city_location(bad_ip))
        assert res is None, f"expected None for {bad_ip}, got {res}"

    # Public IP resolves city silently via geo lookup
    async def _fake_fetch(_ip: str) -> dict[str, str] | None:
        return {"province": "上海市", "city": "上海市"}

    res_pub = asyncio.run(
        resolve_ip_city_location("101.80.1.1", fetcher=_fake_fetch)
    )
    assert res_pub is not None
    assert res_pub["city"] == "上海市"
    assert res_pub["source"] == "ip_silent"


def test_g_loc_02_memory_keeper_forbids_location_city_and_coords() -> None:
    from Mojing.memory.keeper import MemoryKeeper

    fake_memory = MagicMock()
    fake_memory._tenant_key = "u-loc-1"
    fake_memory._source = "main"
    fake_memory.store = AsyncMock()
    fake_memory.retrieve = AsyncMock(return_value=[])
    keeper = MemoryKeeper(fake_memory, tenant_key="u-loc-1")

    for key, content in [
        ("所在城市", "用户目前在上海"),
        ("常住城市", "北京朝阳区"),
        ("user_location", "31.2304,121.4737"),
        ("skin_concern", "用户目前在杭州出差，所在城市是杭州"),
    ]:
        out = asyncio.run(
            keeper.store_fact(key=key, content=content, writer="memory_extract")
        )
        assert out.status == "rejected", f"expected rejected for ({key}, {content}), got {out}"
        assert out.reason == "location_memory_forbidden"
    fake_memory.store.assert_not_awaited()


def test_g_loc_02_context_always_strips_historical_city_lines() -> None:
    from Mojing.context.providers import filter_expired_user_memory

    md = (
        "# 皮肤百科首页\n"
        "- 肤质类型: 干敏肌\n"
        "- 所在城市: 上海市\n"
        "- 常住城市: 杭州市\n"
        "- 核心关注: 屏障修护\n"
    )
    cleaned = filter_expired_user_memory(
        md, has_realtime_location=False
    )
    assert "所在城市" not in cleaned
    assert "常住城市" not in cleaned
    assert "干敏肌" in cleaned
    assert "屏障修护" in cleaned
