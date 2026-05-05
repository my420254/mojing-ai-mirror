from __future__ import annotations

import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from simpleclaw.harness.lifecycle import ToolInvocationContext
from simpleclaw.core.messages import ToolCall

from Mojing.harness.readiness import DeepReportReadiness, HistoricalImageReadiness
from Mojing.harness.tool_gates import DeepReportGate, HistoricalImageGate


class _DocRepo:
    def __init__(self, content: str, updated_at: str = "2026-05-03 00:00:00") -> None:
        self.content = content
        self.updated_at = updated_at

    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key, doc_name
        return self.content

    async def get_metadata(self, tenant_key: str, doc_name: str) -> dict:
        del tenant_key, doc_name
        return {"updated_at": self.updated_at, "content_hash": "hash-1"}


class _ImageRepo:
    def __init__(self, latest_time: datetime | None, latest_record: dict | None = None) -> None:
        self.latest_time = latest_time
        self.latest_record = latest_record
        self.record_calls: list[tuple[str, list[str]]] = []

    async def get_latest_time(self, tenant_key: str) -> datetime | None:
        del tenant_key
        return self.latest_time

    async def find_latest_job(self, tenant_key: str) -> dict | None:
        del tenant_key
        if self.latest_record is not None:
            return self.latest_record
        if self.latest_time is None:
            return None
        return {
            "job_id": "image-job-1",
            "image_ref": "https://example.com/face.png",
            "status": "user_md_synced",
            "created_at": self.latest_time,
            "updated_at": self.latest_time,
        }

    async def get_latest_record_excluding(self, tenant_key: str, exclude_refs: list[str] | None = None) -> dict | None:
        self.record_calls.append((tenant_key, list(exclude_refs or [])))
        return self.latest_record


class _TaskRepo:
    def __init__(self, tasks: dict[str, dict] | None = None) -> None:
        self.tasks = tasks or {}

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str) -> dict | None:
        del tenant_key
        return self.tasks.get(task_type)


class _ReportRepo:
    def __init__(self, latest: dict | None = None) -> None:
        self.latest = latest

    async def find_latest(self, tenant_key: str) -> dict | None:
        del tenant_key
        return self.latest


def _today_utc_naive() -> datetime:
    local = datetime.now(ZoneInfo("Asia/Shanghai")).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    return local.astimezone(timezone.utc).replace(tzinfo=None)


class DeepReportReadinessTest(unittest.IsolatedAsyncioTestCase):
    async def test_requires_photo_when_no_image_exists(self) -> None:
        service = DeepReportReadiness(
            document_repo=_DocRepo("## Learned Skin Profile\n- acne: mild"),
            image_repo=_ImageRepo(None),
            runtime_task_repo=_TaskRepo(),
            deep_report_repo=_ReportRepo(),
        )

        decision = await service.check_deep_report("tenant-1")

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "need_photo")

    async def test_allows_when_fresh_image_and_profile_are_ready(self) -> None:
        service = DeepReportReadiness(
            document_repo=_DocRepo("## Learned Skin Profile\n- acne: mild"),
            image_repo=_ImageRepo(_today_utc_naive()),
            runtime_task_repo=_TaskRepo({"image_analysis": {"status": "succeeded"}}),
            deep_report_repo=_ReportRepo(),
        )

        decision = await service.check_deep_report("tenant-1")

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason, "ready")

    async def test_allows_when_user_md_changed_after_latest_report_without_learned_profile(self) -> None:
        service = DeepReportReadiness(
            document_repo=_DocRepo(
                "## Basic Profile\n- user says dark circles feel worse lately",
                updated_at="2026-05-03 10:00:00",
            ),
            image_repo=_ImageRepo(datetime(2026, 5, 2, 10, 0, 0)),
            runtime_task_repo=_TaskRepo({"image_analysis": {"status": "succeeded"}}),
            deep_report_repo=_ReportRepo({"report_id": "r1", "create_time": "2026-05-02 10:00:00"}),
        )

        decision = await service.check_deep_report("tenant-1")

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason, "ready")

    async def test_profile_not_ready_message_prefers_normal_chat(self) -> None:
        service = DeepReportReadiness(
            document_repo=_DocRepo("## Basic Profile\n- no learned skin profile yet"),
            image_repo=_ImageRepo(_today_utc_naive()),
            runtime_task_repo=_TaskRepo({"image_analysis": {"status": "succeeded"}}),
            deep_report_repo=_ReportRepo(),
        )

        decision = await service.check_deep_report("tenant-1")

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "profile_not_ready")
        self.assertIn("正常陪用户聊天", decision.message_focus)

    async def test_gate_dedupes_when_report_is_running(self) -> None:
        service = DeepReportReadiness(
            document_repo=_DocRepo("## Learned Skin Profile\n- acne: mild"),
            image_repo=_ImageRepo(_today_utc_naive()),
            runtime_task_repo=_TaskRepo({
                "image_analysis": {"status": "succeeded"},
                "deep_research": {"status": "triggered", "task_id": "task-1"},
            }),
            deep_report_repo=_ReportRepo(),
        )
        gate = DeepReportGate(service)
        ctx = ToolInvocationContext(
            call=ToolCall(id="1", name="deep_report_chat", arguments={}),
            tool=None,
            tool_name="deep_report_chat",
            params={},
            tenant_key="tenant-1",
        )

        decision = await gate.before_tool(ctx)

        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "deduped")
        self.assertEqual(decision.reason, "deep_report_running")

    async def test_historical_image_readiness_denies_when_no_history_image_exists(self) -> None:
        image_repo = _ImageRepo(None)
        service = HistoricalImageReadiness(image_repo=image_repo)

        decision = await service.check_historical_image(
            "tenant-1",
            exclude_refs=["https://example.com/current.png"],
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "no_previous_image")
        self.assertEqual(image_repo.record_calls, [("tenant-1", ["https://example.com/current.png"])])

    async def test_historical_image_gate_allows_when_history_image_exists(self) -> None:
        service = HistoricalImageReadiness(
            image_repo=_ImageRepo(None, latest_record={"image_ref": "https://example.com/history.png"})
        )
        gate = HistoricalImageGate(service)
        ctx = ToolInvocationContext(
            call=ToolCall(id="1", name="fetch_latest_image", arguments={}),
            tool=None,
            tool_name="fetch_latest_image",
            params={},
            tenant_key="tenant-1",
        )

        decision = await gate.before_tool(ctx)

        self.assertIsNone(decision)

    async def test_historical_image_gate_returns_deferred_when_no_history_image_exists(self) -> None:
        service = HistoricalImageReadiness(image_repo=_ImageRepo(None))
        gate = HistoricalImageGate(service)
        ctx = ToolInvocationContext(
            call=ToolCall(id="1", name="fetch_latest_image", arguments={}),
            tool=None,
            tool_name="fetch_latest_image",
            params={},
            tenant_key="tenant-1",
        )

        decision = await gate.before_tool(ctx)

        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "no_history_image")
        self.assertEqual(decision.action, "deferred")


if __name__ == "__main__":
    unittest.main()
