"""Tests for generate_skin_diary real generation/write path."""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from typing import Any

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.llm.chunks import TextChunk
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.tools.generate_skin_diary import GenerateSkinDiaryTool


class _FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.messages: list[dict[str, Any]] = []

    async def stream_with_retry(self, messages, tools=None, **kwargs):
        del tools, kwargs
        self.messages = messages
        yield TextChunk(json.dumps(self.payload, ensure_ascii=False))


class _FakeDocumentRepo:
    async def get(self, tenant_key: str, doc_name: str) -> str | None:
        del tenant_key, doc_name
        return "## Learned Skin Profile\n\n- 肤质：混合偏油"


class _FakeSkinProfileRepo:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    async def get_latest(self, tenant_key: str) -> dict[str, Any] | None:
        del tenant_key
        return self.row

    @staticmethod
    def parse_json_field(raw: Any) -> Any:
        if raw is None or isinstance(raw, (list, dict)):
            return raw
        return json.loads(raw)


class _FakeResultRepo:
    def __init__(self) -> None:
        self.created: dict[str, Any] | None = None

    async def get_latest(self, tenant_key: str) -> dict[str, Any] | None:
        del tenant_key
        return None

    async def create_result(self, **kwargs: Any) -> int:
        self.created = kwargs
        return 42


def _profile_row() -> dict[str, Any]:
    return {
        "profile_id": 1,
        "tenant_key": "tenant-1",
        "image_url": "",
        "skin_attribute_json": {
            "stage": {"name": "轻熟肌"},
            "toneType": {"name": "自然肤色"},
            "oilType": {"name": "混合偏油"},
        },
        "overall_state": "鼻部黑头明显，脸颊轻微泛红",
        "advantages_json": ["肤色均匀"],
        "signals_json": [
            {
                "signalCode": "黑头",
                "locationText": "鼻部",
                "careSuggestion": "温和清洁，减少摩擦",
            }
        ],
        "created_at": datetime(2026, 5, 1, 9, 30),
    }


class GenerateSkinDiaryToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_task_queues_durable_generation(self) -> None:
        tool = GenerateSkinDiaryTool(
            llm=_FakeLLM({}),
            document_repo=_FakeDocumentRepo(),  # type: ignore[arg-type]
            skin_profile_repo=_FakeSkinProfileRepo(_profile_row()),  # type: ignore[arg-type]
            result_repo=_FakeResultRepo(),  # type: ignore[arg-type]
        )
        tool.set_context(
            tenant_key="tenant-1",
            session_key="skin_diary:tenant-1",
            query="就按下巴闭口重新生成一版",
        )

        task = await tool.prepare_task(
            confirmed_focus="下巴闭口",
            source="mixed",
            evidence="用户上传图片后确认下巴闭口",
        )

        self.assertIsInstance(task, TaskEnvelope)
        assert isinstance(task, TaskEnvelope)
        self.assertEqual(task.task_type, MojingTaskType.SKIN_DIARY_GENERATION)
        self.assertEqual(task.stream, MojingTaskStream.SKIN_DIARY)
        self.assertEqual(task.session_key, "skin_diary:tenant-1")
        self.assertEqual(task.payload["generation_input"]["confirmed_focus"], "下巴闭口")

        result = tool.durable_result(task, "queue-1")
        payload = json.loads(result.content)
        self.assertEqual(payload["status"], "queued")
        self.assertEqual(payload["estimated_seconds"], 30)

    async def test_generates_and_persists_skin_diary_result(self) -> None:
        result_repo = _FakeResultRepo()
        tool = GenerateSkinDiaryTool(
            llm=_FakeLLM({
                "state": "stable",
                "summary": "鼻部黑头需要温和清洁，整体状态可控",
                "chips": [{
                    "label": "黑头",
                    "analysis": "鼻部黑头更明显，和油脂堆积有关。",
                    "suggestion": "晚间温和清洁，减少摩擦。",
                }],
                "morning_steps": [{
                    "order": 1,
                    "title": "轻柔洁面",
                    "usage": "用温水湿脸，鼻部轻轻打圈。",
                    "effect": "减少油脂堆积。",
                    "focus_area": "黑头",
                }],
                "evening_steps": [],
            }),
            document_repo=_FakeDocumentRepo(),  # type: ignore[arg-type]
            skin_profile_repo=_FakeSkinProfileRepo(_profile_row()),  # type: ignore[arg-type]
            result_repo=result_repo,  # type: ignore[arg-type]
        )
        tool.set_context(
            tenant_key="tenant-1",
            session_key="skin_diary:tenant-1",
            query=(
                "[系统通知] 业务日期=2026-05-01，日记时段=morning，"
                "生成原因=auto_morning，北京时间触发时间=2026-05-01 09:45:00。"
            ),
        )

        result = await tool.execute()
        payload = json.loads(result.content)

        self.assertTrue(result.ok)
        self.assertEqual(payload["status"], "generated")
        self.assertEqual(payload["result_id"], 42)
        self.assertIsNotNone(result_repo.created)
        assert result_repo.created is not None
        self.assertEqual(result_repo.created["tenant_key"], "tenant-1")
        self.assertEqual(result_repo.created["state"], "stable")
        self.assertEqual(result_repo.created["chips"][0]["label"], "黑头")
        self.assertEqual(result_repo.created["create_time"], datetime(2026, 5, 1, 9, 45))

    async def test_missing_profile_returns_user_visible_failure(self) -> None:
        result_repo = _FakeResultRepo()
        tool = GenerateSkinDiaryTool(
            llm=_FakeLLM({}),
            document_repo=_FakeDocumentRepo(),  # type: ignore[arg-type]
            skin_profile_repo=_FakeSkinProfileRepo(None),  # type: ignore[arg-type]
            result_repo=result_repo,  # type: ignore[arg-type]
        )
        tool.set_context(tenant_key="tenant-1", session_key="skin_diary:tenant-1")

        result = await tool.execute()
        payload = json.loads(result.content)

        self.assertFalse(result.ok)
        self.assertEqual(payload["status"], "missing_skin_profile")
        self.assertIsNone(result_repo.created)

    async def test_maps_prompt_legacy_status_to_internal_state(self) -> None:
        result_repo = _FakeResultRepo()
        tool = GenerateSkinDiaryTool(
            llm=_FakeLLM({
                "status": "new_mild",
                "summary": "今日发现鼻部黑头轻微明显，整体仍然可控",
                "chips": [],
                "morning_steps": [],
                "evening_steps": [],
            }),
            document_repo=_FakeDocumentRepo(),  # type: ignore[arg-type]
            skin_profile_repo=_FakeSkinProfileRepo(_profile_row()),  # type: ignore[arg-type]
            result_repo=result_repo,  # type: ignore[arg-type]
        )
        tool.set_context(tenant_key="tenant-1", session_key="skin_diary:tenant-1")

        result = await tool.execute()

        self.assertTrue(result.ok)
        self.assertIsNotNone(result_repo.created)
        assert result_repo.created is not None
        self.assertEqual(result_repo.created["state"], "fluctuating")


if __name__ == "__main__":
    unittest.main()
