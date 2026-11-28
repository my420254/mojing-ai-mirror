"""工单 13 TDD：深度报告进度通过 Go 内部投影接口同步 & skin_analyses 空评分安全入库。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from Mojing.runtime.executors.deep_report import (
    _ensure_external_skin_analysis,
    _update_backend_task,
)


@pytest.mark.asyncio
async def test_update_backend_task_posts_progress_to_go_internal_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BACKEND_API_BASE_URL", "http://127.0.0.1:8011")
    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "test-proj-token")

    posted: list[tuple[str, dict, dict]] = []

    class _FakeResp:
        status_code = 200
        content = b'{"code":0}'

    class _FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, *, json: dict, headers: dict):
            posted.append((url, json, headers))
            return _FakeResp()

    db = MagicMock()
    conn = AsyncMock()
    db.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    db.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

    with patch("Mojing.runtime.executors.deep_report.httpx.AsyncClient", _FakeClient):
        await _update_backend_task(
            db,
            "task-dr-13",
            status="progress",
            stage="deep_content",
            progress_percent=60,
        )

    assert len(posted) == 1
    url, body, headers = posted[0]
    assert url == "http://127.0.0.1:8011/internal/agent/tasks/task-dr-13/progress"
    assert body["status"] == "progress"
    assert body["stage"] == "deep_content"
    assert body["progress_percent"] == 60
    assert headers.get("Authorization") == "Bearer test-proj-token"


@pytest.mark.asyncio
async def test_ensure_external_skin_analysis_omits_null_overall_score() -> None:
    executed_sql: list[str] = []

    class _Conn:
        async def execute(self, sql: str, *args):
            executed_sql.append(sql)

    db = MagicMock()
    db.acquire.return_value.__aenter__ = AsyncMock(return_value=_Conn())
    db.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

    client = MagicMock()
    client.get = AsyncMock(return_value=MagicMock(status_code=404))
    client.post = AsyncMock(
        return_value=MagicMock(
            status_code=200,
            content=b'{"service_contents":[{"content":{"summary":"ok"},"formatted_object_refs":[]}]}',
            json=MagicMock(
                return_value={
                    "service_contents": [
                        {"content": {"summary": "ok"}, "formatted_object_refs": []}
                    ]
                }
            ),
        )
    )
    res = await _ensure_external_skin_analysis(
        client,
        db=db,
        task_id="task-dr-13",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        source_image_url="https://cdn.example.com/face.jpg",
        image_analysis_task_id="sa-live-13",
        topic="综合肤质",
    )

    assert res == "sa-live-task-dr-13"
    assert executed_sql
    insert_sql = executed_sql[0]
    assert "COALESCE($6, 0)" in insert_sql or "overall_score" not in insert_sql.split("VALUES")[0]
