"""Outbox Single-Writer executors & fail-closed Kafka MQ submission (no local HTTP fallback)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from Mojing.runtime.executors.deep_report import make_deep_research_executor
from Mojing.runtime.executors.skin_analysis import make_image_analysis_executor
from Mojing.runtime.executors.skin_diary import make_skin_diary_generation_executor
from Mojing.runtime.executors.skincare_cabinet import make_cabinet_product_research_executor
from Mojing.runtime.outbox import OutboxDispatcher
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


@pytest.mark.asyncio
async def test_all_four_executors_fail_closed_when_mq_submit_raises_and_never_touch_repo():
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
    dr_res = await make_deep_research_executor(submitter=broken_mq)(dr_env)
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
    cab_res = await make_cabinet_product_research_executor(mq_submitter=broken_mq)(cab_env)
    assert cab_res.status == "failed"
    assert cab_res.details.get("retryable") is True
    assert cab_res.details.get("error_code") == "MQ_SUBMIT_FAILED"

    diary_env = TaskEnvelope(
        task_id="t-diary-1",
        task_type="skin_diary_generation",
        stream="default",
        tenant_key="u-1",
        session_key="s-1",
        payload={"diary_date": "2026-11-19"},
    )
    diary_res = await make_skin_diary_generation_executor(mq_submitter=broken_mq)(diary_env)
    assert diary_res.status == "failed"
    assert diary_res.details.get("retryable") is True
    assert diary_res.details.get("error_code") == "MQ_SUBMIT_FAILED"

    img_env = TaskEnvelope(
        task_id="t-img-1",
        task_type="image_analysis",
        stream="default",
        tenant_key="u-1",
        session_key="s-1",
        payload={"job_id": "job-1"},
    )
    img_res = await make_image_analysis_executor(mq_submitter=broken_mq)(img_env)
    assert img_res.status == "failed"
    assert img_res.details.get("retryable") is True
    assert img_res.details.get("error_code") == "MQ_SUBMIT_FAILED"

    repo.mark_succeeded.assert_not_called()
    repo.mark_failed.assert_not_called()


@pytest.mark.asyncio
async def test_all_four_executors_fail_with_mq_unconfigured_when_submitter_is_none():
    img_repo = AsyncMock()
    dr_res = await make_deep_research_executor(submitter=None)(
        TaskEnvelope(task_id="t1", task_type="deep_research", stream="default", tenant_key="u-1", payload={})
    )
    cab_res = await make_cabinet_product_research_executor(mq_submitter=None)(
        TaskEnvelope(task_id="t2", task_type="cabinet_product_research", stream="default", tenant_key="u-1", payload={})
    )
    diary_res = await make_skin_diary_generation_executor(mq_submitter=None)(
        TaskEnvelope(task_id="t3", task_type="skin_diary_generation", stream="default", tenant_key="u-1", payload={})
    )
    img_res = await make_image_analysis_executor(image_repo=img_repo, mq_submitter=None)(
        TaskEnvelope(
            task_id="t4",
            task_type="image_analysis",
            stream="default",
            tenant_key="u-1",
            payload={"job_id": "job-missing-mq"},
        )
    )

    for res in (dr_res, cab_res, diary_res, img_res):
        assert res.status == "failed"
        assert res.details.get("error_code") == "MQ_UNCONFIGURED"
        assert res.details.get("retryable") is False
    img_repo.mark_failed.assert_awaited_once()


@pytest.mark.asyncio
async def test_outbox_routes_exhausted_mq_failure_to_dlq():
    repo = AsyncMock()
    dlq = SimpleNamespace(publish=AsyncMock())
    broken_mq = AsyncMock()
    broken_mq.submit.side_effect = RuntimeError("kafka timeout")
    dr_exec = make_deep_research_executor(submitter=broken_mq)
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


@pytest.mark.asyncio
async def test_outbox_single_writer_marks_succeeded_after_kafka_submit():
    repo = AsyncMock()
    ok_mq = AsyncMock()
    ok_mq.submit.return_value = TaskExecutionResult.succeeded(
        summary="queued to kafka",
        details={"msg_id": "msg-1"},
    )
    dr_exec = make_deep_research_executor(submitter=ok_mq)
    dispatcher = OutboxDispatcher(repo=repo, executors={"deep_research": dr_exec})
    ok = await dispatcher.dispatch_record(
        {
            "task_id": "t-dr-ok",
            "task_type": "deep_research",
            "tenant_key": "u-1",
            "session_key": "s-1",
            "payload_json": {"topic": "屏障修护"},
            "attempt": 1,
            "max_attempts": 3,
        }
    )
    assert ok is True
    assert repo.mark_succeeded.await_count == 1
