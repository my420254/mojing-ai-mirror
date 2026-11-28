"""单工具回合全链路 TTFT 系统性优化 TDD 与极限边界测试。

遵循 tdd 与 boundary-and-stress-testing 规范：
- 仅在公共接口边界 (VolcengineChatModel.astream / MojingSessionLoop.run / SkinVaultRetriever.search / _run_agent_loop) 断言真实行为；
- 覆盖并发竞态 (single-flight 去重)、多迭代状态突变 (load_skill 场景技能激活与收尾门禁)、超时诚实降级与连接隔离。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from Mojing.llm.messages import SystemMessage, UserMessage
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig


@pytest.mark.asyncio
async def test_volcengine_astream_miss_streams_without_blocking_and_dedupes_warmup() -> None:
    warmup_calls = 0
    stream_calls: list[dict[str, Any]] = []

    async def _fake_create(**kwargs: Any):
        nonlocal warmup_calls
        if kwargs.get("stream"):
            stream_calls.append(dict(kwargs))

            async def _gen():
                await asyncio.sleep(0.01)
                yield SimpleNamespace(type="response.output_text.delta", delta="你好")
                yield SimpleNamespace(
                    type="response.completed",
                    response=SimpleNamespace(
                        id="resp_stream_1",
                        usage=SimpleNamespace(
                            input_tokens=100,
                            output_tokens=2,
                            input_tokens_details=SimpleNamespace(cached_tokens=80),
                        ),
                    ),
                )

            return _gen()

        warmup_calls += 1
        await asyncio.sleep(0.40)
        return SimpleNamespace(id="resp_bg_warm_1")

    l2_store: dict[tuple[str, str], Any] = {}

    async def _get_prefix_cache(**kwargs: Any):
        return l2_store.get((kwargs["tenant_key"], kwargs["session_key"]))

    async def _upsert_prefix_cache(**kwargs: Any):
        l2_store[(kwargs["tenant_key"], kwargs["session_key"])] = SimpleNamespace(
            response_id=kwargs["response_id"],
            expire_at=kwargs["expire_at"],
        )

    repo = SimpleNamespace(
        get_prefix_cache=_get_prefix_cache,
        upsert_prefix_cache=_upsert_prefix_cache,
    )
    m1 = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-mini-260428",
            api_key="test-key",
            prefix_cache=True,
            prefix_cache_lane="agent_mini",
            thinking=False,
        ),
        cache_repo=repo,
    )
    m2 = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-mini-260428",
            api_key="test-key",
            prefix_cache=True,
            prefix_cache_lane="agent_mini",
            thinking=False,
        ),
    )
    # 跨进程/多 worker 亲和头必须确定性一致，避免 L2 命中的 response_id 落到冷节点触发秒级拉取
    assert m1._affinity == m2._affinity

    m1._client = SimpleNamespace(responses=SimpleNamespace(create=_fake_create))
    msgs = [
        SystemMessage(
            content="稳定前缀正文" * 30,
            additional_kwargs={
                "cache_scope": "stable_prefix",
                "lane": "main_agent",
                "tenant_key": "tenant_live_1",
                "session_key": "sess_live_1",
            },
        ),
        UserMessage(content="今天天气怎么样"),
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "query_weather",
                "description": "查天气",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    async def _consume_one() -> tuple[float, str]:
        t0 = time.perf_counter()
        first_ms = 0.0
        parts: list[str] = []
        async for ch in m1.astream(msgs, tools=tools):
            if ch.content:
                if not parts:
                    first_ms = (time.perf_counter() - t0) * 1000.0
                parts.append(str(ch.content))
        return first_ms, "".join(parts)

    # 4 并发同时遇前缀未命中：全部应走非阻塞冷流直出 (<200ms，远小于 400ms 同步建表耗时)，且后台预热仅触发 1 次
    concurrent_results = await asyncio.gather(*(_consume_one() for _ in range(4)))
    for ttft_ms, text in concurrent_results:
        assert text == "你好"
        assert ttft_ms < 200.0, f"Streaming hot path blocked on sync warmup: {ttft_ms:.1f}ms"

    await asyncio.sleep(0.45)
    assert warmup_calls == 1, f"Expected single-flight background warmup=1, got {warmup_calls}"

    # 第 5 次调用应命中刚建好的 L1 缓存并携带 reasoning={"effort": "minimal"}
    _, text_hit = await _consume_one()
    assert text_hit == "你好"
    assert stream_calls[-1].get("previous_response_id") == "resp_bg_warm_1"
    assert stream_calls[-1].get("reasoning") == {"effort": "minimal"}

    # 清空 L1 后，即使请求方 tenant_key 不同，也应能命中 L2 的 __mojing_stable_prompt__::__shared__ 共享记录
    m1._prefix_cache.clear()
    other_tenant_msgs = [
        SystemMessage(
            content="稳定前缀正文" * 30,
            additional_kwargs={
                "cache_scope": "stable_prefix",
                "lane": "main_agent",
                "tenant_key": "tenant_other_99",
                "session_key": "sess_other_99",
            },
        ),
        UserMessage(content="查进度"),
    ]
    async for _ in m1.astream(other_tenant_msgs, tools=tools):
        pass
    assert warmup_calls == 1
    assert stream_calls[-1].get("previous_response_id") == "resp_bg_warm_1"


@pytest.mark.asyncio
async def test_session_loop_reuses_turn_provider_snapshot_while_keeping_skill_and_closing_updates() -> None:
    from Mojing.context.assembler import ContextBuilder
    from Mojing.context.types import AttentionPacket, ContextSection
    from Mojing.llm.messages import AssistantMessageChunk
    from Mojing.runtime.session_loop import DoneEvent, MojingSessionLoop
    from Mojing.tools.base import Tool, ToolResult

    dyn_calls = 0
    att_calls = 0

    class _CountingDynProvider:
        async def collect_dynamic_context(self, ctx: Any) -> list[ContextSection]:
            nonlocal dyn_calls
            del ctx
            dyn_calls += 1
            await asyncio.sleep(0.05)
            return [ContextSection(content="【用户画像】干敏肌", source="user_profile")]

    class _CountingUntilChangedAttProvider:
        async def collect_attention(self, ctx: Any) -> list[AttentionPacket]:
            nonlocal att_calls
            del ctx
            att_calls += 1
            return [
                AttentionPacket(
                    content="【后台通知】今日肌肤日记刚刚生成完毕",
                    source="skin_diary_completion_state",
                    lifetime="until_changed",
                    priority=50,
                )
            ]

    builder = ContextBuilder(
        stable_sections=["你是魔镜护肤助手"],
        dynamic_context_providers=[_CountingDynProvider()],
        attention_providers=[_CountingUntilChangedAttProvider()],
    )

    class _LoadSkillMockTool(Tool):
        name = "load_skill"
        description = "load scene skill"

        async def execute(self, **kwargs: Any) -> ToolResult:
            del kwargs
            builder._active_scene_skills["skincare_cabinet"] = "【入柜剧本】必须先核对全称"
            return ToolResult(ok=True, content='{"ok": true, "loaded": "skincare_cabinet"}')

    seen_iter_messages: list[list[Any]] = []

    class _TwoStepLLM:
        def __init__(self) -> None:
            self.step = 0

        async def astream(self, messages: list[Any], **kwargs: Any):
            del kwargs
            self.step += 1
            seen_iter_messages.append(list(messages))
            if self.step == 1:
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {"id": "call_sk_1", "name": "load_skill", "args": "{}", "index": 0}
                    ],
                )
            else:
                yield AssistantMessageChunk(content="好的，请告诉我具体品牌和产品全称。")

    loop = MojingSessionLoop(
        llm=_TwoStepLLM(),
        context_builder=builder,
        tool_registry=SimpleNamespace(_tools={"load_skill": _LoadSkillMockTool()}),
        max_iterations=2,
    )

    done_reply = ""
    async for ev in loop.run("我想把新买的面霜加进护肤柜"):
        if isinstance(ev, DoneEvent):
            done_reply = ev.result

    assert done_reply == "好的，请告诉我具体品牌和产品全称。"
    assert dyn_calls == 1, f"Expected dynamic provider to run once per turn, got {dyn_calls}"
    assert att_calls == 1, f"Expected attention provider to run once per turn, got {att_calls}"

    iter1_joined = "\n".join(str(getattr(m, "content", "")) for m in seen_iter_messages[1])
    assert "【用户画像】干敏肌" in iter1_joined
    assert "【后台通知】今日肌肤日记刚刚生成完毕" in iter1_joined
    assert "【入柜剧本】必须先核对全称" in iter1_joined
    assert "【系统收尾指令】" in iter1_joined


@pytest.mark.asyncio
async def test_agent_memory_as_section_gathers_records_and_vector_search_concurrently() -> None:
    from Mojing.memory.base import MemoryItem
    from Mojing.storage.memory_repo import AgentMemory

    mem = object.__new__(AgentMemory)

    async def _slow_records():
        await asyncio.sleep(0.08)
        return [MemoryItem(key="allergy", content="酒精不耐受", description="对高浓度酒精泛红")]

    async def _slow_retrieve(**kwargs: Any):
        del kwargs
        await asyncio.sleep(0.08)
        return [MemoryItem(key="pref", content="偏好清爽乳液", description="讨厌厚重油膜感")]

    mem.list_exact_records = _slow_records  # type: ignore[method-assign]
    mem.retrieve = _slow_retrieve  # type: ignore[method-assign]

    t0 = time.perf_counter()
    sec = await mem.as_section(query="推荐乳液", top_k=5)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.13, f"as_section ran sequentially ({elapsed:.3f}s)"
    assert "酒精不耐受" in sec
    assert "讨厌厚重油膜感" in sec


def test_pre_expose_domain_tools_preserves_resident_hash_on_readonly_and_unlocks_reminder() -> None:
    from Mojing.agent.turn_orchestrator import _pre_expose_domain_tools_for_turn
    from Mojing.tools.builtin.skill import LoadSkillTool
    from Mojing.tools.catalog import ToolExposureState
    from Mojing.tools.cron_tools import ManageReminderTool
    from Mojing.tools.registry import ToolRegistry
    from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool
    from Mojing.tools.runtime_status import CheckRuntimeStatusTool
    from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeTool
    from Mojing.tools.skincare_cabinet import (
        ListSkincareCabinetTool,
        MutateSkincareCabinetTool,
    )
    from Mojing.tools.weather import QueryWeatherTool

    def _make_loop():
        exp = ToolExposureState()
        reg = ToolRegistry(exposure_state=exp)
        reg.register(RetrieveEvidenceTool(llm=None, memory=None, image_repo=None))
        reg.register(SearchSkincareKnowledgeTool(db=None))
        reg.register(QueryWeatherTool())
        reg.register(ListSkincareCabinetTool(cabinet_repo=SimpleNamespace()))
        reg.register(LoadSkillTool())
        reg.register(CheckRuntimeStatusTool(runtime_task_repo=SimpleNamespace()))
        reg.register(MutateSkincareCabinetTool(cabinet_repo=SimpleNamespace()))
        reg.register(ManageReminderTool(cron_repo=SimpleNamespace()))
        return SimpleNamespace(tool_registry=reg)

    # 1. 只读查柜问答严禁解锁写工具破坏常驻 6 工具前缀指纹
    l_read = _make_loop()
    baseline_vis = list(l_read.tool_registry.visible_tool_names())
    _pre_expose_domain_tools_for_turn("我护肤柜里现在都有什么护肤品？", None, l_read)
    _pre_expose_domain_tools_for_turn("化妆柜里的精华和面霜早晚怎么搭配？", None, l_read)
    assert list(l_read.tool_registry.visible_tool_names()) == baseline_vis

    # 2. 明确增删改入柜意图才解锁 mutate_skincare_cabinet
    l_mut = _make_loop()
    _pre_expose_domain_tools_for_turn("帮我把理肤泉B5从护肤柜删掉", None, l_mut)
    assert "mutate_skincare_cabinet" in l_mut.tool_registry.visible_tool_names()

    # 3. 定时提醒单轮意图直接解锁 manage_reminder，省去 load_skill 多一轮 LLM 往返
    l_rem = _make_loop()
    _pre_expose_domain_tools_for_turn("今晚十点提醒我敷面膜", None, l_rem)
    assert "manage_reminder" in l_rem.tool_registry.visible_tool_names()


@pytest.mark.asyncio
async def test_skinvault_retriever_bounds_slow_embedder_and_disables_proxy_trust_env(monkeypatch) -> None:
    from Mojing.rag import embedder
    from Mojing.rag.skinvault_retriever import SkinVaultRetriever

    embedder._HTTP_CLIENTS_BY_LOOP.clear()
    http_client = embedder._get_loop_http_client(2.0)
    assert getattr(http_client, "_trust_env", True) is False

    async def _stalled_embed(_q: str):
        await asyncio.sleep(2.0)
        return [0.1] * 1024

    monkeypatch.setattr(embedder, "aembed_query", _stalled_embed)

    class _FakeDB:
        async def fetch(self, _sql: str, *_params: Any):
            return [
                {
                    "doc_id": "azelaic-01",
                    "category": "ingredients",
                    "title": "壬二酸浓度与刺激性对照",
                    "content": "15%凝胶生物利用度高，20%乳膏初期刺痒发生率略高。",
                    "metadata_json": '{"ingredients": ["壬二酸"], "risk": "low"}',
                    "pregnancy_risk": False,
                    "vec_score": 0.0,
                }
            ]

    t0 = time.perf_counter()
    chunks = await SkinVaultRetriever(_FakeDB()).search("壬二酸15%和20%刺激性差异", top_k=3)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.55, f"SkinVaultRetriever stalled on slow embedder ({elapsed:.3f}s)"
    assert len(chunks) == 1
    assert chunks[0].doc_id == "azelaic-01"


@pytest.mark.asyncio
async def test_warmup_prefix_caches_bg_warms_both_surfaces_and_domain_bundles() -> None:
    from Mojing.api.server import _warmup_prefix_caches_bg
    from Mojing.tools.catalog import ToolExposureState
    from Mojing.tools.cron_tools import ManageReminderTool
    from Mojing.tools.registry import ToolRegistry
    from Mojing.tools.weather import QueryWeatherTool

    warmed_calls: list[tuple[str, int]] = []

    model = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-mini-260428",
            api_key="test-key",
            prefix_cache=True,
        )
    )

    async def _fake_ensure(**kwargs: Any):
        warmed_calls.append((kwargs["stable_prefix"][:8], len(kwargs.get("tools") or [])))
        return SimpleNamespace(response_id="resp_warm_ok")

    model._ensure_prefix_cache = _fake_ensure  # type: ignore[method-assign]
    model._http_client = None

    class _FakeMainAgent:
        async def make_context_builder(self, tenant_key: str, stage: str = "novice", capabilities: Any = None):
            del tenant_key, stage
            surf = getattr(capabilities, "prompt_surface", "app")
            return SimpleNamespace(
                _stable_sections=[f"SURF:{surf}:正文"],
                _skill_registry=None,
                _include_skill_index=False,
                _cache_lane="main_agent",
                _prefix_cache_tenant_key="__mojing_stable_prompt__",
                _prefix_cache_session_key="__shared__",
            )

        def make_tool_registry(self, tenant_key: str, stage: str = "novice", capabilities: Any = None):
            del tenant_key, stage, capabilities
            reg = ToolRegistry(exposure_state=ToolExposureState())
            reg.register(QueryWeatherTool())
            reg.register(ManageReminderTool(cron_repo=SimpleNamespace()))
            return reg

    container = SimpleNamespace(
        llm=None,
        lite_llm=None,
        mini_llm=model,
        hook_llm=None,
        main_agent=_FakeMainAgent(),
    )
    await _warmup_prefix_caches_bg(container)

    surfaces_seen = {p for p, _ in warmed_calls}
    tool_counts_seen = {n for _, n in warmed_calls}
    assert "SURF:app" in surfaces_seen
    assert "SURF:dev" in surfaces_seen
    # 常驻 1 工具 (query_weather) 与解锁 manage_reminder 后的 2 工具集均已预热
    assert {1, 2}.issubset(tool_counts_seen)


@pytest.mark.asyncio
async def test_volcengine_keepalive_300s_chat_lane_prewarm_and_45m_prefix_renewal(
    monkeypatch,
) -> None:
    from Mojing.api import server as server_mod

    m = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-mini-260428",
            api_key="test-key",
            prefix_cache=True,
        )
    )
    pool = getattr(m._http_client, "_transport", None)
    pool_obj = getattr(pool, "_pool", None)
    assert getattr(pool_obj, "_keepalive_expiry", None) == 300.0

    # force_refresh=True 在未过期的情况下也必须触发远端重建，确保 45min 续期真正刷新 TTL
    create_count = 0

    async def _fake_create(**_kwargs: Any):
        nonlocal create_count
        create_count += 1
        return SimpleNamespace(id=f"resp_renew_{create_count}")

    m._client = SimpleNamespace(responses=SimpleNamespace(create=_fake_create))
    e1 = await m._ensure_prefix_cache(
        lane="main_agent",
        tenant_key="__mojing_stable_prompt__",
        session_key="__shared__",
        stable_prefix="稳定前缀" * 20,
        tools=[],
    )
    assert e1 is not None and e1.response_id == "resp_renew_1"
    e_cached = await m._ensure_prefix_cache(
        lane="main_agent",
        tenant_key="__mojing_stable_prompt__",
        session_key="__shared__",
        stable_prefix="稳定前缀" * 20,
        tools=[],
    )
    assert e_cached is not None and e_cached.response_id == "resp_renew_1"
    assert create_count == 1

    e_renewed = await m._ensure_prefix_cache(
        lane="main_agent",
        tenant_key="__mojing_stable_prompt__",
        session_key="__shared__",
        stable_prefix="稳定前缀" * 20,
        tools=[],
        force_refresh=True,
    )
    assert e_renewed is not None and e_renewed.response_id == "resp_renew_2"
    assert create_count == 2

    # 验证后台周期续期循环：首轮 force_refresh=False，后续周期 force_refresh=True，取消时干净退出
    renewal_flags: list[bool] = []

    async def _fake_warmup(_container: Any, *, force_refresh: bool = False) -> None:
        renewal_flags.append(force_refresh)

    monkeypatch.setattr(server_mod, "_warmup_prefix_caches_bg", _fake_warmup)
    task = asyncio.create_task(
        server_mod._periodic_prefix_cache_renewal_loop(SimpleNamespace(), interval_s=0.02)
    )
    await asyncio.sleep(0.055)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(renewal_flags) >= 2
    assert renewal_flags[0] is False
    assert all(flag is True for flag in renewal_flags[1:])

    # 验证启动热路径预热：预创建 chat 通道模型、预热 TLS 池并初始化遥测
    monkeypatch.setenv("VOLCENGINE_API_KEY", "test-chat-key")
    warmed_models: list[Any] = []

    async def _fake_warm_tls(inst: Any) -> None:
        warmed_models.append(inst)

    monkeypatch.setattr(server_mod, "_warm_model_tls_pool", _fake_warm_tls)
    c = SimpleNamespace(llm=m, lite_llm=None, mini_llm=None, hook_llm=None)
    await server_mod._prewarm_hot_chat_components(c, warmup_router=False)
    assert getattr(c, "_langgraph_mini_chat_model", None) is not None
    assert c._langgraph_mini_chat_model in warmed_models
    assert m in warmed_models


@pytest.mark.asyncio
async def test_warmup_prefix_caches_bg_warms_app_device_enabled_variants() -> None:
    from Mojing.api.server import _warmup_prefix_caches_bg
    from Mojing.tools.catalog import ToolExposureState
    from Mojing.tools.registry import ToolRegistry
    from Mojing.tools.weather import QueryWeatherTool

    seen_caps: list[tuple[str, bool, int]] = []
    model = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-mini-260428",
            api_key="test-key",
            prefix_cache=True,
        )
    )

    async def _fake_ensure(**kwargs: Any):
        return SimpleNamespace(response_id=f"resp_{len(kwargs.get('tools') or [])}")

    model._ensure_prefix_cache = _fake_ensure  # type: ignore[method-assign]
    model._http_client = None

    class _FakeDeviceTool:
        name = "device_photo_capture"
        description = "device capture"
        read_only = False
        parameters = {"type": "object", "properties": {}}

        def to_openai_schema(self):
            return {
                "type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
            }

    class _FakeMainAgent:
        async def make_context_builder(self, tenant_key: str, stage: str = "novice", capabilities: Any = None):
            del tenant_key, stage
            surf = getattr(capabilities, "prompt_surface", "app")
            return SimpleNamespace(
                _stable_sections=[f"SURF:{surf}:正文"],
                _skill_registry=None,
                _include_skill_index=False,
                _cache_lane="main_agent",
                _prefix_cache_tenant_key="__mojing_stable_prompt__",
                _prefix_cache_session_key="__shared__",
            )

        def make_tool_registry(self, tenant_key: str, stage: str = "novice", capabilities: Any = None):
            del tenant_key, stage
            reg = ToolRegistry(exposure_state=ToolExposureState())
            reg.register(QueryWeatherTool())
            if getattr(capabilities, "device_enabled", False):
                reg.register(_FakeDeviceTool())  # type: ignore[arg-type]
            seen_caps.append(
                (
                    str(getattr(capabilities, "prompt_surface", "app")),
                    bool(getattr(capabilities, "device_enabled", False)),
                    len(list(reg.visible_tool_names())),
                )
            )
            return reg

    container = SimpleNamespace(
        llm=None,
        lite_llm=None,
        mini_llm=model,
        hook_llm=None,
        main_agent=_FakeMainAgent(),
    )
    await _warmup_prefix_caches_bg(container)

    assert ("app", False, 1) in seen_caps
    assert ("app", True, 2) in seen_caps


@pytest.mark.asyncio
async def test_weather_context_provider_injects_cached_today_tomorrow_and_skips_http_on_miss() -> None:
    import json
    from datetime import datetime
    from Mojing.context.providers import WeatherContextProvider
    from Mojing.context.types import ContextBuildContext

    today = datetime.now().strftime("%Y-%m-%d")
    store = {
        f"mojing:weather_data:v1:{today}:today:skincare:北京": json.dumps(
            {"ok": True, "user_visible_summary": "北京当前霾，6℃，今日最高13℃最低4℃。"},
            ensure_ascii=False,
        ),
        f"mojing:weather_data:v1:{today}:tomorrow:skincare:北京": json.dumps(
            {"ok": True, "user_visible_summary": "北京明天预计晴转多云，最高10℃最低-1℃。"},
            ensure_ascii=False,
        ),
    }

    class _FakeRedis:
        async def mget(self, keys: list[str]):
            return [store.get(k) for k in keys]

    prov = WeatherContextProvider(redis_client=_FakeRedis())
    ctx = ContextBuildContext(
        tenant_key="u1",
        session_key="s1",
        query="今天天气如何",
        metadata={"authorized_location": {"city": "北京市"}},
    )
    sections = await prov.collect_dynamic_context(ctx)
    assert len(sections) == 1
    txt = sections[0].content
    assert "北京当前霾，6℃" in txt
    assert "北京明天预计晴转多云" in txt
    assert "无需再调用 query_weather" in txt

    # 冷缓存 miss 时立即返回空列表，严禁同步阻塞外网 HTTP
    cold_ctx = ContextBuildContext(
        tenant_key="u1",
        session_key="s1",
        query="今天天气如何",
        metadata={"authorized_location": {"city": "三亚"}},
    )
    assert await prov.collect_dynamic_context(cold_ctx) == []


@pytest.mark.asyncio
async def test_qweather_static_city_id_and_weather_provider_explicit_or_recent_city_1hop() -> None:
    import json
    from datetime import datetime
    from Mojing.context.providers import WeatherContextProvider, extract_weather_city_from_query
    from Mojing.context.types import ContextBuildContext
    from Mojing.services.weather import resolve_static_qweather_location_id

    # 1. Static QWeather Location ID lookup must resolve major cities in O(1) with 0 HTTP geo lookup
    assert resolve_static_qweather_location_id("北京") == ("101010100", "北京")
    assert resolve_static_qweather_location_id("沈阳市") == ("101070101", "沈阳")
    assert resolve_static_qweather_location_id("未知虚构小镇") is None

    # 2. Query city extraction handles explicit cities and rejects false-positive non-place words
    assert extract_weather_city_from_query("沈阳天气如何") == "沈阳"
    assert extract_weather_city_from_query("苏州市明天紫外线强吗") == "苏州"
    assert extract_weather_city_from_query("去超市要涂防晒吗") == ""
    assert extract_weather_city_from_query("今天天气如何") == ""

    # 3. Cold explicit city ("沈阳天气如何") with weather_service pre-fetches into Redis & injects 1-hop context,
    #    and subsequent follow-up ("明天呢") without authorized_location reuses remembered last city from Redis!
    today = datetime.now().strftime("%Y-%m-%d")
    kv: dict[str, str] = {}
    service_calls: list[str] = []

    class _FakeRedis:
        async def mget(self, keys: list[str]):
            return [kv.get(k) for k in keys]

        async def get(self, key: str):
            return kv.get(key)

        async def set(self, key: str, value: str, ex: int | None = None):
            del ex
            kv[key] = value

    class _FakeWeatherSvc:
        async def query(self, *, location: str, focus: str = "skincare", time_scope: str = "today"):
            del time_scope
            service_calls.append(location)
            city = location.rstrip("市")
            t_payload = {"ok": True, "user_visible_summary": f"{city}今天晴，10℃，紫外线中等。"}
            m_payload = {"ok": True, "user_visible_summary": f"{city}明天多云，8℃，紫外线弱。"}
            kv[f"mojing:weather_data:v1:{today}:today:{focus}:{city.lower()}"] = json.dumps(t_payload, ensure_ascii=False)
            kv[f"mojing:weather_data:v1:{today}:tomorrow:{focus}:{city.lower()}"] = json.dumps(m_payload, ensure_ascii=False)
            return t_payload

    prov = WeatherContextProvider(redis_client=_FakeRedis(), weather_service=_FakeWeatherSvc())

    # Turn A: explicit city "沈阳天气如何" with NO authorized_location
    sec_a = await prov.collect_dynamic_context(
        ContextBuildContext(tenant_key="u-weather", session_key="s-weather", query="沈阳天气如何", metadata={})
    )
    assert len(sec_a) == 1
    assert "沈阳今天晴" in sec_a[0].content
    assert "沈阳明天多云" in sec_a[0].content
    assert service_calls == ["沈阳"]

    # Turn B: non-weather turn "你好" must NOT call weather_service
    sec_non = await prov.collect_dynamic_context(
        ContextBuildContext(tenant_key="u-weather", session_key="s-weather", query="你好", metadata={})
    )
    assert sec_non == []
    assert service_calls == ["沈阳"]

    # Turn C: follow-up "明天呢" with NO authorized_location reuses remembered city "沈阳" from Redis in 0 HTTP calls!
    sec_c = await prov.collect_dynamic_context(
        ContextBuildContext(tenant_key="u-weather", session_key="s-weather", query="明天呢", metadata={})
    )
    assert len(sec_c) == 1
    assert "沈阳明天多云" in sec_c[0].content
    assert service_calls == ["沈阳"]


@pytest.mark.asyncio
async def test_diary_and_report_tools_stay_unexposed_when_no_fresh_photo_today_and_compressor_caps_message_count() -> None:
    from Mojing.agent.turn_orchestrator import _pre_expose_domain_tools_for_turn
    from Mojing.context.compressor import ContextCompressor
    from Mojing.context.types import ToolCall
    from Mojing.llm.messages import AssistantMessage, ToolResultMessage, UserMessage
    from Mojing.tools.base import Tool, ToolResult
    from Mojing.tools.catalog import ToolAvailabilityState, ToolExposureState
    from Mojing.tools.registry import ToolRegistry

    class _DeferredAsyncTool(Tool):
        should_defer = True
        always_load = False

        def __init__(self, tool_name: str) -> None:
            self.name = tool_name
            self.description = tool_name
            self.parameters = {"type": "object", "properties": {}}

        async def execute(self, **_kw: Any) -> ToolResult:
            return ToolResult(content="ok", ok=True)

    def _make_reg() -> ToolRegistry:
        reg = ToolRegistry(
            exposure_state=ToolExposureState(),
            availability_state=ToolAvailabilityState(),
        )
        reg.register(_DeferredAsyncTool("generate_skin_diary"))
        reg.register(_DeferredAsyncTool("deep_research"))
        return reg

    # 1. When today has NO fresh photo (photo_ready_today=False), asking "我想做肌肤日记" or "生成深度报告"
    #    must NOT expose generate_skin_diary / deep_research (preventing 2-hop gate bounce).
    reg_no_photo = _make_reg()
    loop_no_photo = SimpleNamespace(tool_registry=reg_no_photo)
    _pre_expose_domain_tools_for_turn("我想做肌肤日记和深度报告", None, loop_no_photo, photo_ready_today=False)
    assert "generate_skin_diary" not in reg_no_photo.visible_tool_names()
    assert "deep_research" not in reg_no_photo.visible_tool_names()

    # 2. When today HAS a fresh photo (photo_ready_today=True), tools ARE exposed for 1-hop submission.
    reg_ready = _make_reg()
    loop_ready = SimpleNamespace(tool_registry=reg_ready)
    _pre_expose_domain_tools_for_turn("我想做肌肤日记", None, loop_ready, photo_ready_today=True)
    assert "generate_skin_diary" in reg_ready.visible_tool_names()

    # 3. ContextCompressor with max_messages=20 compresses a 40-message short-chat window down to <=20 messages
    #    while preserving ToolCall + ToolResultMessage pair integrity (no orphan ToolResultMessage at head).
    comp = ContextCompressor(
        llm=None,
        max_tokens=6000,
        target_tokens=1200,
        min_keep_tokens=400,
        keep_recent_messages=10,
        max_messages=20,
    )
    history: list[Any] = []
    for idx in range(12):
        history.append(UserMessage(content=f"第{idx}轮短问"))
        history.append(
            AssistantMessage(
                content="",
                tool_calls=[ToolCall(id=f"tc_{idx}", name="query_weather", arguments={"location": "沈阳"})],
            )
        )
        history.append(ToolResultMessage(tool_call_id=f"tc_{idx}", name="query_weather", content='{"ok":true}'))
        history.append(AssistantMessage(content=f"第{idx}轮短答"))
    assert len(history) == 48
    res = await comp.compress_window(history, tenant_key="u-comp", session_key="s-comp")
    assert res.changed is True
    assert len(res.current) <= 20
    assert not isinstance(res.current[0], ToolResultMessage)

    # 4. Yesterday's image_analysis task must NOT emit skin_diary handoff facts today (which would trigger load_skill 2-hop)
    from datetime import UTC, datetime, timedelta
    from Mojing.context.runtime_tasks.skin_diary import SkinDiaryHandoffRuntimeTaskAttentionProvider
    from Mojing.context.types import ContextBuildContext

    yest_utc = datetime.now(UTC) - timedelta(days=1, hours=2)

    class _YesterdayImgTaskRepo:
        async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
            del tenant_key
            if task_type == "image_analysis":
                return {"task_id": "ia_yest", "status": "succeeded", "created_at": yest_utc, "completed_at": yest_utc}
            return None

    class _DummyUsageRepo:
        async def get_counts(self, **_kw: Any):
            return {"submitted_count": 1}

    handoff_prov = SkinDiaryHandoffRuntimeTaskAttentionProvider(
        runtime_task_repo=_YesterdayImgTaskRepo(),
        action_usage_repo=_DummyUsageRepo(),
        emission_state={},
    )
    pkts = await handoff_prov.collect_attention(
        ContextBuildContext(tenant_key="u-yest", session_key="s-new-today", query="我想做肌肤日记", metadata={})
    )
    assert pkts == []







