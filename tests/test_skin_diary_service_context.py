from __future__ import annotations

import unittest

from simpleclaw.context.providers import ContextBuildContext

from Mojing.context.skin_diary import SkinDiaryResultContextProvider


class _RuntimeTaskRepo:
    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        del tenant_key, task_type
        return {
            "task_id": "runtime-task-1",
            "status": "succeeded",
            "tenant_key": "tenant-1",
            "session_key": "skin_diary:tenant-1",
            "payload": {
                "message_id": "message-1",
                "session_key": "skin_diary:tenant-1",
            },
        }

    async def find_latest_succeeded_task_for(self, *, tenant_key: str, task_type: str):
        return await self.find_latest_task_for(tenant_key=tenant_key, task_type=task_type)


class _SkinDiaryService:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    async def get_service_contents_by_request(self, **query):
        self.calls.append(query)
        return {
            "ok": True,
            "matched": True,
            "count": 1,
            "service_contents": [
                {
                    "identity": {
                        "id": 7,
                        "service_task_id": "skin_diary:runtime-task-1",
                        "user_id": query["user_id"],
                        "task_id": query["task_id"],
                        "session_id": query["session_id"],
                        "message_id": query["message_id"],
                    },
                    "content": {
                        "content_type": "skin_diary",
                        "content_date": "2026-07-02",
                        "content_slot": "evening",
                        "generation_reason": "user_requested_after_image_analysis",
                        "summary": "今日肌肤状态稳定",
                    },
                    "data": {
                        "content_json": {
                            "display": {
                                "summary": "今日肌肤状态稳定",
                                "morning_steps": [
                                    {"order": 1, "title": "温和洁面", "effect": "减少刺激"}
                                ],
                                "evening_steps": [
                                    {"order": 1, "title": "舒缓保湿", "effect": "帮助屏障稳定"}
                                ],
                            },
                            "result": {"state": "completed"},
                        },
                        "object_refs": [],
                        "version": 1,
                    },
                    "timestamps": {
                        "created_at": "2026-07-02T12:00:00+00:00",
                        "updated_at": "2026-07-02T12:00:00+00:00",
                    },
                }
            ],
        }

    async def get_latest_result_for_task(self, task, *, tenant_key: str):
        payload = dict((task or {}).get("payload") or {})
        query = {
            "task_id": str((task or {}).get("task_id") or ""),
            "user_id": tenant_key,
            "session_id": str((task or {}).get("session_key") or payload.get("session_key") or ""),
            "message_id": str(payload.get("message_id") or (task or {}).get("task_id") or ""),
        }
        response = await self.get_service_contents_by_request(**query)
        row = response["service_contents"][0]
        return {
            "summary": row["content"]["summary"],
            "diary_date": row["content"]["content_date"],
            "diary_slot": row["content"]["content_slot"],
            "generation_reason": row["content"]["generation_reason"],
            "morning_steps": row["data"]["content_json"]["display"]["morning_steps"],
            "evening_steps": row["data"]["content_json"]["display"]["evening_steps"],
            "analyzed_at": row["timestamps"]["created_at"],
        }


class SkinDiaryServiceContextTest(unittest.IsolatedAsyncioTestCase):
    async def test_provider_reads_external_service_contents_by_runtime_task_request_ids(self) -> None:
        service = _SkinDiaryService()
        provider = SkinDiaryResultContextProvider(
            runtime_task_repo=_RuntimeTaskRepo(),  # type: ignore[arg-type]
            skin_diary_service=service,  # type: ignore[arg-type]
        )

        sections = await provider.collect_dynamic_context(
            ContextBuildContext(history=[], tenant_key="tenant-1"),
        )

        self.assertEqual(service.calls, [{
            "task_id": "runtime-task-1",
            "user_id": "tenant-1",
            "session_id": "skin_diary:tenant-1",
            "message_id": "message-1",
        }])
        self.assertEqual(len(sections), 1)
        self.assertIn("当前可用肌肤日记分析", sections[0].content)
        self.assertIn("今日肌肤状态稳定", sections[0].content)
        self.assertIn("晚间", sections[0].content)
        self.assertIn("温和洁面", sections[0].content)
        self.assertIn("舒缓保湿", sections[0].content)


if __name__ == "__main__":
    unittest.main()
