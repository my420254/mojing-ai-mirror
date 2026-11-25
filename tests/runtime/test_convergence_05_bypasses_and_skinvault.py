"""Ticket 05 TDD: 清退本地旁路、修复 SkinVault 空壳入柜、清净 user_skin_history、统一五维名称。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient


def test_g_eng_01_internal_deep_report_regenerate_retired(monkeypatch) -> None:
    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "test-internal-token")
    from Mojing.api.server import app

    with patch(
        "Mojing.subagent.deep_report.pipeline.run_deep_research_pipeline",
        side_effect=AssertionError("must never invoke local deep_report pipeline"),
    ):
        client = TestClient(app)
        resp = client.post(
            "/internal/deep-report/regenerate",
            headers={"X-Mojing-Internal-Token": "test-internal-token"},
            json={
                "user_id": "00000000-0000-0000-0000-000000000001",
                "topic": "屏障修护",
            },
        )
    assert resp.status_code == 410


def test_g_eng_02_internal_cabinet_recognize_retired(monkeypatch) -> None:
    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "test-internal-token")
    from Mojing.api.server import app

    with patch(
        "Mojing.api.routes.cabinet._make_cabinet_llm",
        side_effect=AssertionError("must never invoke local VLM cabinet recognize"),
    ):
        client = TestClient(app)
        resp = client.post(
            "/internal/cabinet/recognize",
            headers={"X-Mojing-Internal-Token": "test-internal-token"},
            json={
                "user_id": "00000000-0000-0000-0000-000000000001",
                "image_base64": "AAAA",
                "mime_type": "image/jpeg",
            },
        )
    assert resp.status_code == 410


def test_g_eng_03_skinvault_research_rejects_empty_ingredients_and_unknown_product() -> None:
    from Mojing.runtime.executors.skincare_cabinet import (
        make_cabinet_product_research_executor,
    )
    from Mojing.runtime.task_protocol import TaskEnvelope

    svc = SimpleNamespace(
        save_researched_product=AsyncMock(return_value="prod-should-not-exist")
    )
    execute = make_cabinet_product_research_executor(
        mq_submitter=None,
        skincare_cabinet_service=svc,
    )

    task = TaskEnvelope(
        task_id="task-cab-nonexistent-1",
        task_type="cabinet_product_research",
        payload={
            "tenant_key": "00000000-0000-0000-0000-000000000001",
            "brand": "虚构品牌XYZ",
            "product_name": "不存在的神仙水999",
        },
        stream="cabinet_product",
        tenant_key="00000000-0000-0000-0000-000000000001",
    )

    with patch(
        "Mojing.runtime.executors.skincare_cabinet._lookup_skinvault_product",
        new=AsyncMock(return_value=None),
    ):
        res = asyncio.run(execute(task))

    assert res.status == "failed"
    assert res.error == "product_not_found"
    svc.save_researched_product.assert_not_awaited()


def test_g_eng_02_search_skincare_knowledge_disallows_user_skin_history() -> None:
    from pydantic import ValidationError
    from Mojing.tools.search_skincare_knowledge import SearchSkincareKnowledgeArgs

    try:
        SearchSkincareKnowledgeArgs(query="泛红", category="user_skin_history")  # type: ignore[arg-type]
    except ValidationError:
        return
    raise AssertionError("SearchSkincareKnowledgeArgs must reject category='user_skin_history'")


def test_g_eng_04_five_dim_names_unified_in_miniprogram() -> None:
    expected = ["匀净度", "水油平衡", "纹理细腻度", "紧致抗老度", "屏障健康度"]
    repo_root = Path(__file__).resolve().parents[3]
    growth_js = (
        repo_root
        / "MagicMirrorFrontEndV2"
        / "miniprogram"
        / "components"
        / "biz"
        / "growth-tracking"
        / "index.js"
    ).read_text(encoding="utf-8")
    mock_ts = (
        repo_root
        / "MagicMirrorFrontEndV2"
        / "miniprogram"
        / "mocks"
        / "local-private-mock.ts"
    ).read_text(encoding="utf-8")

    for dim in expected:
        assert dim in growth_js, f"growth-tracking/index.js missing {dim}"
        assert dim in mock_ts, f"local-private-mock.ts missing {dim}"
