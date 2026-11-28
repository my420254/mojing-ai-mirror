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
    # Ticket 04: Python 不再直写 backend.backend_tasks，仅更新 agent.agent_runtime_tasks 并由事件链路同步状态
    assert not any("UPDATE backend.backend_tasks" in sql for sql, _ in db.calls)
    assert any("UPDATE agent.agent_runtime_tasks" in sql for sql, _ in db.calls)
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
    assert not any("UPDATE backend.backend_tasks" in sql for sql, _ in db.calls)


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
    from zoneinfo import ZoneInfo

    sh_now = datetime.now(ZoneInfo("Asia/Shanghai"))
    sh_today_start = sh_now.replace(hour=0, minute=0, second=1, microsecond=0)
    recent_sh = max(sh_now - timedelta(hours=2), sh_today_start)
    recent_ts = recent_sh.astimezone(timezone.utc).replace(tzinfo=None)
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


def test_deep_report_readiness_rejects_yesterday_photo_even_within_24h() -> None:
    from zoneinfo import ZoneInfo

    sh_now = datetime.now(ZoneInfo("Asia/Shanghai"))
    yesterday_sh = (sh_now - timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
    yesterday_utc_naive = yesterday_sh.astimezone(timezone.utc).replace(tzinfo=None)
    today_utc_naive = sh_now.astimezone(timezone.utc).replace(tzinfo=None)

    class _MockImgRepo:
        async def find_latest_job(self, _tenant_key: str) -> dict[str, Any] | None:
            return {"job_id": "j-yest", "status": "uploaded", "created_at": yesterday_utc_naive}

    class _MockDocRepo:
        async def get(self, _tenant_key: str, _name: str) -> str:
            return "## Basic Profile\n- combination skin"

        async def get_metadata(self, _tenant_key: str, _name: str) -> dict[str, Any]:
            return {"updated_at": today_utc_naive}

    class _MockTaskRepo:
        async def find_latest_task_for(self, **_kwargs: Any) -> None:
            return None

        async def find_latest_succeeded_task_for(self, **_kwargs: Any) -> None:
            return None

        async def find_latest_by_scope_key(self, **_kwargs: Any) -> None:
            return None

    img = ImageAnalysisReadiness(
        image_repo=_MockImgRepo(),  # type: ignore[arg-type]
        document_repo=_MockDocRepo(),  # type: ignore[arg-type]
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    dr = DeepReportReadiness(
        document_repo=_MockDocRepo(),  # type: ignore[arg-type]
        image_repo=_MockImgRepo(),  # type: ignore[arg-type]
        image_analysis_readiness=img,
        runtime_task_repo=_MockTaskRepo(),  # type: ignore[arg-type]
    )
    decision = asyncio.run(dr.check_deep_report_handoff("u-1"))
    assert decision.allowed is False
    assert decision.reason == "need_fresh_photo"
    assert decision.phase == "stale"


def test_update_backend_task_forwards_terminal_content_id_and_failure_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    import json as _json
    from Mojing.runtime.executors.deep_report import _update_backend_task

    captured: list[dict[str, Any]] = []

    async def fake_post(_self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        captured.append({"url": url, "json": kwargs.get("json")})
        return httpx.Response(
            200,
            content=_json.dumps({"code": 0}).encode("utf-8"),
            request=httpx.Request("POST", url),
        )

    monkeypatch.setenv("BACKEND_SERVICE_BASE_URL", "http://127.0.0.1:8011")
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    asyncio.run(
        _update_backend_task(
            None,
            "task-dr-999",
            status="completed",
            stage="formatting",
            progress_percent=100,
            content_id="rep-999",
            result_summary="报告摘要",
        )
    )
    assert len(captured) == 1
    sent = captured[0]["json"]
    assert sent["content_id"] == "rep-999"
    assert sent["result_summary"] == "报告摘要"
    assert sent["progress_percent"] == 100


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
    assert not any("UPDATE backend.chat_messages" in sql for sql, _ in db.calls)


def test_cabinet_executor_presigns_private_tos_image_and_never_masks_403_as_product_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from Mojing.runtime.executors.skincare_cabinet import (
        make_cabinet_product_research_executor,
    )
    import Mojing.services.image_download as img_dl_mod

    monkeypatch.setenv("SKINVAULT_SERVICE_BASE_URL", "https://skinvault-test.onrunlab.com")
    monkeypatch.setenv("BACKEND_SERVICE_BASE_URL", "")

    saved_calls: list[dict[str, Any]] = []

    class _FakeCabinetSvc:
        _db = None

        async def save_researched_product(self, **kwargs: Any) -> str:
            saved_calls.append(kwargs)
            return "prod-intoyou-1"

    execute = make_cabinet_product_research_executor(
        mq_submitter=None,
        skincare_cabinet_service=_FakeCabinetSvc(),
    )

    raw_private_tos = "https://mojing-device-photo.tos-cn-guangzhou.volces.com/app-chat/u1/lip.jpg"
    signed_tos = raw_private_tos + "?X-Tos-Signature=valid_sig"

    async def fake_fresh_dl(url: str, *, user_id: str | None = None, **_kw: Any) -> str:
        assert url == raw_private_tos
        assert user_id == "u-cab-1"
        return signed_tos

    async def fake_get_ok(_self: httpx.AsyncClient, url: str, **_kw: Any) -> httpx.Response:
        if url == raw_private_tos:
            return httpx.Response(403, content=b"AccessDenied")
        assert url == signed_tos
        return httpx.Response(200, content=b"\xff\xd8\xff\xe0fakejpeg")

    async def fake_post_ok(_self: httpx.AsyncClient, url: str, **_kw: Any) -> httpx.Response:
        assert "/api/v2/cabinet/recognize" in url
        return _json_response(
            200,
            {
                "ok": True,
                "data": {
                    "brand": "INTO YOU",
                    "product_name": "唇泥",
                    "core_ingredients": ["甘油", "熊果苷", "积雪草提取物"],
                    "core_efficacy": ["保湿"],
                },
            },
        )

    monkeypatch.setattr(img_dl_mod, "fresh_download_url", fake_fresh_dl)
    with (
        patch.object(httpx.AsyncClient, "get", fake_get_ok),
        patch.object(httpx.AsyncClient, "post", fake_post_ok),
    ):
        task_ok = TaskEnvelope(
            task_id="task-cab-ok-1",
            task_type="cabinet_product_research",
            tenant_key="u-cab-1",
            payload={
                "brand": "INTO YOU",
                "product_name": "唇泥",
                "imageUrl": raw_private_tos,
            },
            stream="cabinet_product",
        )
        res_ok = asyncio.run(execute(task_ok))

    assert res_ok.status == "succeeded"
    assert len(saved_calls) == 1
    assert "甘油" in saved_calls[0]["core_ingredients"]

    # Boundary: upstream 403 / 502 must NOT be silently swallowed into product_not_found
    async def fake_get_403(_self: httpx.AsyncClient, _url: str, **_kw: Any) -> httpx.Response:
        return httpx.Response(403, content=b"Forbidden")

    with patch.object(httpx.AsyncClient, "get", fake_get_403):
        task_403 = TaskEnvelope(
            task_id="task-cab-403",
            task_type="cabinet_product_research",
            tenant_key="u-cab-1",
            payload={
                "brand": "INTO YOU",
                "product_name": "唇泥",
                "imageUrl": raw_private_tos,
            },
            stream="cabinet_product",
        )
        res_403 = asyncio.run(execute(task_403))

    assert res_403.status == "failed"
    assert res_403.error != "product_not_found"
    assert "403" in str(res_403.error)


def test_outbox_dlq_payload_passes_real_kafka_adapter_header_validation() -> None:
    from Mojing.runtime.kafka.kafka_adapter import _headers
    from Mojing.runtime.outbox import OutboxDispatcher

    published: list[tuple[str, str, dict[str, Any]]] = []

    class _ValidatingPublisher:
        async def publish(self, payload: dict[str, Any], *, topic: str, key: str) -> None:
            headers = _headers(payload)
            assert headers["schema_version"] == "1.0"
            published.append((topic, key, payload))

    dispatcher = OutboxDispatcher(
        repo=_FakeRuntimeTaskRepo(_FakeDB()),  # type: ignore[arg-type]
        executors={},
        dlq_publisher=_ValidatingPublisher(),
    )
    env = TaskEnvelope(
        task_id="task-dlq-check-1",
        task_type="cabinet_product_research",
        tenant_key="u-1",
        session_key="main:s-1",
        trace_id="",  # Boundary: empty trace_id must still produce valid non-empty Kafka header
        payload={"brand": "X"},
        stream="cabinet_product",
    )
    asyncio.run(dispatcher._publish_dlq(env, "image_download_http_403"))
    assert len(published) == 1
    topic, _key, payload = published[0]
    assert topic.endswith(".dlq")
    assert payload["schema_version"] == "1.0"


def test_cold_path_and_deep_report_completion_fulfills_skin_diary_obligation() -> None:
    import json as _json
    from Mojing.agent.background.cold_path import ColdPathHook
    from Mojing.harness.hooks import TurnContext
    from Mojing.llm.messages import AssistantMessage
    from Mojing.runtime.obligations import (
        ACTION_GENERATE_SKIN_DIARY,
        DEPENDENCY_DEEP_REPORT_SUCCEEDED,
    )

    stored_obligations: list[dict[str, Any]] = []

    class _FakeObligationRepo:
        async def cancel_pending(self, **_kw: Any) -> int:
            return 0

        async def find_pending_action(self, **_kw: Any) -> dict[str, Any] | None:
            return None

        async def create_pending(self, **kw: Any) -> dict[str, Any]:
            rec = {
                "obligation_id": f"obl_{len(stored_obligations) + 1}",
                "status": "pending",
                **kw,
            }
            stored_obligations.append(rec)
            return rec

        async def list_pending_for_dependency(
            self, *, tenant_key: str, dependency_type: str
        ) -> list[dict[str, Any]]:
            return [
                r
                for r in stored_obligations
                if r["tenant_key"] == tenant_key
                and r["dependency_type"] == dependency_type
                and r["status"] == "pending"
            ]

        async def mark_dispatched_if_pending(
            self, *, obligation_id: str, dispatched_task_id: str
        ) -> bool:
            for r in stored_obligations:
                if r["obligation_id"] == obligation_id and r["status"] == "pending":
                    r["status"] = "dispatched"
                    r["dispatched_task_id"] = dispatched_task_id
                    return True
            return False

        async def revert_dispatched_to_pending(self, **_kw: Any) -> None:
            return None

    class _FakeTaskRepoForObl(_FakeRuntimeTaskRepo):
        async def find_latest_active_task_for(self, **kw: Any) -> dict[str, Any] | None:
            if kw.get("task_type") == "deep_research":
                return {"task_id": "task-dr-obl-1", "status": "running"}
            return None

    class _FakeColdLLM:
        async def ainvoke(self, _msgs: Any, **_kw: Any) -> AssistantMessage:
            return AssistantMessage(
                content=_json.dumps(
                    {
                        "obligations": [
                            {
                                "action_type": ACTION_GENERATE_SKIN_DIARY,
                                "dependency_type": DEPENDENCY_DEEP_REPORT_SUCCEEDED,
                                "evidence": {
                                    "user_request": "深度报告生成之后，给我生成肌肤日记吧",
                                    "agent_commitment": "等它完成后我会帮你生成肌肤日记的",
                                },
                            }
                        ],
                        "cancel": [],
                    },
                    ensure_ascii=False,
                )
            )

    obl_repo = _FakeObligationRepo()
    db = _FakeDB()
    task_repo = _FakeTaskRepoForObl(db)
    hook = ColdPathHook(
        llm=_FakeColdLLM(),  # type: ignore[arg-type]
        obligation_repo=obl_repo,  # type: ignore[arg-type]
        runtime_task_repo=task_repo,
    )
    ctx = TurnContext(
        tenant_key="00000000-0000-0000-0000-000000000001",
        session_key="main:chat_session_1",
        user_message="深度报告生成之后，给我生成肌肤日记吧",
        assistant_reply="深度报告还在生成中，等它完成后我会帮你生成肌肤日记的，你可以先耐心等一下哦。",
    )
    hook_res = asyncio.run(hook.on_turn_end(ctx))
    assert hook_res.status == "succeeded"
    assert len(stored_obligations) == 1
    assert stored_obligations[0]["payload"]["dependency_ref_id"] == "task-dr-obl-1"

    submitted_tasks: list[TaskEnvelope] = []
    dream_signals: list[dict[str, Any]] = []

    class _FakeRuntime:
        async def submit_task(self, task: TaskEnvelope, *, summary: str = "") -> str:
            del summary
            submitted_tasks.append(task)
            return f"q-{task.task_id}"

    class _FakeDreamWakeup:
        async def emit_business_signal(self, **kw: Any) -> str:
            dream_signals.append(kw)
            return "scheduled"

    execute = make_deep_research_executor(
        submitter=None,
        runtime_task_repo=task_repo,
        obligation_repo=obl_repo,
        runtime=_FakeRuntime(),
        dream_wakeup=_FakeDreamWakeup(),
    )

    async def fake_post(_self: httpx.AsyncClient, url: str, **_kw: Any) -> httpx.Response:
        if "/api/deep-report/generate" in url:
            return _json_response(
                200,
                {
                    "report_id": "rep-obl-1",
                    "status": "completed",
                    "summary": "个人护肤报告",
                    "content": "# 个人护肤方案报告",
                },
            )
        return _json_response(200, {"code": 0})

    async def fake_get(_self: httpx.AsyncClient, url: str, **_kw: Any) -> httpx.Response:
        if "/api/deep-report/reports/rep-obl-1" in url:
            return _json_response(
                200,
                {
                    "report_id": "rep-obl-1",
                    "status": "completed",
                    "summary": "个人护肤报告",
                    "content": "# 个人护肤方案报告",
                },
            )
        return _json_response(404, {})

    dr_task = TaskEnvelope(
        task_id="task-dr-obl-1",
        task_type="deep_research",
        tenant_key="00000000-0000-0000-0000-000000000001",
        session_key="main:chat_session_1",
        payload={
            "tenant_key": "00000000-0000-0000-0000-000000000001",
            "session_key": "main:chat_session_1",
        },
        stream="deep_research",
    )
    with (
        patch.object(httpx.AsyncClient, "post", fake_post),
        patch.object(httpx.AsyncClient, "get", fake_get),
    ):
        dr_res = asyncio.run(execute(dr_task))

    assert dr_res.status == "succeeded"
    assert len(submitted_tasks) == 1
    assert str(submitted_tasks[0].task_type) == "skin_diary_generation"
    assert (
        submitted_tasks[0].payload["generation_input"]["regeneration_reason"]
        == "user_requested_after_deep_report"
    )
    assert stored_obligations[0]["status"] == "dispatched"
    assert len(dream_signals) == 1
    assert dream_signals[0]["signal_type"] == "deep_report_completed"

    # 幂等边界：同一深度报告重复完成不会二次派发肌肤日记
    with (
        patch.object(httpx.AsyncClient, "post", fake_post),
        patch.object(httpx.AsyncClient, "get", fake_get),
    ):
        asyncio.run(execute(dr_task))
    assert len(submitted_tasks) == 1

    # 无活跃深度报告负向边界：不能创建悬空的 deep_report_succeeded 待办
    class _EmptyTaskRepo(_FakeRuntimeTaskRepo):
        async def find_latest_active_task_for(self, **_kw: Any) -> None:
            return None

        async def find_latest_task_for(self, **_kw: Any) -> None:
            return None

    empty_obl_repo = _FakeObligationRepo()
    empty_hook = ColdPathHook(
        llm=_FakeColdLLM(),  # type: ignore[arg-type]
        obligation_repo=empty_obl_repo,  # type: ignore[arg-type]
        runtime_task_repo=_EmptyTaskRepo(db),
    )
    stored_before = len(stored_obligations)
    empty_res = asyncio.run(empty_hook.on_turn_end(ctx))
    assert empty_res.status == "noop"
    assert len(stored_obligations) == stored_before


def test_image_upload_turn_redis_quota_empty_query_and_dupe_loop_synthesis() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from Mojing.llm.messages import AssistantMessageChunk
    from Mojing.runtime.session_loop import DoneEvent, ErrorEvent, MojingSessionLoop
    from Mojing.runtime.tool_runtime.registry_factory import MojingToolRegistryFactory
    from Mojing.tools.base import Tool, ToolResult
    from Mojing.tools.deep_research import DeepResearchTool
    from Mojing.tools.registry import ToolRegistry

    # 1. MojingToolRegistryFactory 必须接收真实 redis_client，不能从 PostgresRuntimeTaskRepo._redis 读到 None 误判次数用完
    redis_counts: dict[str, int] = {}

    class _FakeRedis:
        async def incr(self, key: str) -> int:
            redis_counts[key] = redis_counts.get(key, 0) + 1
            return redis_counts[key]

        async def expire(self, _key: str, _ttl: int) -> bool:
            return True

        async def decr(self, key: str) -> int:
            redis_counts[key] = max(0, redis_counts.get(key, 0) - 1)
            return redis_counts[key]

    factory = MojingToolRegistryFactory(
        base_registry=ToolRegistry(),
        document_repo=SimpleNamespace(get=AsyncMock(return_value="")),  # type: ignore[arg-type]
        image_repo=SimpleNamespace(get_latest_job=AsyncMock(return_value=None)),  # type: ignore[arg-type]
        runtime_task_repo=SimpleNamespace(find_latest_task_for=AsyncMock(return_value=None)),  # type: ignore[arg-type]
        skin_profile_repo=SimpleNamespace(get_latest=AsyncMock(return_value=None)),  # type: ignore[arg-type]
        redis_client=_FakeRedis(),
    )
    lifecycle = factory.make_tool_lifecycle()
    img_gate = next(h for h in lifecycle.before_tool_hooks if type(h).__name__ == "ImageAnalysisGate")
    dec = asyncio.run(img_gate._readiness.check_analyze_image_submission("00000000-0000-0000-0000-000000000001"))
    assert dec.allowed is True, f"expected allowed=True when Redis has quota, got {dec}"

    # 2. 纯发图回合 query="" 时 DeepResearchTool.prepare_task 不能报 missing user context
    dr_tool = DeepResearchTool(
        document_repo=SimpleNamespace(get=AsyncMock(return_value="# 用户档案")),  # type: ignore[arg-type]
        image_repo=None,
        runtime_task_repo=None,
        skin_profile_repo=None,
    )
    env_or_res = asyncio.run(
        dr_tool.prepare_task(
            tenant_key="00000000-0000-0000-0000-000000000001",
            session_key="main:chat_session_1",
            query="",
            message_id="msg-img-only-1",
        )
    )
    assert isinstance(env_or_res, TaskEnvelope), f"expected TaskEnvelope on empty query image turn, got {env_or_res}"

    # 3. 即使模型在单轮内顽固连续重复调用同一工具，也应强制做无工具收尾回复，严禁向用户吐出「检测到连续重复调用工具且状态未发生变化，已触发熔断。」
    class _StubTool(Tool):
        name = "deep_research"
        description = "submit deep report"

        async def execute(self, **_kw: Any) -> ToolResult:
            return ToolResult(ok=False, content='{"ok": false, "reason": "image_analysis_running"}')

    class _StubbornLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def astream(self, _msgs: list[Any], *, tools: Any = None, **_kw: Any):
            self.calls += 1
            if tools:
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {"id": f"c_{self.calls}", "name": "deep_research", "args": "{}", "index": 0}
                    ],
                )
            else:
                yield AssistantMessageChunk(
                    content="收到照片啦，正在先为你做基础测肤分析，完成后会继续推进深度报告哦～"
                )

    reg = ToolRegistry()
    reg.register(_StubTool())
    loop = MojingSessionLoop(
        llm=_StubbornLLM(),
        context_builder=None,
        tool_registry=reg,
        max_iterations=6,
    )

    async def _collect_loop() -> tuple[list[str], str]:
        errs: list[str] = []
        done_txt = ""
        async for ev in loop.run(""):
            if isinstance(ev, ErrorEvent):
                errs.append(ev.message)
            elif isinstance(ev, DoneEvent):
                done_txt = ev.result
        return errs, done_txt

    errors, final_reply = asyncio.run(_collect_loop())
    assert errors == [], f"unexpected ErrorEvent exposed to user: {errors}"
    assert "收到照片啦" in final_reply


def test_background_dispatched_tasks_project_task_card_and_preserve_origin_session() -> None:
    from Mojing.runtime.services import RuntimeServices
    from Mojing.runtime.task_types import MojingTaskType
    from Mojing.storage.session_repo import SessionRepository

    projected: list[TaskEnvelope] = []

    async def _fake_projector(task: TaskEnvelope) -> None:
        projected.append(task)

    class _FakeQueue:
        async def enqueue(self, _task: TaskEnvelope) -> str:
            return "q-1"

    rt = RuntimeServices(
        task_queue=_FakeQueue(),  # type: ignore[arg-type]
        task_card_projector=_fake_projector,
    )
    rt.set_outbox_handler(task_types=frozenset({MojingTaskType.DEEP_RESEARCH, MojingTaskType.SKIN_DIARY_GENERATION}))

    # 1. Obligation-dispatched deep_research MUST project a task card before outbox runs
    obl_dr = TaskEnvelope(
        task_id="obl_dr_card_1",
        task_type=MojingTaskType.DEEP_RESEARCH,
        tenant_key="u-card-1",
        session_key="deep_report:u-card-1",
        payload={
            "tenant_key": "u-card-1",
            "origin_session_key": "main:chat_session_real_1",
            "source": "obligation",
        },
        stream="deep_research",
        service_role="mojing:obligation-dispatch",
    )
    asyncio.run(rt.submit_task(obl_dr))
    assert len(projected) == 1
    assert projected[0].task_id == "obl_dr_card_1"

    # 2. skin_profile_sync-dispatched skin_diary_generation MUST project a task card
    sync_sd = TaskEnvelope(
        task_id="sync_sd_card_1",
        task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        tenant_key="u-card-1",
        session_key="skin_diary:u-card-1",
        payload={
            "tenant_key": "u-card-1",
            "origin_session_key": "main:chat_session_real_1",
            "source": "skin_profile_sync",
        },
        stream="skin_diary",
    )
    asyncio.run(rt.submit_task(sync_sd))
    assert len(projected) == 2

    # 3. Direct chat tool call MUST NOT double-project (SSE already carries business_event)
    chat_dr = TaskEnvelope(
        task_id="chat_dr_card_1",
        task_type=MojingTaskType.DEEP_RESEARCH,
        tenant_key="u-card-1",
        session_key="deep_report:u-card-1",
        payload={"tenant_key": "u-card-1", "source": "deep_report_subagent"},
        stream="deep_research",
        service_role="mojing:deep-research",
    )
    asyncio.run(rt.submit_task(chat_dr))
    assert len(projected) == 2

    # 4. SessionRepository.get_backend_delivery_target falls back to latest main:% route
    class _FakeConn:
        def __init__(self) -> None:
            self.calls = 0

        async def fetchrow(self, _sql: str, *_args: Any):
            self.calls += 1
            if self.calls == 1:
                return None
            return {
                "external_user_id": "u-card-1",
                "external_session_id": "chat_session_real_1",
            }

    class _FakeSessDB:
        def __init__(self) -> None:
            self.conn = _FakeConn()

        def acquire(self):
            conn = self.conn

            class _Ctx:
                async def __aenter__(self):
                    return conn

                async def __aexit__(self, *_a):
                    return False

            return _Ctx()

    repo = SessionRepository(_FakeSessDB())  # type: ignore[arg-type]
    target = asyncio.run(
        repo.get_backend_delivery_target(
            tenant_key="u-card-1", session_key="main:u-card-1"
        )
    )
    assert target == {
        "external_user_id": "u-card-1",
        "external_session_id": "chat_session_real_1",
    }


def test_mutate_skincare_cabinet_delete_and_replace_resolve_by_name_when_product_id_omitted() -> None:
    import json as _json
    from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool

    class _NameAwareCabinetRepo:
        def __init__(self) -> None:
            self.items = [
                {
                    "id": "cab_yxj_06",
                    "product_id": "cab_yxj_06",
                    "brand": "安热沙",
                    "product_name": "水能户外清透防晒乳",
                    "in_cabinet": 1,
                },
                {
                    "id": "cab_yxj_03",
                    "product_id": "cab_yxj_03",
                    "brand": "理肤泉",
                    "product_name": "B5多效修复霜",
                    "in_cabinet": 1,
                },
            ]

        async def get(self, *, product_id: Any, user_id: str) -> dict[str, Any] | None:
            del user_id
            for item in self.items:
                if str(item["id"]) == str(product_id):
                    return item
            return None

        async def list_by_cabinet_scope(
            self, *, user_id: str, scope: str = "in_cabinet", limit: int = 20
        ) -> list[dict[str, Any]]:
            del user_id, scope, limit
            return list(self.items)

    db = _FakeDB()
    tool = MutateSkincareCabinetTool(cabinet_repo=_NameAwareCabinetRepo(), db=db)

    del_res = asyncio.run(
        tool.execute(
            action="delete",
            product_id="",
            brand="",
            product_name="安热沙 水能户外清透防晒乳",
            reason="产品已用完",
            tenant_key="a5a25557-7750-4b20-91cf-cb20f4c621b3",
            prompt_surface="app",
            user_confirmed=False,
        )
    )
    del_payload = _json.loads(del_res.content)
    assert del_payload["ok"] is True
    assert del_payload["approval_id"] == "skincare_cabinet:delete:cab_yxj_06"
    assert del_payload["card"]["card_id"] == "skincare_cabinet:delete:cab_yxj_06"
    assert del_payload["card"]["card_kind"] == "decision"

    rep_res = asyncio.run(
        tool.execute(
            action="replace",
            product_id="",
            old_product_name="理肤泉 B5多效修复霜",
            new_brand="薇诺娜",
            new_product_name="舒敏保湿特护霜",
            reason="换季更换",
            tenant_key="a5a25557-7750-4b20-91cf-cb20f4c621b3",
            prompt_surface="app",
            user_confirmed=False,
        )
    )
    rep_payload = _json.loads(rep_res.content)
    assert rep_payload["ok"] is True
    assert rep_payload["approval_id"] == "skincare_cabinet:replace:cab_yxj_03"
    assert rep_payload["card"]["card_id"] == "skincare_cabinet:replace:cab_yxj_03"








