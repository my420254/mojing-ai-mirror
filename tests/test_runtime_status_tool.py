from __future__ import annotations

import json
import unittest

from Mojing.tools.runtime_status import CheckRuntimeStatusTool


class _RuntimeTaskRepo:
    def __init__(self, by_type=None, recent=None) -> None:
        self.by_type = by_type or {}
        self.recent = recent or []

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        del tenant_key
        return self.by_type.get(str(task_type))

    async def list_recent(self, *, tenant_key: str = "", limit: int = 20):
        del tenant_key, limit
        return list(self.recent)


class _ImageRepo:
    def __init__(self, latest_job=None) -> None:
        self.latest_job = latest_job

    async def find_latest_job(self, tenant_key: str):
        del tenant_key
        return self.latest_job


class _DocRepo:
    async def get(self, tenant_key: str, doc_name: str):
        del tenant_key, doc_name
        return ""


class _DeepReportRepo:
    def __init__(self, latest=None) -> None:
        self.latest = latest

    async def find_latest(self, tenant_key: str):
        del tenant_key
        return self.latest


class _SkinDiaryRepo:
    def __init__(self, latest=None) -> None:
        self.latest = latest

    async def get_latest(self, tenant_key: str):
        del tenant_key
        return self.latest


class RuntimeStatusToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_schema_excludes_skin_diary_when_disabled(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            include_skin_diary=False,
        )

        target_schema = tool.parameters["properties"]["target"]

        self.assertNotIn("skin_diary", target_schema["enum"])
        self.assertNotIn("肌肤日记", tool.description)
        self.assertEqual(
            tool.validate_params({"target": "skin_diary"}),
            ["target must be one of image_analysis/deep_report/all_recent"],
        )

    async def test_schema_includes_skin_diary_by_default(self) -> None:
        tool = CheckRuntimeStatusTool(runtime_task_repo=_RuntimeTaskRepo())

        target_schema = tool.parameters["properties"]["target"]

        self.assertIn("skin_diary", target_schema["enum"])
        self.assertIn("肌肤日记", tool.description)

    async def test_execute_rejects_skin_diary_when_disabled(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            include_skin_diary=False,
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="skin_diary")
        payload = json.loads(result.content)

        self.assertFalse(result.ok)
        self.assertEqual(payload["status"], "unsupported_target")
        self.assertIn("不要编造", payload["model_guidance"])

    async def test_image_analysis_running(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={"image_analysis": {"status": "running", "updated_at": "2026-05-09 10:00:00"}}
            ),
            image_repo=_ImageRepo({"job_id": "job-1", "status": "queued"}),
            document_repo=_DocRepo(),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="image_analysis")
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["target"], "image_analysis")
        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["consistency"], "ok")
        self.assertIn("不要编造", payload["model_guidance"])

    async def test_deep_report_done_prefers_report_result(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            deep_report_repo=_DeepReportRepo({"report_id": "RPT-1", "status": "done"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["consistency"], "ok")
        self.assertEqual(payload["latest_report"]["report_id"], "RPT-1")

    async def test_deep_report_done_with_running_task_marks_stale_runtime(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={"deep_research": {"status": "running", "updated_at": "2026-05-09 10:00:00"}}
            ),
            deep_report_repo=_DeepReportRepo({"report_id": "RPT-1", "status": "done"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["consistency"], "stale_runtime")
        self.assertIn("以业务结果为准", payload["consistency_note"])

    async def test_all_recent_empty(self) -> None:
        tool = CheckRuntimeStatusTool(runtime_task_repo=_RuntimeTaskRepo())
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="all_recent")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "empty")
        self.assertEqual(payload["recent_tasks"], [])


if __name__ == "__main__":
    unittest.main()
