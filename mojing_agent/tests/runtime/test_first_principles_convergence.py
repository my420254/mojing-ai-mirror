"""First-principles convergence TDD tests covering Tickets 1-4."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent.turn_orchestrator import (
    _build_safe_failure_copy,
    _is_unsuccessful_outcome,
    _run_agent_loop,
    verify_turn_factuality,
)
from Mojing.context.providers import SelfieAgeAttentionProvider
from Mojing.context.types import ContextBuildContext
from Mojing.delivery.backend.contract import build_backend_message_payload
from Mojing.delivery.cards import task_card
from Mojing.delivery.models import ProjectionRequest
from Mojing.runtime.session_loop import (
    DoneEvent,
    MojingSessionLoop,
    TextEvent,
    ToolResultEvent,
)
from Mojing.storage.image_repo import ImageRepository


# ---------------------------------------------------------------------------
# Ticket 1: Zombie tool names & ColdPath mutate_skincare_cabinet recognition
# ---------------------------------------------------------------------------


def test_active_prompts_and_providers_have_no_zombie_tool_names() -> None:
    targets = [
        ROOT / "Mojing/workspace/TOOL.md",
        ROOT / "Mojing/workspace/Agent.md",
        ROOT / "Mojing/workspace/device/Agent.md",
        ROOT / "Mojing/workspace/device/TOOL.md",
        ROOT / "Mojing/skills/skin_diary_scene/SKILL.md",
        ROOT / "Mojing/skills/skincare_cabinet/SKILL.md",
        ROOT / "Mojing/skills/deep_report_scene/SKILL.md",
        ROOT / "Mojing/context/providers.py",
        ROOT / "Mojing/context/runtime_tasks/skincare_cabinet.py",
        ROOT / "Mojing/context/runtime_tasks/obligations.py",
    ]
    zombie_names = (
        "skin_diary_chat",
        "notify_skin_diary_chat",
        "deep_report_chat",
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
        "research_skincare_product",
        "confirm_skincare_cabinet_record",
        "replace_skincare_cabinet_product",
        "delete_skincare_cabinet_product",
        "cron_schedule",
        "cron_list",
        "cron_remove",
    )
    offenders: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for z in zombie_names:
            if z in text:
                offenders.append(f"{path.relative_to(ROOT)}:{z}")
    assert not offenders, f"Found zombie tool references: {offenders}"


def test_tools_context_workspace_skills_have_zero_zombie_assistant_or_coldpath_copy() -> None:
    forbidden = (
        "notify_skin_diary_chat",
        "肌肤日记助手",
        "深度报告助手",
        "skin_diary_chat",
        "deep_report_chat",
        "ColdPath",
    )
    scan_dirs = (
        ROOT / "Mojing/tools",
        ROOT / "Mojing/context",
        ROOT / "Mojing/workspace",
        ROOT / "Mojing/skills",
    )
    offenders: list[str] = []
    for base in scan_dirs:
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".md"} or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for term in forbidden:
                if term in text:
                    offenders.append(f"{path.relative_to(ROOT)}:{term}")
    assert not offenders, f"Found zombie copy references: {offenders}"


@pytest.mark.asyncio
async def test_analyze_image_default_after_complete_none_creates_zero_obligations() -> None:
    from Mojing.tools.image_tools import AnalyzeImageTool

    obl_repo = SimpleNamespace(create_pending=AsyncMock())
    img_repo = SimpleNamespace(
        mark_queued=AsyncMock(),
        create_job=AsyncMock(return_value={"job_id": "j_silent", "image_id": "img_silent"}),
        find_latest_job=AsyncMock(return_value=None),
    )
    tool = AnalyzeImageTool(image_repo=img_repo, obligation_repo=obl_repo)
    env = await tool.prepare_task(
        tenant_key="u1",
        session_key="main:s1",
        media=["https://example.com/selfie.jpg"],
        query="",
    )
    await tool.on_task_submitted(env, "outbox-1")
    obl_repo.create_pending.assert_not_awaited()
    res = tool.durable_result(env, "outbox-1")
    assert "肌肤日记" not in res.content
    assert "深度" not in res.content

    env_explicit = await tool.prepare_task(
        tenant_key="u1",
        session_key="main:s1",
        media=["https://example.com/selfie.jpg"],
        query="测完帮我生成肌肤日记",
        after_complete="skin_diary",
    )
    await tool.on_task_submitted(env_explicit, "outbox-2")
    obl_repo.create_pending.assert_awaited_once()
    call_kw = obl_repo.create_pending.await_args.kwargs
    assert call_kw["action_type"] == "generate_skin_diary"
    assert call_kw["dependency_type"] == "image_analysis_succeeded"


# ---------------------------------------------------------------------------
# Ticket 2: image_repo.mark_succeeded signature & SelfieAgeAttentionProvider
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_image_repo_mark_succeeded_accepts_executor_call() -> None:
    import inspect

    sig = inspect.signature(ImageRepository.mark_succeeded)
    params = set(sig.parameters.keys())
    assert "profile_id" in params
    assert "summary" in params
    assert "result" not in params


@pytest.mark.asyncio
async def test_selfie_age_provider_uses_real_readiness_states() -> None:
    # 1. Running image_analysis -> warns NOT to call deep_research / generate_skin_diary
    readiness_running = SimpleNamespace(
        get_latest_status=AsyncMock(
            return_value=SimpleNamespace(
                phase="running",
                has_image=True,
                has_fresh_image_today=True,
                latest_job={"created_at": datetime.now(timezone.utc)},
                facts={"latest_profile_sync_status": ""},
            )
        )
    )
    provider = SelfieAgeAttentionProvider(
        image_repo=SimpleNamespace(get_latest_time=AsyncMock(return_value=datetime.now(timezone.utc))),
        image_analysis_readiness=readiness_running,
    )
    packets = await provider.collect_attention(
        ContextBuildContext(tenant_key="u1", query="做深度报告", metadata={})
    )
    assert packets
    text = packets[0].content
    assert "处理中" in text
    assert "skin_diary_chat" not in text
    assert "deep_report_chat" not in text
    assert "不要" in text or "请勿" in text

    # 2. Image just uploaded on this turn -> defers to analyze_image, does NOT claim ready
    packets_upload = await provider.collect_attention(
        ContextBuildContext(
            tenant_key="u1",
            query="做深度报告",
            metadata={"image_just_uploaded": True},
        )
    )
    if packets_upload:
        assert "直接调用" not in packets_upload[0].content

    # 3. Ready today -> allows generate_skin_diary / deep_research
    readiness_ready = SimpleNamespace(
        get_latest_status=AsyncMock(
            return_value=SimpleNamespace(
                phase="ready",
                has_image=True,
                has_fresh_image_today=True,
                latest_job={"created_at": datetime.now(timezone.utc)},
                facts={"latest_profile_sync_status": "synced"},
            )
        )
    )
    provider_ready = SelfieAgeAttentionProvider(
        image_repo=SimpleNamespace(get_latest_time=AsyncMock(return_value=datetime.now(timezone.utc))),
        image_analysis_readiness=readiness_ready,
    )
    packets_ready = await provider_ready.collect_attention(
        ContextBuildContext(tenant_key="u1", query="做深度报告", metadata={})
    )
    assert packets_ready
    assert "generate_skin_diary" in packets_ready[0].content
    assert "deep_research" in packets_ready[0].content

    # 4. No photo -> tells model no valid selfie today so it doesn't waste a turn hitting gate
    readiness_empty = SimpleNamespace(
        get_latest_status=AsyncMock(
            return_value=SimpleNamespace(
                phase="no_photo",
                has_image=False,
                has_fresh_image_today=False,
                latest_job=None,
                facts={},
            )
        )
    )
    provider_empty = SelfieAgeAttentionProvider(
        image_repo=SimpleNamespace(get_latest_time=AsyncMock(return_value=None)),
        image_analysis_readiness=readiness_empty,
    )
    packets_empty = await provider_empty.collect_attention(
        ContextBuildContext(tenant_key="u1", query="做深度报告", metadata={})
    )
    assert packets_empty
    assert "尚无" in packets_empty[0].content or "没有" in packets_empty[0].content


# ---------------------------------------------------------------------------
# Ticket 3: Deferred does not block streaming; factuality preserves future commitments
# ---------------------------------------------------------------------------


def test_deferred_is_not_treated_as_unsuccessful_outcome() -> None:
    assert (
        _is_unsuccessful_outcome(
            {"ok": True, "action": "deferred", "reason": "missing_image_analysis"}
        )
        is False
    )
    assert (
        _is_unsuccessful_outcome(
            {"ok": False, "action": "failed", "reason": "upstream_error"}
        )
        is True
    )


@pytest.mark.asyncio
async def test_run_agent_loop_streams_tokens_immediately_after_deferred_gate() -> None:
    emitted_before_done: list[str] = []
    done_called = False

    class _FakeLoop:
        llm = object()
        tool_registry = None
        messages: list[object] = []

        async def run(self, *_args, **_kwargs):
            yield ToolResultEvent(
                tool_name="generate_skin_diary",
                arguments={},
                result=json.dumps(
                    {
                        "ok": True,
                        "action": "deferred",
                        "reason": "missing_image_analysis",
                    },
                    ensure_ascii=False,
                ),
            )
            yield TextEvent(token="今天")
            yield TextEvent(token="还没有测肤照")
            assert len(emitted_before_done) == 2, (
                "Tokens after deferred gate must stream immediately before DoneEvent"
            )
            yield DoneEvent(result="今天还没有测肤照")

    reply_parts: list[str] = []

    async def _on_lane_token(tok: str) -> None:
        if not done_called:
            emitted_before_done.append(tok)
        reply_parts.append(tok)

    async def _flush() -> None:
        return None

    def _mark_done(_text: str) -> None:
        nonlocal done_called
        done_called = True

    turn_ctx = {
        "container": SimpleNamespace(llm=object()),
        "loop": _FakeLoop(),
        "on_lane_token": _on_lane_token,
        "flush_safety_gate": _flush,
        "mark_simple_done": _mark_done,
        "reply_parts": reply_parts,
        "tool_result_events": [],
    }
    await _run_agent_loop(
        message="做肌肤日记",
        tenant_key="u1",
        session_key="s1",
        turn_ctx=turn_ctx,
    )
    assert "".join(reply_parts) == "今天还没有测肤照"


def test_verify_turn_factuality_allows_future_commitment_and_blocks_real_hallucination() -> None:
    outcomes_deferred = [
        {
            "tool_name": "analyze_image",
            "ok": True,
            "action": "submitted",
            "status": "submitted",
        },
        {
            "tool_name": "deep_research",
            "ok": True,
            "action": "deferred",
            "reason": "image_analysis_running",
            "message_focus": "基础图片分析还在处理中，暂时不能生成深度报告。如果已答应生成，就说等分析完成后继续处理。",
        },
    ]
    honest_future = "图片分析已经开始处理啦，等分析完成后我会帮你生成深度分析报告，你可以稍等一下。"
    ok, replacement, _ = verify_turn_factuality(honest_future, outcomes_deferred)
    assert ok is True
    assert replacement is None

    # Real failure still blocks fabricated completion claim
    outcomes_failed = [
        {
            "tool_name": "deep_research",
            "ok": False,
            "action": "failed",
            "reason": "upstream_error",
        }
    ]
    bad_claim = "已经帮你生成好深度分析报告了，快去查看吧。"
    ok_bad, rep_bad, _ = verify_turn_factuality(bad_claim, outcomes_failed)
    assert ok_bad is False
    assert rep_bad is not None

    # _build_safe_failure_copy should not reject Gate's own message_focus just for conditional "生成"
    safe = _build_safe_failure_copy(outcomes_deferred[1])
    assert "还没有提交成功" not in safe


@pytest.mark.asyncio
async def test_session_loop_runs_read_only_tools_in_parallel_even_with_async_tool() -> None:
    import asyncio

    active_ro = 0
    max_concurrent_ro = 0

    class _RoTool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.description = name
            self.parameters = {"type": "object", "properties": {}}
            self.read_only = True
            self.execution_mode = "inline"

        def validate_params(self, _params: dict) -> list[str]:
            return []

        def cast_params(self, params: dict) -> dict:
            return params

        async def execute(self, **_kwargs):
            from Mojing.tools.base import ToolResult

            nonlocal active_ro, max_concurrent_ro
            active_ro += 1
            max_concurrent_ro = max(max_concurrent_ro, active_ro)
            await asyncio.sleep(0.03)
            active_ro -= 1
            return ToolResult(ok=True, content='{"ok": true}')

    class _AsyncWriteTool:
        name = "deep_research"
        description = "deep_research"
        parameters = {"type": "object", "properties": {}}
        read_only = False
        execution_mode = "inline"

        def validate_params(self, _params: dict) -> list[str]:
            return []

        def cast_params(self, params: dict) -> dict:
            return params

        async def execute(self, **_kwargs):
            from Mojing.tools.base import ToolResult

            return ToolResult(ok=True, content='{"ok": true, "action": "submitted"}')

    class _FakeLLM:
        def __init__(self) -> None:
            self.step = 0

        def bind_tools(self, _tools):
            return self

        async def astream(self, _msgs, **_kwargs):
            from Mojing.llm.messages import AssistantMessageChunk

            self.step += 1
            if self.step == 1:
                yield AssistantMessageChunk(
                    content="",
                    tool_calls=[
                        {"id": "1", "name": "query_weather", "args": {}},
                        {"id": "2", "name": "list_skincare_cabinet", "args": {}},
                        {"id": "3", "name": "deep_research", "args": {}},
                    ],
                )
            else:
                yield AssistantMessageChunk(content="已完成")

    reg = SimpleNamespace(
        _tools={
            "query_weather": _RoTool("query_weather"),
            "list_skincare_cabinet": _RoTool("list_skincare_cabinet"),
            "deep_research": _AsyncWriteTool(),
        },
        visible_tool_names=lambda: ["query_weather", "list_skincare_cabinet", "deep_research"],
        schemas=lambda: [],
    )
    loop = MojingSessionLoop(llm=_FakeLLM(), tool_registry=reg)
    async for _ev in loop.run("查天气和护肤柜并做深度报告"):
        pass
    assert max_concurrent_ro == 2


# ---------------------------------------------------------------------------
# Ticket 4: Backend contract empty content with card & skin_profile_sync single-track
# ---------------------------------------------------------------------------


def test_backend_contract_allows_empty_content_when_card_present() -> None:
    c = task_card(
        card_id="deep_report:task:t1",
        source_kind="deep_report",
        title="深度报告",
        body="正在生成深度报告，完成后可在这里查看。",
        task_id="t1",
    )
    payload = build_backend_message_payload(
        ProjectionRequest(
            user_id="u1",
            session_id="s1",
            content="",
            idempotency_key="k1",
            source_type="business_event",
            card=c,
        )
    )
    assert payload["content"] == ""
    assert "event" in payload

    with pytest.raises(ValueError, match="content is required"):
        build_backend_message_payload(
            ProjectionRequest(
                user_id="u1",
                session_id="s1",
                content="",
                idempotency_key="k2",
                source_type="system_activation",
                card=None,
            )
        )


@pytest.mark.asyncio
async def test_skin_profile_sync_does_not_unconditionally_enqueue_skin_diary() -> None:
    from Mojing.runtime.executors.skin_profile_sync import make_skin_profile_sync_executor
    from Mojing.runtime.streams import MojingTaskStream
    from Mojing.runtime.task_protocol import TaskEnvelope
    from Mojing.runtime.task_types import MojingTaskType

    submitted_tasks: list[TaskEnvelope] = []
    runtime = SimpleNamespace(submit_task=AsyncMock(side_effect=lambda t, **_kw: submitted_tasks.append(t) or "q1"))
    skin_repo = SimpleNamespace(
        find_pending=AsyncMock(
            return_value={
                "profile_id": 101,
                "skin_type": "混合性",
                "summary": "T区偏油",
                "sync_status": "pending",
            }
        ),
        parse_json_field=staticmethod(lambda v: v if isinstance(v, dict) else {}),
        upsert_block_meta=AsyncMock(),
        mark_synced=AsyncMock(),
        mark_outcome=AsyncMock(),
    )
    doc_repo = SimpleNamespace(
        get=AsyncMock(return_value="# USER\n- 肤质：混合性"),
        set=AsyncMock(),
        upsert=AsyncMock(),
    )
    executor = make_skin_profile_sync_executor(
        skin_repo=skin_repo,
        document_repo=doc_repo,
        runtime=runtime,
        runtime_task_repo=SimpleNamespace(
            mark_succeeded=AsyncMock(),
            mark_task_failed=AsyncMock(),
            get=AsyncMock(return_value=None),
        ),
    )
    task = TaskEnvelope(
        task_type=MojingTaskType.SKIN_PROFILE_SYNC,
        stream=MojingTaskStream.SKIN_PROFILE_SYNC,
        tenant_key="u1",
        session_key="main:s1",
        payload={"tenant_key": "u1", "session_key": "main:s1", "source_task_id": "img_t1"},
    )
    res = await executor(task)
    assert res.status in {"succeeded", "noop"}
    diary_tasks = [t for t in submitted_tasks if t.task_type == MojingTaskType.SKIN_DIARY_GENERATION]
    assert diary_tasks == [], f"Unexpected auto skin_diary_generation tasks: {diary_tasks}"


def test_ticket_03_resident_prompts_deep_orthogonality_and_40pct_reduction() -> None:
    baseline_total_bytes = 32_623
    app_files = [
        ROOT / "Mojing/workspace/Agent.md",
        ROOT / "Mojing/workspace/TOOL.md",
        ROOT / "Mojing/workspace/SOUL.md",
        ROOT / "Mojing/workspace/compliance.md",
    ]
    device_files = [
        ROOT / "Mojing/workspace/device/Agent.md",
        ROOT / "Mojing/workspace/device/TOOL.md",
        ROOT / "Mojing/workspace/device/SOUL.md",
    ]
    total_bytes = sum(len(p.read_bytes()) for p in app_files + device_files)
    reduction_ratio = 1.0 - (total_bytes / baseline_total_bytes)
    assert reduction_ratio >= 0.40, (
        f"Expected >= 40% byte reduction from {baseline_total_bytes}, got {total_bytes} ({reduction_ratio:.1%})"
    )

    app_tool_text = (ROOT / "Mojing/workspace/TOOL.md").read_text(encoding="utf-8")
    assert "公司 Wi-Fi 断了摸鱼" not in app_tool_text
    # Deferred tool internal action parameter scripts belong in SKILL.md / tool schemas, not resident TOOL.md
    assert 'action="research_and_add"' not in app_tool_text
    assert 'action="confirm_record"' not in app_tool_text
    assert "light_preset_mode" not in app_tool_text


def test_audit_single_uuidv7_surface_separation_and_nginx_gateway_trace() -> None:
    import json
    from unittest.mock import patch
    import uuid as _uuid

    from Mojing.context.assembler import ContextBudgetPolicy
    from Mojing.infra import uuid_utils
    from Mojing.runtime.task_protocol import RuntimeEvidence, TaskEnvelope
    from Mojing.tools.deep_research import DeepResearchTool
    from Mojing.tools.skin_diary_generation import GenerateSkinDiaryTool

    # 1. Python 3.12 fallback monotonic UUIDv7 & TaskEnvelope / RuntimeEvidence UUIDv7 PKs
    with patch.object(uuid_utils, "_NATIVE_UUID7", None):
        seq = [uuid_utils.new_uuid7() for _ in range(64)]
        assert all(u.version == 7 for u in seq)
        assert seq == sorted(seq), "Python 3.12 fallback UUIDv7 must be monotonically ordered"

    env_default = TaskEnvelope(task_type="deep_research", payload={}, stream="deep_research")
    ev_default = RuntimeEvidence(evidence_type="test_ev")
    assert _uuid.UUID(hex=env_default.task_id).version == 7
    assert _uuid.UUID(hex=ev_default.evidence_id).version == 7

    # 2. Hardware mirror vs MiniProgram surface separation on durable fast-reply message_focus
    dr_tool = DeepResearchTool(document_repo=SimpleNamespace())  # type: ignore[arg-type]
    diary_tool = GenerateSkinDiaryTool(document_repo=SimpleNamespace())  # type: ignore[arg-type]
    hw_dr_task = TaskEnvelope(
        task_type="deep_research",
        payload={"device_id": "dev_mirror_1"},
        stream="deep_research",
        session_key="main:dev_mirror_1",
    )
    app_dr_task = TaskEnvelope(
        task_type="deep_research",
        payload={},
        stream="deep_research",
        session_key="app:sess_1",
    )
    hw_dr_focus = json.loads(dr_tool.durable_result(hw_dr_task, "q1").content)["message_focus"]
    app_dr_focus = json.loads(dr_tool.durable_result(app_dr_task, "q1").content)["message_focus"]
    assert "小程序" not in hw_dr_focus and "页面" not in hw_dr_focus
    assert "页面" in app_dr_focus

    hw_diary_task = TaskEnvelope(
        task_type="skin_diary_generation",
        payload={"device_id": "dev_mirror_1"},
        stream="skin_diary",
        session_key="main:dev_mirror_1",
    )
    hw_diary_focus = json.loads(diary_tool.durable_result(hw_diary_task, "q2").content)["message_focus"]
    assert "小程序" not in hw_diary_focus and "页面" not in hw_diary_focus

    # 3. ContextBudgetPolicy main_agent cap aligns with GLOSSARY.md 400 tokens
    assert ContextBudgetPolicy().warm_sub_bucket_caps["main_agent"] == 400

    # 4. Nginx gateway config never hides or overwrites Go's authoritative UUIDv7 X-Trace-Id
    nginx_conf = (ROOT.parent / "mojing-backend/deploy/gateway/default.conf.template").read_text(
        encoding="utf-8"
    )
    assert "proxy_hide_header X-Trace-Id" not in nginx_conf
    assert "add_header X-Trace-Id $trace_id" not in nginx_conf
