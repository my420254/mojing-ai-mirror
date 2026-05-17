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
    def __init__(self, latest=None, current_done: bool = False) -> None:
        self.latest = latest
        self.current_done = current_done
        self.done_since_calls = []

    async def find_latest(self, tenant_key: str):
        del tenant_key
        return self.latest

    async def has_done_since(self, **kwargs):
        self.done_since_calls.append(kwargs)
        return self.current_done


class _SkinDiaryRepo:
    def __init__(self, latest=None, current_result=None) -> None:
        self.latest = latest
        self.current_result = current_result
        self.updated_since_calls = []

    async def get_latest(self, tenant_key: str):
        del tenant_key
        return self.latest

    async def get_latest_updated_since(self, tenant_key: str, since):
        self.updated_since_calls.append((tenant_key, since))
        return self.current_result


class _SkinProfileRepo:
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

    async def test_image_analysis_profile_sync_pending_is_not_ready_success(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={"image_analysis": {"status": "succeeded", "updated_at": "2026-05-09 10:00:00"}}
            ),
            image_repo=_ImageRepo({"job_id": "job-1", "status": "succeeded"}),
            document_repo=_DocRepo(),
            skin_profile_repo=_SkinProfileRepo({"profile_id": 1, "sync_status": "pending"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="image_analysis")
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["status"], "profile_sync_pending")
        self.assertEqual(payload["phase"], "profile_sync_pending")
        self.assertEqual(payload["latest_image_job"]["status_raw"], "succeeded")
        self.assertEqual(payload["latest_profile"]["sync_status"], "pending")
        self.assertIn("同步到用户档案", payload["user_visible_summary"])
        self.assertIn("不要说深度报告前置条件已经全部完成", payload["model_guidance"])

    async def test_deep_report_historical_report_is_not_current_success(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            deep_report_repo=_DeepReportRepo({"report_id": "RPT-1", "status": "done"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "historical_available")
        self.assertEqual(payload["consistency"], "ok")
        self.assertEqual(payload["latest_report"]["report_id"], "RPT-1")
        self.assertEqual(payload["latest_report"]["business_phase"], "available")
        self.assertEqual(payload["latest_report"]["status_raw"], "done")
        self.assertIn("不要说本次报告已经好了", payload["model_guidance"])

    async def test_deep_report_not_started_mentions_image_prerequisite_running(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            image_repo=_ImageRepo({"job_id": "job-1", "status": "wait_external"}),
            document_repo=_DocRepo(),
            deep_report_repo=_DeepReportRepo(),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "not_started")
        self.assertEqual(payload["prerequisite"]["image_analysis_phase"], "wait_external")
        self.assertIn("基础图片分析还在前置处理中", payload["user_visible_summary"])
        self.assertIn("再次调用 deep_report_chat", payload["model_guidance"])

    async def test_deep_report_not_started_mentions_profile_sync_pending(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            image_repo=_ImageRepo({"job_id": "job-1", "status": "succeeded"}),
            document_repo=_DocRepo(),
            skin_profile_repo=_SkinProfileRepo({"profile_id": 1, "sync_status": "pending"}),
            deep_report_repo=_DeepReportRepo(),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "not_started")
        self.assertEqual(payload["prerequisite"]["image_analysis_phase"], "profile_sync_pending")
        self.assertIn("图片画像正在同步", payload["user_visible_summary"])
        self.assertIn("完成后才能生成深度报告", payload["model_guidance"])

    async def test_deep_report_running_task_takes_priority_over_historical_report(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={"deep_research": {"status": "running", "updated_at": "2026-05-09 10:00:00"}}
            ),
            deep_report_repo=_DeepReportRepo({"report_id": "RPT-1", "status": "done"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["consistency"], "ok")
        self.assertIn("不要重复触发", payload["model_guidance"])

    async def test_deep_report_succeeded_task_requires_matching_report_result(self) -> None:
        repo = _DeepReportRepo(
            latest={"report_id": "RPT-1", "status": "done"},
            current_done=True,
        )
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={
                    "deep_research": {
                        "status": "succeeded",
                        "created_at": "2026-05-09 10:00:00",
                        "payload": {"user_id": "tenant-1", "trace_id": "trace-1"},
                    }
                }
            ),
            deep_report_repo=repo,
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["consistency"], "ok")
        self.assertEqual(repo.done_since_calls[0]["trace_id"], "trace-1")

    async def test_deep_report_succeeded_task_without_matching_result_is_missing(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={
                    "deep_research": {
                        "status": "succeeded",
                        "created_at": "2026-05-09 10:00:00",
                        "payload": {"user_id": "tenant-1"},
                    }
                }
            ),
            deep_report_repo=_DeepReportRepo({"report_id": "OLD-RPT", "status": "done"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="deep_report")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "result_missing")
        self.assertEqual(payload["consistency"], "stale_business")
        self.assertEqual(payload["latest_report"]["report_id"], "OLD-RPT")
        self.assertIn("没有查到对应的新报告结果", payload["user_visible_summary"])

    async def test_skin_diary_historical_result_is_not_current_success(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(),
            skin_diary_result_repo=_SkinDiaryRepo({"summary": "old diary", "state": "stable"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="skin_diary")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "historical_available")
        self.assertEqual(payload["consistency"], "ok")
        self.assertEqual(payload["latest_result"]["summary"], "old diary")
        self.assertEqual(payload["latest_result"]["diary_state"], "stable")
        self.assertIn("不要说本次肌肤日记已经好了", payload["model_guidance"])

    async def test_skin_diary_running_task_takes_priority_over_historical_result(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={
                    "skin_diary_generation": {
                        "status": "wait_external",
                        "created_at": "2026-05-09 10:00:00",
                    }
                }
            ),
            skin_diary_result_repo=_SkinDiaryRepo({"summary": "old diary", "state": "stable"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="skin_diary")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "wait_external")
        self.assertEqual(payload["consistency"], "ok")
        self.assertIn("不要重复触发", payload["model_guidance"])

    async def test_skin_diary_succeeded_task_requires_matching_result(self) -> None:
        repo = _SkinDiaryRepo(
            latest={"summary": "old diary", "state": "stable"},
            current_result={"summary": "new diary", "state": "balanced", "update_time": "2026-05-09 10:00:05"},
        )
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={
                    "skin_diary_generation": {
                        "status": "succeeded",
                        "created_at": "2026-05-09 10:00:00",
                        "payload": {"tenant_key": "tenant-1"},
                    }
                }
            ),
            skin_diary_result_repo=repo,
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="skin_diary")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["consistency"], "ok")
        self.assertEqual(payload["latest_result"]["summary"], "new diary")
        self.assertEqual(repo.updated_since_calls, [("tenant-1", "2026-05-09 10:00:00")])

    async def test_skin_diary_succeeded_task_without_matching_result_is_missing(self) -> None:
        tool = CheckRuntimeStatusTool(
            runtime_task_repo=_RuntimeTaskRepo(
                by_type={
                    "skin_diary_generation": {
                        "status": "succeeded",
                        "created_at": "2026-05-09 10:00:00",
                        "payload": {"tenant_key": "tenant-1"},
                    }
                }
            ),
            skin_diary_result_repo=_SkinDiaryRepo({"summary": "old diary", "state": "stable"}),
        )
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="skin_diary")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "result_missing")
        self.assertEqual(payload["consistency"], "stale_business")
        self.assertEqual(payload["latest_result"]["summary"], "old diary")
        self.assertIn("没有查到对应的新日记结果", payload["user_visible_summary"])

    async def test_all_recent_empty(self) -> None:
        tool = CheckRuntimeStatusTool(runtime_task_repo=_RuntimeTaskRepo())
        tool.set_context(tenant_key="tenant-1", session_key="main:tenant-1")

        result = await tool.execute(target="all_recent")
        payload = json.loads(result.content)

        self.assertEqual(payload["status"], "empty")
        self.assertEqual(payload["recent_tasks"], [])
        self.assertIsNone(payload["focus_task"])


if __name__ == "__main__":
    unittest.main()
