"""Product nickname resolution, memory ranking, and tool-gate checks."""

from __future__ import annotations

import pytest
from simpleclaw.memory.base import MemoryItem

from Mojing.evidence.retrievers import TextMemoryRetriever
from Mojing.product_resolver import Product, ProductResolver
from Mojing.storage.memory_repo import rank_memory_items


# ============================================================================
# Product nickname resolution
# ============================================================================

def test_product_resolver_alias_coref_and_abstain():
    catalog = [
        Product("p01", "雅诗兰黛", "特润修护肌活精华露", ("小棕瓶", "第七代小棕瓶")),
        Product("p16", "资生堂", "新艳阳夏臻效水动力防晒乳", ("蓝胖子", "蓝胖子防晒")),
        Product("p28", "珀莱雅", "赋能鲜颜淡纹紧致精华液", ("红宝石精华", "A醇精华")),
    ]
    resolver = ProductResolver(catalog)

    # Colloquial nickname -> canonical product_id
    r1 = resolver.resolve("我柜子里那个蓝胖子防晒开封多久了？")
    assert not r1.abstained
    assert r1.top_product is not None
    assert r1.top_product.id == "p16"

    # Multi-turn pronoun coreference -> canonical product_id
    r2 = resolver.resolve(
        "那它孕妇能用吗？",
        history=["我昨晚涂了珀莱雅红宝石精华"],
    )
    assert not r2.abstained
    assert r2.top_product is not None
    assert r2.top_product.id == "p28"

    # Out-of-catalog brand -> Abstain
    r3 = resolver.resolve("帮我查一下大宝SOD蜜在不在柜子里")
    assert r3.abstained
    assert r3.top_product is None


# ============================================================================
# 4. Upgraded Memory Ranking & Fast Hybrid TextMemoryRetriever Verification
# ============================================================================

@pytest.mark.asyncio
async def test_rank_memory_items_and_fast_text_memory_retriever():
    items = [
        MemoryItem(key="weather_chat", description="闲聊天气", content="今天上海一直在下雨"),
        MemoryItem(key="retinol_plan", description="晚间A醇建立耐受约定", content="约定每周二、周四晚间使用珀莱雅红宝石精华，涂抹前先用B5面霜打底"),
        MemoryItem(key="sunscreen_pref", description="防晒偏好", content="用户喜欢摇摇乐质地、成膜快的通勤防晒"),
    ]
    ranked = rank_memory_items("我们之前约定周几晚上用红宝石A醇来着？", items, top_k=2)
    assert ranked[0].key == "retinol_plan"

    class DummyMemory:
        async def retrieve(self, query: str = "", top_k: int = 20):
            return rank_memory_items(query, items, top_k=top_k)

    class NeverCalledLLM:
        async def stream_with_retry(self, *_, **__):
            raise AssertionError("LLM should not be called when fast_hybrid_only=True")
            yield  # pragma: no cover

    retriever = TextMemoryRetriever(
        llm=NeverCalledLLM(),  # type: ignore[arg-type]
        memory=DummyMemory(),  # type: ignore[arg-type]
        fast_hybrid_only=True,
    )
    retriever.set_context(query="之前约定周几用红宝石精华？", should_prefetch=True)
    recalled = await retriever.retrieve()
    assert "retinol_plan" in recalled
    assert "珀莱雅红宝石精华" in recalled


@pytest.mark.asyncio
async def test_simpleclaw_turn_duplicate_tool_call_gate_and_chinese_tool_search():
    import json
    from Mojing.harness.tool_gates import TurnDuplicateToolCallGate
    from simpleclaw.core.messages import ToolCall
    from simpleclaw.harness.lifecycle import ToolLifecycle
    from simpleclaw.tools.base import Tool, ToolResult
    from simpleclaw.tools.builtin.tool_search import ToolSearchTool
    from simpleclaw.tools.catalog import ToolAvailabilityState, ToolCatalog, ToolExposureState
    from simpleclaw.tools.registry import ToolRegistry

    class _DummyCabinetTool(Tool):
        name = "confirm_skincare_cabinet_record"
        description = "将用户确认后的护肤品正式加入护肤柜库存表"
        parameters = {"type": "object", "properties": {"product_id": {"type": "string"}}}
        always_load = False
        should_defer = True
        search_hint = "护肤柜 入柜 收录 confirm cabinet"

        async def execute(self, **kwargs):
            return ToolResult(content='{"ok": true}')

    # 1. Verify TurnDuplicateToolCallGate inside simpleclaw ToolLifecycle + ToolRegistry
    gate = TurnDuplicateToolCallGate(duplicate_threshold=2, max_calls_per_turn=5)
    reg = ToolRegistry(tool_lifecycle=ToolLifecycle(before_tool_hooks=[gate]))
    reg.register(_DummyCabinetTool())

    r1 = await reg.execute(ToolCall(id="c1", name="confirm_skincare_cabinet_record", arguments={"product_id": "p01"}))
    assert json.loads(r1.content)["ok"] is True

    r2 = await reg.execute(ToolCall(id="c2", name="confirm_skincare_cabinet_record", arguments={"product_id": "p01"}))
    payload2 = json.loads(r2.content)
    assert payload2["action"] == "deduped"
    assert payload2["reason"] == "duplicate_tool_invocation_in_turn"

    # 2. Verify Chinese capability search in ToolSearchTool + ToolCatalog
    catalog = ToolCatalog([_DummyCabinetTool()])
    exposure = ToolExposureState()
    availability = ToolAvailabilityState()
    search_tool = ToolSearchTool(catalog=catalog, exposure_state=exposure, availability_state=availability)
    sr = await search_tool.execute(query="正式加入护肤柜收录")
    sr_payload = json.loads(sr.content)
    assert "confirm_skincare_cabinet_record" in sr_payload["discovered_tools"]
    assert exposure.is_visible("confirm_skincare_cabinet_record", catalog)

