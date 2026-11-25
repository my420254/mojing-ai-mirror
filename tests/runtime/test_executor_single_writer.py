"""Task 2 TDD tests: Outbox Single-Writer executors & fail-closed MQ submission (no silent local fallback)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from Mojing.runtime.executors.deep_report import make_deep_research_executor
from Mojing.runtime.executors.skin_diary import make_skin_diary_generation_executor
from Mojing.runtime.executors.skincare_cabinet import make_cabinet_product_research_executor
from Mojing.runtime.outbox import OutboxDispatcher
from Mojing.runtime.task_protocol import TaskEnvelope


@pytest.mark.asyncio
async def test_all_three_executors_fail_closed_when_mq_submit_raises_and_never_touch_repo():
    repo = AsyncMock()
    broken_mq = AsyncMock()
    broken_mq.submit.side_effect = RuntimeError("kafka broker unreachable")

    dr_env = TaskEnvelope(
        task_id="t-dr-1",
        task_type="deep_research",
        stream="default",
        tenant_key="u-1",
        session_key="s-1",
        payload={"topic": "屏障修护"},
    )
    dr_res = await make_deep_research_executor(submitter=broken_mq, runtime_task_repo=repo)(dr_env)
    assert dr_res.status == "failed"
    assert dr_res.details.get("retryable") is True
    assert dr_res.details.get("error_code") == "MQ_SUBMIT_FAILED"

    cab_env = TaskEnvelope(
        task_id="t-cab-1",
        task_type="cabinet_product_research",
        stream="default",
        tenant_key="u-1",
        session_key="s-1",
        payload={"brand": "CeraVe", "product_name": "PM乳"},
    )
    cab_svc = AsyncMock()
    cab_res = await make_cabinet_product_research_executor(
        mq_submitter=broken_mq,
        skincare_cabinet_service=cab_svc,
        runtime_task_repo=repo,
    )(cab_env)
    assert cab_res.status == "failed"
    assert cab_res.details.get("retryable") is True
    cab_svc.save_researched_product.assert_not_called()

    diary_env = TaskEnvelope(
        task_id="t-diary-1",
        task_type="skin_diary_generation",
        stream="default",
        tenant_key="u-1",
        session_key="s-1",
        payload={"diary_date": "2026-11-19"},
    )
    diary_gen = AsyncMock(side_effect=AssertionError("must not fall back to local generation when MQ fails"))
    diary_res = await make_skin_diary_generation_executor(
        mq_submitter=broken_mq,
        runtime_task_repo=repo,
        diary_generator=diary_gen,
    )(diary_env)
    assert diary_res.status == "failed"
    assert diary_res.details.get("retryable") is True
    diary_gen.assert_not_called()

    repo.mark_succeeded.assert_not_called()
    repo.mark_failed.assert_not_called()


@pytest.mark.asyncio
async def test_deep_report_and_cabinet_local_executors_delegate_single_write_to_outbox_dispatcher():
    repo = AsyncMock()
    cab_svc = AsyncMock()
    cab_svc.save_researched_product.return_value = "prod-42"

    cab_exec = make_cabinet_product_research_executor(
        mq_submitter=None,
        skincare_cabinet_service=cab_svc,
        runtime_task_repo=repo,
    )
    cab_record = {
        "task_id": "t-cab-local",
        "task_type": "cabinet_product_research",
        "tenant_key": "u-1",
        "session_key": "s-1",
        "payload_json": {
            "brand": "CeraVe",
            "product_name": "PM乳",
            "core_ingredients": ["神经酰胺", "烟酰胺"],
        },
        "attempt": 1,
        "max_attempts": 3,
    }
    dispatcher = OutboxDispatcher(repo=repo, executors={"cabinet_product_research": cab_exec})
    ok = await dispatcher.dispatch_record(cab_record)
    assert ok is True
    # Single writer: repo.mark_succeeded called EXACTLY ONCE (by OutboxDispatcher, not executor)
    assert repo.mark_succeeded.await_count == 1
    call_kwargs = repo.mark_succeeded.await_args.kwargs
    assert call_kwargs["business_ref_type"] == "skincare_cabinet_product"
    assert call_kwargs["business_ref_id"] == "prod-42"
    assert call_kwargs["output_json"]["skincareCabinet"]["business_ref_id"] == "prod-42"

    repo.reset_mock()
    dr_exec = make_deep_research_executor(submitter=None, runtime_task_repo=repo)
    dr_record = {
        "task_id": "t-dr-local",
        "task_type": "deep_research",
        "tenant_key": "u-1",
        "session_key": "s-1",
        "payload_json": {
            "topic": "屏障修护",
            "user_md": "# 用户档案",
            "source_image_url": "https://example.com/face.jpg",
            "image_analysis_task_id": "sa-01",
        },
        "attempt": 1,
        "max_attempts": 3,
    }
    dispatcher.register_executor("deep_research", dr_exec)
    mock_post_resp = SimpleNamespace(
        status_code=200,
        content='{"report_id":"dr-99","status":"completed","summary":"报告已完成"}'.encode("utf-8"),
        json=lambda: {"report_id": "dr-99", "status": "completed", "summary": "报告已完成"},
    )
    mock_get_resp = SimpleNamespace(
        status_code=200,
        json=lambda: {"report_id": "dr-99", "status": "completed", "summary": "报告已完成"},
    )
    with (
        patch("httpx.AsyncClient.post", AsyncMock(return_value=mock_post_resp)),
        patch("httpx.AsyncClient.get", AsyncMock(return_value=mock_get_resp)),
    ):
        ok_dr = await dispatcher.dispatch_record(dr_record)
    assert ok_dr is True
    assert repo.mark_succeeded.await_count == 1
    dr_kwargs = repo.mark_succeeded.await_args.kwargs
    assert dr_kwargs["business_ref_type"] == "deep_report_result"
    assert dr_kwargs["business_ref_id"] == "dr-99"
    assert dr_kwargs["output_json"]["deepResearch"]["business_ref_id"] == "dr-99"


@pytest.mark.asyncio
async def test_outbox_routes_exhausted_mq_failure_to_dlq():
    repo = AsyncMock()
    dlq = SimpleNamespace(publish=AsyncMock())
    broken_mq = AsyncMock()
    broken_mq.submit.side_effect = RuntimeError("kafka timeout")
    dr_exec = make_deep_research_executor(submitter=broken_mq, runtime_task_repo=repo)
    dispatcher = OutboxDispatcher(repo=repo, executors={"deep_research": dr_exec}, dlq_publisher=dlq)
    ok = await dispatcher.dispatch_record(
        {
            "task_id": "t-dr-dlq",
            "task_type": "deep_research",
            "tenant_key": "u-1",
            "session_key": "s-1",
            "payload_json": {"topic": "抗老"},
            "attempt": 3,
            "max_attempts": 3,
        }
    )
    assert ok is False
    assert repo.mark_failed.await_count == 1
    assert dlq.publish.await_count == 1
    assert dlq.publish.await_args.kwargs["topic"] == "deep_research.dlq"
