"""Unit tests for deep_report external progress sync and cabinet HITL deletion."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from typing import Any
from unittest.mock import patch

import httpx

from Mojing.agent.turn_orchestrator import _build_safe_failure_copy, verify_turn_factuality
from Mojing.context.types import ToolCall
from Mojing.harness.readiness import DeepReportReadiness, ImageAnalysisReadiness
from Mojing.harness.tool_gates import (
    ToolInvocationContext,
    ToolLifecycle,
    TurnDuplicateToolCallGate,
)
from Mojing.runtime.executors.deep_report import make_deep_research_executor
from Mojing.runtime.executors.skin_diary import _bind_cabinet_products_to_steps
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.tools.skincare_cabinet import (
    DeleteSkincareCabinetProductTool,
    ReplaceSkincareCabinetProductTool,
)


class _FakeConn:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self._calls = calls

    async def execute(self, sql: str, *args: Any) -> str:
        self._calls.append((sql.strip(), args))
        return "UPDATE 1"

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self._calls.append((sql.strip(), args))
        return None


class _FakeAcquire:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _FakeDB:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def acquire(self) -> _FakeAcquire:
        return _FakeAcquire(_FakeConn(self.calls))


class _FakeRuntimeTaskRepo:
    def __init__(self, db: _FakeDB) -> None:
        self._db = db


def _json_response(status: int, payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def test_deep_report_syncs_progress_and_auto_submits_skin_analysis() -> None:
    db = _FakeDB()
    execute = make_deep_research_executor(
        submitter=None,
        runtime_task_repo=_FakeRuntimeTaskRepo(db),
    )
    poll_calls = 0

    async def fake_get(
        _self: httpx.AsyncClient, url: str, **_kwargs: Any
    ) -> httpx.Response:
        nonlocal poll_calls
        if "/skin-analysis/service-contents/by-task/sa-missing" in url:
            return _json_response(404, {"detail": "not found"})
        if "/skin-analysis/service-contents/by-task/sa-live-" in url:
            return _json_response(
                200,
                {"service_content": {"content": {"summary": "live analysis done"}}},
            )
        if "/api/deep-report/reports/rep-live-1" in url:
            poll_calls += 1
            if poll_calls == 1:
                return _json_response(
                    200,
                    {
                        "report_id": "rep-live-1",
                        "status": "running",
                        "stage": "deep_content",
                        "progress": 55,
                    },
                )
            return _json_response(
                200,
                {
                    "report_id": "rep-live-1",
                    "status": "completed",
                    "progress": 100,
                    "title": "阶段深度报告",
                    "summary": "外部分析完成",
                    "report_markdown": "# 深度护肤报告",
                    "overall_score": 86,
                    "signal_names": ["黑头"],
                    "skin_image_url": "https://tos.example.com/face.jpg",
                    "overview_json": {"radarDimensions": []},
                    "decode_json": {"signals": []},
                    "secret_json": {},
                    "track_json": {},
                },
            )
        raise AssertionError(f"Unexpected GET {url}")

    async def fake_post(
        _self: httpx.AsyncClient, url: str, **_kwargs: Any
    ) -> httpx.Response:
        if "/skin-analysis/tasks" in url:
            return _json_response(201, {"status": "completed"})
        if "/api/deep-report/generate" in url:
            return _json_response(
                202,
                {
                    "report_id": "rep-live-1",
                    "status": "running",
                    "stage": "queued",
                    "progress": 15,
                },
            )
        raise AssertionError(f"Unexpected POST {url}")

    async def no_sleep(_seconds: float) -> None:
        return None

    task = TaskEnvelope(
        task_id="task-dr-live-0001",
        task_type="deep_research",
        payload={
            "tenant_key": "00000000-0000-0000-0000-000000000001",
            "session_key": "main:test",
            "topic": "请生成深度报告",
            "source_image_url": "https://tos.example.com/face.jpg",
            "image_analysis_task_id": "sa-missing",
        },
        stream="background",
        tenant_key="00000000-0000-0000-0000-000000000001",
    )

    with (
        patch.object(httpx.AsyncClient, "get", fake_get),
        patch.object(httpx.AsyncClient, "post", fake_post),
        patch("Mojing.runtime.executors.deep_report.asyncio.sleep", no_sleep),
    ):
        result = asyncio.run(execute(task))

    assert result.status == "succeeded"
    assert result.details["report_id"] == "rep-live-1"

    backend_task_updates = [
        args for sql, args in db.calls if "UPDATE backend.backend_tasks" in sql
    ]
    statuses = [a[1] for a in backend_task_updates]
    progresses = [a[3] for a in backend_task_updates]
    assert "progress" in statuses
    assert statuses[-1] == "completed"
    assert 55 in progresses
    assert progresses[-1] == 100
    assert backend_task_updates[-1][4] == "rep-live-1"
    assert any("INSERT INTO backend.skin_analyses" in sql for sql, _ in db.calls)
    assert any("INSERT INTO backend.deep_reports" in sql for sql, _ in db.calls)


def test_deep_report_marks_backend_task_failed_on_external_error() -> None:
    db = _FakeDB()
    execute = make_deep_research_executor(
        submitter=None,
        runtime_task_repo=_FakeRuntimeTaskRepo(db),
    )

    async def fake_post(
        _self: httpx.AsyncClient, url: str, **_kwargs: Any
    ) -> httpx.Response:
        if "/api/deep-report/generate" in url:
            return _json_response(
                200,
                {
                    "report_id": "rep-err-1",
                    "status": "error",
                    "stage": "source_missing",
                },
            )
        raise AssertionError(f"Unexpected POST {url}")

    task = TaskEnvelope(
        task_id="task-dr-err-0001",
        task_type="deep_research",
        payload={
            "tenant_key": "00000000-0000-0000-0000-000000000001",
            "session_key": "main:test",
            "topic": "生成深度报告",
        },
        stream="background",
        tenant_key="00000000-0000-0000-0000-000000000001",
    )

    with patch.object(httpx.AsyncClient, "post", fake_post):
        result = asyncio.run(execute(task))

    assert result.status == "failed"
    assert result.error == "SOURCE_MISSING"
    backend_task_updates = [
        args for sql, args in db.calls if "UPDATE backend.backend_tasks" in sql
    ]
    assert backend_task_updates[-1][1] == "failed"
    assert backend_task_updates[-1][5] == "SOURCE_MISSING"


class _FakeCabinetRepo:
    def __init__(self, product: dict[str, Any] | None) -> None:
        self.product = product
        self.deleted_calls: list[tuple[str, int | str]] = []

    async def get(self, *, product_id: int | str, user_id: str) -> dict[str, Any] | None:
        if self.product and str(self.product.get("id")) == str(product_id):
            return self.product
        return None

    async def delete_product(self, *, user_id: str, product_id: int | str) -> bool:
        self.deleted_calls.append((user_id, product_id))
        return bool(self.product and str(self.product.get("id")) == str(product_id))


class _FakeSideEffectBuffer:
    def __init__(self) -> None:
        self.staged: list[tuple[str, dict[str, Any], Any]] = []

    def stage(self, name: str, payload: dict[str, Any], callback: Any) -> None:
        self.staged.append((name, payload, callback))


def test_delete_cabinet_tool_requires_hitl_confirmation() -> None:
    repo = _FakeCabinetRepo({"id": "cab_yxj_01", "brand": "珂润", "product_name": "洁颜泡沫"})
    tool = DeleteSkincareCabinetProductTool(cabinet_repo=repo)  # type: ignore[arg-type]
    buf = _FakeSideEffectBuffer()

    res_wait = asyncio.run(
        tool.execute(
            product_id="cab_yxj_01",
            reason="用完了",
            user_confirmed=False,
            tenant_key="user-1",
            side_effect_buffer=buf,
        )
    )
    assert res_wait.ok is True
    data_wait = json.loads(res_wait.content)
    assert data_wait["status"] == "awaiting_user_confirmation"
    assert data_wait["card"]["card_kind"] == "decision"
    assert repo.deleted_calls == []
    assert buf.staged == []

    # Now user confirms -> staged deletion
    res_staged = asyncio.run(
        tool.execute(
            product_id="cab_yxj_01",
            reason="用完了",
            user_confirmed=True,
            tenant_key="user-1",
            side_effect_buffer=buf,
        )
    )
    data_staged = json.loads(res_staged.content)
    assert data_staged["status"] == "deleted"
    assert data_staged["staged"] is True
    assert len(buf.staged) == 1
    assert repo.deleted_calls == []
    asyncio.run(buf.staged[0][2](buf.staged[0][1]))
    assert repo.deleted_calls == [("user-1", "cab_yxj_01")]

    # Direct execution without side_effect_buffer
    res_direct = asyncio.run(
        tool.execute(
            product_id="cab_yxj_01",
            reason="用完了",
            user_confirmed=True,
            tenant_key="user-1",
            side_effect_buffer=None,
        )
    )
    data_direct = json.loads(res_direct.content)
    assert data_direct["status"] == "deleted"
    assert len(repo.deleted_calls) == 2


def test_turn_duplicate_gate_resets_across_turns_and_safe_failure_copy_never_leaks() -> None:
    gate = TurnDuplicateToolCallGate()
    lifecycle = ToolLifecycle(before_tool_hooks=[gate])

    ctx_turn1 = ToolInvocationContext(
        call=ToolCall(id="c1", name="deep_research", arguments={}),
        tool=None,
        tool_name="deep_research",
        params={},
        tenant_key="u-1",
        session_key="deep_report:u-1",
        metadata={"message_id": "msg-1"},
    )
    assert asyncio.run(lifecycle.before_tool(ctx_turn1)) is None

    # Same turn, same message_id -> blocked as duplicate
    dup = asyncio.run(lifecycle.before_tool(ctx_turn1))
    assert dup is not None and not dup.allowed
    assert dup.reason == "duplicate_tool_invocation_in_turn"

    # Never leak internal prompt text to user
    safe = _build_safe_failure_copy(
        {"tool_name": "deep_research", "reason": dup.reason, "message_focus": dup.message_focus}
    )
    assert "已使用相同参数执行过" not in safe
    assert "deep_research" not in safe

    # Next turn with new message_id -> allowed automatically even before explicit reset_turn
    ctx_turn2 = ToolInvocationContext(
        call=ToolCall(id="c2", name="deep_research", arguments={}),
        tool=None,
        tool_name="deep_research",
        params={},
        tenant_key="u-1",
        session_key="deep_report:u-1",
        metadata={"message_id": "msg-2"},
    )
    assert asyncio.run(lifecycle.before_tool(ctx_turn2)) is None

    # Explicit lifecycle.reset_turn also clears history for the session
    assert asyncio.run(lifecycle.before_tool(ctx_turn2)) is not None
    lifecycle.reset_turn("deep_report:u-1")
    assert asyncio.run(lifecycle.before_tool(ctx_turn2)) is None


def test_deep_report_readiness_enforces_24h_photo_freshness_gate() -> None:
    recent_ts = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
    old_ts = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=3)

    class _MockImgRepo:
        def __init__(self, rec: dict[str, Any] | None) -> None:
            self._rec = rec

        async def find_latest_job(self, _tenant_key: str) -> dict[str, Any] | None:
            return self._rec

    class _MockDocRepo:
        def __init__(self, updated_at: datetime) -> None:
            self._updated_at = updated_at

        async def get(self, _tenant_key: str, _name: str) -> str:
            return "## Basic Profile\n- combination skin"

        async def get_metadata(self, _tenant_key: str, _name: str) -> dict[str, Any]:
            return {"updated_at": self._updated_at}

    class _MockTaskRepo:
        async def find_latest_task_for(self, **_kwargs: Any) -> None:
            return None

        async def find_latest_succeeded_task_for(self, **_kwargs: Any) -> None:
            return None

        async def find_latest_by_scope_key(self, **_kwargs: Any) -> None:
            return None

    # 1. Within 24h (even across midnight / non-today): allowed immediately
    fresh_img = ImageAnalysisReadiness(
        image_repo=_MockImgRepo({"job_id": "j-fresh", "status": "uploaded", "created_at": recent_ts}),  # type: ignore[arg-type]
        document_repo=_MockDocRepo(recent_ts),  # type: ignore[arg-type]
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    fresh_dr = DeepReportReadiness(
        document_repo=_MockDocRepo(recent_ts),  # type: ignore[arg-type]
        image_repo=_MockImgRepo({"job_id": "j-fresh", "status": "uploaded", "created_at": recent_ts}),  # type: ignore[arg-type]
        image_analysis_readiness=fresh_img,
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    fresh_decision = asyncio.run(fresh_dr.check_deep_report_handoff("u-1"))
    assert fresh_decision.allowed is True
    assert fresh_decision.reason == "ready"
    assert fresh_decision.phase == "ready"

    # 2. Older than 24h (3 days ago): blocked as stale, asks for fresh photo
    stale_img = ImageAnalysisReadiness(
        image_repo=_MockImgRepo({"job_id": "j-old", "status": "uploaded", "created_at": old_ts}),  # type: ignore[arg-type]
        document_repo=_MockDocRepo(old_ts),  # type: ignore[arg-type]
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    stale_dr = DeepReportReadiness(
        document_repo=_MockDocRepo(old_ts),  # type: ignore[arg-type]
        image_repo=_MockImgRepo({"job_id": "j-old", "status": "uploaded", "created_at": old_ts}),  # type: ignore[arg-type]
        image_analysis_readiness=stale_img,
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    stale_decision = asyncio.run(stale_dr.check_deep_report_handoff("u-1"))
    assert stale_decision.allowed is False
    assert stale_decision.reason == "need_fresh_photo"
    assert stale_decision.phase == "stale"

    # 3. No photo at all: blocked cleanly with phase="no_photo"
    empty_img = ImageAnalysisReadiness(
        image_repo=_MockImgRepo(None),  # type: ignore[arg-type]
        document_repo=_MockDocRepo(old_ts),  # type: ignore[arg-type]
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    empty_dr = DeepReportReadiness(
        document_repo=_MockDocRepo(old_ts),  # type: ignore[arg-type]
        image_repo=_MockImgRepo(None),  # type: ignore[arg-type]
        image_analysis_readiness=empty_img,
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    no_photo_decision = asyncio.run(empty_dr.check_deep_report_handoff("u-1"))
    assert no_photo_decision.allowed is False
    assert no_photo_decision.reason == "need_fresh_photo"
    assert no_photo_decision.phase == "no_photo"


def test_deep_report_stops_polling_without_overwriting_when_cancelled() -> None:
    db = _FakeDB()
    execute = make_deep_research_executor(
        submitter=None,
        runtime_task_repo=_FakeRuntimeTaskRepo(db),
    )

    async def fake_post(_self: httpx.AsyncClient, url: str, **_kwargs: Any) -> httpx.Response:
        if "/api/deep-report/generate" in url:
            return _json_response(
                202,
                {"report_id": "rep-cancel-1", "status": "running", "stage": "queued", "progress": 10},
            )
        raise AssertionError(f"Unexpected POST {url}")

    async def fake_cancelled(_db: Any, _task_id: str) -> bool:
        return True

    async def no_sleep(_seconds: float) -> None:
        return None

    task = TaskEnvelope(
        task_id="task-dr-cancel-0001",
        task_type="deep_research",
        payload={"tenant_key": "00000000-0000-0000-0000-000000000001", "topic": "生成深度报告"},
        stream="background",
        tenant_key="00000000-0000-0000-0000-000000000001",
    )

    with (
        patch.object(httpx.AsyncClient, "post", fake_post),
        patch("Mojing.runtime.executors.deep_report._is_task_cancelled", side_effect=[False, False, True]),
        patch("Mojing.runtime.executors.deep_report.asyncio.sleep", no_sleep),
    ):
        result = asyncio.run(execute(task))

    assert result.status == "failed"
    assert result.error == "TASK_CANCELLED"
    # Cancelled task must NOT be overwritten to failed or completed in backend.backend_tasks
    terminal_writes = [
        args for sql, args in db.calls
        if "UPDATE backend.backend_tasks" in sql and args[1] in ("failed", "completed")
    ]
    assert terminal_writes == []


def test_delete_and_replace_cabinet_tools_support_app_and_device_voice_hitl() -> None:
    class _StubCabinetRepo:
        def __init__(self) -> None:
            self.replaced_calls: list[dict[str, Any]] = []

        async def get(self, *, user_id: str, product_id: Any) -> dict[str, Any] | None:
            if str(product_id) == "prod_old":
                return {"product_id": "prod_old", "brand": "珂润", "product_name": "润浸保湿洁面泡沫"}
            return None

        async def delete_product(self, *, user_id: str, product_id: str) -> bool:
            return product_id == "prod_old"

        async def replace_product(self, **kwargs: Any) -> dict[str, Any]:
            self.replaced_calls.append(kwargs)
            return {
                "product_id": "prod_new_01",
                "brand": kwargs["brand"],
                "product_name": kwargs["product_name"],
            }

    repo = _StubCabinetRepo()
    delete_tool = DeleteSkincareCabinetProductTool(cabinet_repo=repo)  # type: ignore[arg-type]
    replace_tool = ReplaceSkincareCabinetProductTool(cabinet_repo=repo)  # type: ignore[arg-type]

    # Delete HITL on device emits spoken prompt and omits clickable app card
    del_device = asyncio.run(
        delete_tool.execute(
            product_id="prod_old",
            reason="用完了",
            user_confirmed=False,
            tenant_key="user-1",
            prompt_surface="device",
        )
    )
    del_dev_payload = json.loads(del_device.content)
    assert del_dev_payload["action"] == "need_confirmation"
    assert del_dev_payload["requires_voice_confirmation"] is True
    assert "确认移出" in del_dev_payload["message_focus"]
    assert "card" not in del_dev_payload

    # Delete HITL on app includes decision_card
    del_app = asyncio.run(
        delete_tool.execute(
            product_id="prod_old",
            reason="用完了",
            user_confirmed=False,
            tenant_key="user-1",
            prompt_surface="app",
        )
    )
    del_app_payload = json.loads(del_app.content)
    assert del_app_payload["card"]["card_kind"] == "decision"

    # Replace HITL on app vs device
    rep_app = asyncio.run(
        replace_tool.execute(
            old_product_id="prod_old",
            new_brand="芙丽芳丝",
            new_product_name="净润洗面霜",
            category="洁面",
            user_confirmed=False,
            tenant_key="user-1",
            prompt_surface="app",
        )
    )
    rep_app_payload = json.loads(rep_app.content)
    assert rep_app_payload["action"] == "need_confirmation"
    assert rep_app_payload["card"]["card_kind"] == "decision"
    assert repo.replaced_calls == []

    rep_device = asyncio.run(
        replace_tool.execute(
            old_product_id="prod_old",
            new_brand="芙丽芳丝",
            new_product_name="净润洗面霜",
            category="洁面",
            user_confirmed=False,
            tenant_key="user-1",
            prompt_surface="device",
        )
    )
    rep_dev_payload = json.loads(rep_device.content)
    assert rep_dev_payload["requires_voice_confirmation"] is True
    assert "确认替换" in rep_dev_payload["message_focus"]
    assert "card" not in rep_dev_payload

    # Replace confirmed commits atomic replacement
    rep_done = asyncio.run(
        replace_tool.execute(
            old_product_id="prod_old",
            new_brand="芙丽芳丝",
            new_product_name="净润洗面霜",
            category="洁面",
            user_confirmed=True,
            tenant_key="user-1",
            prompt_surface="device",
        )
    )
    rep_done_payload = json.loads(rep_done.content)
    assert rep_done_payload["ok"] is True
    assert rep_done_payload["status"] == "replaced"
    assert rep_done_payload["new_product"]["product_id"] == "prod_new_01"
    assert len(repo.replaced_calls) == 1
    assert repo.replaced_calls[0]["old_product_id"] == "prod_old"


def test_skin_diary_readiness_pg_fallback_and_cabinet_binding() -> None:
    from Mojing.harness.readiness.skin_diary import SkinDiaryGenerationReadiness

    user_uuid = "00000000-0000-0000-0000-000000000099"

    class _FallbackConn:
        def __init__(self, *, rows: list[dict[str, Any]] | None = None, single: Any = None) -> None:
            self._rows = rows or []
            self._single = single

        async def fetchrow(self, _sql: str, *_args: Any) -> Any:
            return self._single

        async def fetch(self, _sql: str, *_args: Any) -> list[dict[str, Any]]:
            return self._rows

    class _AcquireCtx:
        def __init__(self, conn: _FallbackConn) -> None:
            self._conn = conn

        async def __aenter__(self) -> _FallbackConn:
            return self._conn

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    class _FallbackDB:
        def __init__(self, conn: _FallbackConn) -> None:
            self._conn = conn

        def acquire(self) -> _AcquireCtx:
            return _AcquireCtx(self._conn)

    class _TaskRepoNoRuntimeImg:
        def __init__(self, db: Any) -> None:
            self._db = db

        async def has_succeeded_task_for(self, **_kwargs: Any) -> bool:
            return False

    readiness = SkinDiaryGenerationReadiness(
        runtime_task_repo=_TaskRepoNoRuntimeImg(_FallbackDB(_FallbackConn(single={"?column?": 1}))),  # type: ignore[arg-type]
    )
    assert asyncio.run(readiness._has_succeeded_image_analysis(user_uuid)) is True

    empty_readiness = SkinDiaryGenerationReadiness(
        runtime_task_repo=_TaskRepoNoRuntimeImg(_FallbackDB(_FallbackConn(single=None))),  # type: ignore[arg-type]
    )
    assert asyncio.run(empty_readiness._has_succeeded_image_analysis(user_uuid)) is False

    # Cabinet product binding attaches active products and excludes sunscreen from evening
    cabinet_rows = [
        {
            "product_id": "prod_cleanser",
            "brand": "珂润",
            "product_name": "润浸保湿洁面",
            "spec": "150ml",
            "category": "洁面",
            "efficacy_tags_json": json.dumps(["温和清洁"]),
        },
        {
            "product_id": "prod_cream",
            "brand": "适乐肤",
            "product_name": "神经酰胺保湿面霜",
            "spec": "50g",
            "category": "面霜",
            "efficacy_tags_json": json.dumps(["修护屏障"]),
        },
        {
            "product_id": "prod_spf",
            "brand": "安热沙",
            "product_name": "轻薄倍护防晒乳",
            "spec": "60ml",
            "category": "防晒",
            "efficacy_tags_json": json.dumps(["高倍防晒"]),
        },
    ]
    morning, evening = asyncio.run(
        _bind_cabinet_products_to_steps(
            db=_FallbackDB(_FallbackConn(rows=cabinet_rows)),
            user_id=user_uuid,
            morning_steps=[
                {"title": "温和洁面", "desc": "温水洁面"},
                {"title": "保湿锁水", "desc": "涂抹面霜"},
                {"title": "日间防晒", "desc": "涂抹防晒乳"},
            ],
            evening_steps=[
                {"title": "温和洁面", "desc": "清洁多余油脂"},
                {"title": "修护保湿", "desc": "面霜维稳"},
            ],
        )
    )
    assert morning[0]["cabinetProductId"] == "prod_cleanser"
    assert morning[1]["cabinetProductId"] == "prod_cream"
    assert morning[2]["cabinetProductId"] == "prod_spf"
    evening_ids = [s.get("cabinetProductId") for s in evening]
    assert "prod_cleanser" in evening_ids
    assert "prod_cream" in evening_ids
    assert "prod_spf" not in evening_ids


def test_internal_cabinet_barcode_endpoint_cases() -> None:
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Mojing.api.routes import cabinet as cabinet_route

    app = FastAPI()
    app.include_router(cabinet_route.router)
    client = TestClient(app)

    # 1. Invalid barcode -> 400
    bad_resp = client.post("/internal/cabinet/barcode", json={"barcode": "12"})
    assert bad_resp.status_code == 400
    assert bad_resp.json()["found"] is False

    # 2. Miss -> 200 found=False (never fabricates)
    async def fake_miss(_self: httpx.AsyncClient, _url: str, **_kwargs: Any) -> httpx.Response:
        return _json_response(200, {"status": 0, "status_verbose": "product not found"})

    with patch.object(httpx.AsyncClient, "get", fake_miss):
        miss_resp = client.post("/internal/cabinet/barcode", json={"barcode": "6999999999999"})
    assert miss_resp.status_code == 200
    assert miss_resp.json()["found"] is False

    # 3. Upstream HTTP error -> 502
    async def fake_http_err(_self: httpx.AsyncClient, url: str, **_kwargs: Any) -> httpx.Response:
        raise httpx.ConnectError("upstream down", request=httpx.Request("GET", url))

    with patch.object(httpx.AsyncClient, "get", fake_http_err):
        err_resp = client.post("/internal/cabinet/barcode", json={"barcode": "3337875597357"})
    assert err_resp.status_code == 502
    assert err_resp.json()["ok"] is False
    assert err_resp.json()["found"] is False

    # 4. Hit -> 200 found=True, id="" draft with normalized Chinese fields
    async def fake_hit(_self: httpx.AsyncClient, _url: str, **_kwargs: Any) -> httpx.Response:
        return _json_response(
            200,
            {
                "status": 1,
                "product": {
                    "brands": "CeraVe",
                    "product_name": "Moisturising Lotion",
                    "quantity": "473 ml",
                    "categories": "Skin care, Body lotions",
                    "ingredients_text": "AQUA, GLYCERIN, CERAMIDE NP, HYALURONIC ACID",
                    "image_front_small_url": "https://images.openbeautyfacts.org/images/products/333/787/559/7357/front_fr.10.200.jpg",
                },
            },
        )

    class _FakeLLM:
        async def ainvoke(self, _messages: Any) -> Any:
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "is_skincare_product": True,
                        "brand": "适乐肤",
                        "product_name": "神经酰胺修护保湿润肤乳",
                        "spec": "473ml",
                        "category": "乳液",
                        "efficacy_tags": ["保湿舒缓", "修护屏障"],
                        "core_ingredients": ["甘油", "神经酰胺NP", "透明质酸"],
                        "risk_ingredients": [],
                        "reason": "",
                    },
                    ensure_ascii=False,
                )
            )

    with (
        patch.object(httpx.AsyncClient, "get", fake_hit),
        patch.object(cabinet_route, "_make_cabinet_llm", return_value=_FakeLLM()),
    ):
        hit_resp = client.post("/internal/cabinet/barcode", json={"barcode": "3337875597357"})

    assert hit_resp.status_code == 200
    body = hit_resp.json()
    assert body["ok"] is True
    assert body["found"] is True
    assert body["product"]["id"] == ""
    assert body["product"]["brand"] == "适乐肤"
    assert body["product"]["productName"] == "神经酰胺修护保湿润肤乳"
    assert body["product"]["spec"] == "473ml"
    assert body["product"]["category"] == "乳液"
    assert (
        body["product"]["commercialImg"]
        == "https://images.openbeautyfacts.org/images/products/333/787/559/7357/front_fr.10.200.jpg"
    )


def test_verify_turn_factuality_allows_check_runtime_status_reporting_old_failed_task() -> None:
    ok, replacement, failed = verify_turn_factuality(
        "正在为你生成深度报告，预计几分钟完成，稍后可在「我的报告」查看。",
        [
            {"tool_name": "check_runtime_status", "ok": True, "status": "failed"},
            {"tool_name": "deep_research", "ok": True, "action": "queued", "status": "queued"},
        ],
    )
    assert ok is True
    assert replacement is None
    assert failed is None


def test_deep_report_completion_activation_and_card_sync_called_cleanly() -> None:
    db = _FakeDB()
    activation_enqueued: list[Any] = []

    class _FakeActivationSvc:
        async def enqueue(self, act: Any) -> None:
            activation_enqueued.append(act)

    execute = make_deep_research_executor(
        submitter=None,
        runtime_task_repo=_FakeRuntimeTaskRepo(db),
        activation_service=_FakeActivationSvc(),  # type: ignore[arg-type]
    )

    async def fake_post(_self: httpx.AsyncClient, url: str, **_kwargs: Any) -> httpx.Response:
        if "/api/deep-report/generate" in url:
            return _json_response(
                200,
                {
                    "report_id": "rep-ok-99",
                    "status": "completed",
                    "summary": "个人护肤报告",
                    "content": "# 个人护肤方案报告",
                    "overview_json": {"introText": "ok", "radarDimensions": []},
                    "decode_json": {"signals": []},
                },
            )
        raise AssertionError(f"Unexpected POST {url}")

    async def fake_get(_self: httpx.AsyncClient, url: str, **_kwargs: Any) -> httpx.Response:
        if "/api/deep-report/reports/rep-ok-99" in url:
            return _json_response(
                200,
                {
                    "report_id": "rep-ok-99",
                    "status": "completed",
                    "summary": "个人护肤报告",
                    "content": "# 个人护肤方案报告",
                    "overview_json": {"introText": "ok", "radarDimensions": []},
                    "decode_json": {"signals": []},
                },
            )
        return _json_response(404, {})

    task = TaskEnvelope(
        task_id="task-dr-complete-99",
        task_type="deep_research",
        payload={
            "tenant_key": "00000000-0000-0000-0000-000000000001",
            "session_key": "main:chat_session_1",
            "topic": "深度报告",
        },
        stream="background",
        tenant_key="00000000-0000-0000-0000-000000000001",
    )

    with (
        patch.object(httpx.AsyncClient, "post", fake_post),
        patch.object(httpx.AsyncClient, "get", fake_get),
    ):
        res = asyncio.run(execute(task))

    assert res.status == "succeeded"
    assert len(activation_enqueued) == 1
    assert any("UPDATE backend.chat_messages" in sql for sql, _ in db.calls)



