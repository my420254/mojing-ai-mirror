"""Lifecycle completion must not treat a database read failure as a finished add."""

from __future__ import annotations

import asyncio
import unittest

from Mojing.context.runtime_tasks.skincare_cabinet import (
    SkincareCabinetResearchRuntimeTaskAttentionProvider,
    _build_attention_content,
)
from Mojing.runtime.completions.deep_research import DeepResearchCompletionCoordinator
from Mojing.runtime.completions.skincare_cabinet import SkincareCabinetCompletionCoordinator
from Mojing.services.deep_research import ReportQueryError
from Mojing.services.skincare_cabinet import CabinetQueryError


class _Tasks:
    def __init__(self) -> None:
        self.succeeded: list[dict[str, object]] = []
        self.failed: list[dict[str, object]] = []

    async def get(self, task_id: str) -> dict[str, str]:
        return {"task_id": task_id, "tenant_key": "user-1", "session_key": "s1"}

    async def mark_succeeded(self, task_id: str, **kwargs: object) -> dict[str, object]:
        self.succeeded.append({"task_id": task_id, **kwargs})
        return {"task_id": task_id}

    async def mark_failed(self, task_id: str, error: str, **kwargs: object) -> dict[str, object]:
        self.failed.append({"task_id": task_id, "error": error, **kwargs})
        return {"task_id": task_id}


class _Cabinet:
    enabled = True

    def __init__(self, result: object) -> None:
        self.result = result

    async def find_latest_by_name(self, **_kwargs: object) -> object:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Reports:
    enabled = True

    def __init__(self, result: object) -> None:
        self.result = result

    async def get_service_content(self, **_kwargs: object) -> object:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _CabinetRepo:
    def __init__(self) -> None:
        self.product_id = ""

    async def get(self, *, product_id: str, user_id: str) -> dict[str, object]:
        self.product_id = product_id
        return {"id": product_id, "brand": "珂润", "product_name": "洁面", "in_cabinet": 0}


class CompletionQueryFailureTest(unittest.TestCase):
    def test_string_product_id_is_kept(self) -> None:
        tasks = _Tasks()
        coordinator = SkincareCabinetCompletionCoordinator(
            runtime_task_repo=tasks,
            skincare_cabinet_service=_Cabinet({"id": "prod_abc", "brand": "珂润", "product_name": "洁面", "in_cabinet": 1}),
        )
        asyncio.run(coordinator.handle_completed(
            envelope={},
            payload={"task_id": "t1", "user_id": "user-1", "brand": "珂润", "product_name": "洁面"},
            output_patch={},
        ))
        self.assertEqual(tasks.failed, [])
        self.assertEqual(tasks.succeeded[0]["business_ref_id"], "prod_abc")

    def test_cabinet_query_failure_is_not_added(self) -> None:
        tasks = _Tasks()
        coordinator = SkincareCabinetCompletionCoordinator(
            runtime_task_repo=tasks,
            skincare_cabinet_service=_Cabinet(CabinetQueryError("db down")),
        )
        asyncio.run(coordinator.handle_completed(
            envelope={},
            payload={"task_id": "t1", "user_id": "user-1", "brand": "珂润", "product_name": "洁面"},
            output_patch={},
        ))
        self.assertEqual(tasks.succeeded, [])
        self.assertIn("不要说已经加入护肤柜", str(tasks.failed[0]["summary"]))

    def test_report_query_failure_is_not_completed(self) -> None:
        tasks = _Tasks()
        coordinator = DeepResearchCompletionCoordinator(
            runtime_task_repo=tasks,
            deep_research_service=_Reports(ReportQueryError("db down")),
        )
        asyncio.run(coordinator.handle_completed(
            envelope={"user_id": "user-1", "session_id": "s1", "message_id": "m1"},
            payload={"task_id": "t1", "user_id": "user-1", "session_id": "s1", "message_id": "m1"},
            output_patch={},
        ))
        self.assertEqual(tasks.succeeded, [])
        self.assertIn("不要说还没有报告", str(tasks.failed[0]["summary"]))

    def test_attention_uses_string_product_id(self) -> None:
        text = _build_attention_content(
            latest={"task_id": "t1"},
            product={"id": "prod_abc", "brand": "珂润", "product_name": "洁面", "in_cabinet": 0},
            status="succeeded",
        )
        self.assertIn("prod_abc", text)
        repo = _CabinetRepo()
        provider = SkincareCabinetResearchRuntimeTaskAttentionProvider(
            runtime_task_repo=None,
            cabinet_repo=repo,
            emission_state={},
        )

        async def _load() -> None:
            await provider._linked_product({"business_ref_id": "prod_abc"}, "user-1")

        asyncio.run(_load())
        self.assertEqual(repo.product_id, "prod_abc")


if __name__ == "__main__":
    unittest.main()
