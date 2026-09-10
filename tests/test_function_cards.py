"""Function-card production from tools, activations, and async task status."""

from __future__ import annotations

import json
import unittest

from Mojing.delivery.cards import apply_selection, async_status_card, decision_card
from Mojing.runtime.activations.deep_report import build_deep_report_completion_activation
from Mojing.runtime.activations.failures import build_runtime_task_failure_activation
from Mojing.runtime.activations.skin_diary import build_skin_diary_completion_activation
from Mojing.runtime.kafka.deep_research_contract import DeepResearchStatusConsumer
from Mojing.runtime.task_types import MojingTaskType
from Mojing.tools.skincare_cabinet import (
    ListSkincareCabinetProductsTool,
    LookupSkincareCabinetProductStatusTool,
    _list_products_card,
)


class _CabinetRepo:
    def __init__(self, product=None, products=None) -> None:
        self.product = product
        self.products = products or []

    async def find_latest_by_name(self, **_kwargs):
        return self.product

    async def list_by_cabinet_scope(self, **_kwargs):
        return self.products


class _RuntimeTaskRepo:
    def __init__(self, latest=None) -> None:
        self.latest = latest
        self.succeeded = []
        self.failed = []

    async def find_latest_by_scope_key(self, **_kwargs):
        return self.latest

    async def mark_succeeded(self, task_id, **kwargs):
        self.succeeded.append((task_id, kwargs))
        return {"task_id": task_id, **kwargs}

    async def mark_failed(self, task_id, error, **kwargs):
        self.failed.append((task_id, error, kwargs))
        return {"task_id": task_id, "error": error, **kwargs}


class FunctionCardContractTest(unittest.TestCase):
    def test_completed_without_result_ref_becomes_failed_task_card(self) -> None:
        card = async_status_card(
            source_kind="deep_report",
            title="深度报告",
            task_id="t-1",
            status="completed",
        )
        self.assertEqual(card["card_kind"], "task")
        self.assertEqual(card["task"]["status"], "failed")
        self.assertEqual(card["primary_action"]["action_type"], "retry")

    def test_completed_with_result_ref_becomes_result_card(self) -> None:
        card = async_status_card(
            source_kind="skin_diary",
            title="肌肤日记",
            task_id="t-2",
            status="completed",
            result_id="diary-2",
            body="今日肌肤日记已生成",
        )
        self.assertEqual(card["card_kind"], "result")
        self.assertEqual(card["result"]["result_id"], "diary-2")

    def test_decision_card_requires_two_options(self) -> None:
        with self.assertRaises(ValueError):
            decision_card(
                card_id="decision:1",
                source_kind="skincare_cabinet",
                title="选择",
                body="",
                options=[{"option_id": "one", "label": "一个"}],
            )

    def test_apply_selection_replays_same_option(self) -> None:
        card = decision_card(
            card_id="decision:1",
            source_kind="skincare_cabinet",
            title="要把它加入护肤柜吗？",
            body="",
            options=[
                {"option_id": "add_to_cabinet", "label": "加入护肤柜", "send_text": "帮我加入护肤柜"},
                {"option_id": "skip", "label": "先不用", "send_text": "先不用入柜"},
            ],
        )
        first = apply_selection(card, "add_to_cabinet")
        self.assertFalse(first["replay"])
        self.assertEqual(first["send_text"], "帮我加入护肤柜")
        replay = apply_selection(first["card"], "add_to_cabinet")
        self.assertTrue(replay["replay"])
        with self.assertRaises(ValueError):
            apply_selection(first["card"], "skip")


class ActivationCardTest(unittest.TestCase):
    def test_deep_report_completion_omits_result_card_without_report_id(self) -> None:
        request = build_deep_report_completion_activation(
            tenant_key="tenant-1",
            source_session_key="main:tenant-1",
            task_id="deep-1",
        )
        self.assertIsNotNone(request)
        self.assertNotIn("card", request.payload_json or {})

    def test_deep_report_completion_includes_result_card(self) -> None:
        request = build_deep_report_completion_activation(
            tenant_key="tenant-1",
            source_session_key="main:tenant-1",
            task_id="deep-1",
            report_id="report-9",
        )
        self.assertEqual(request.payload_json["card"]["card_kind"], "result")
        self.assertEqual(request.payload_json["card"]["result"]["result_id"], "report-9")
        self.assertEqual(request.payload_json["card"]["variant"], "summary_collapsed")

    def test_skin_diary_completion_includes_result_card(self) -> None:
        request = build_skin_diary_completion_activation(
            tenant_key="tenant-1",
            source_session_key="main:tenant-1",
            task_id="diary-1",
            result_id="77",
        )
        self.assertEqual(request.payload_json["card"]["card_kind"], "result")

    def test_runtime_failure_includes_retryable_task_card(self) -> None:
        request = build_runtime_task_failure_activation(
            tenant_key="tenant-1",
            source_session_key="main:tenant-1",
            task_id="deep-1",
            task_type=MojingTaskType.DEEP_RESEARCH,
        )
        self.assertEqual(request.payload_json["card"]["card_kind"], "task")
        self.assertEqual(request.payload_json["card"]["task"]["status"], "failed")
        self.assertEqual(request.payload_json["card"]["primary_action"]["action_type"], "retry")


class SkincareCabinetCardTest(unittest.IsolatedAsyncioTestCase):
    async def test_lookup_unrecorded_product_returns_decision_card(self) -> None:
        tool = LookupSkincareCabinetProductStatusTool(
            cabinet_repo=_CabinetRepo(product={
                "id": 42,
                "in_cabinet": 0,
                "brand": "兰蔻",
                "product_name": "小黑瓶",
            }),
            runtime_task_repo=_RuntimeTaskRepo(),
        )
        tool.set_context(tenant_key="tenant-1")
        result = await tool.execute(brand="兰蔻", product_name="小黑瓶")
        payload = json.loads(result.content)
        self.assertEqual(payload["card"]["card_kind"], "decision")
        self.assertGreaterEqual(len(payload["card"]["options"]), 2)

    async def test_lookup_failed_research_returns_failed_task_card(self) -> None:
        tool = LookupSkincareCabinetProductStatusTool(
            cabinet_repo=_CabinetRepo(),
            runtime_task_repo=_RuntimeTaskRepo(latest={
                "task_id": "research-9",
                "status": "failed",
            }),
        )
        tool.set_context(tenant_key="tenant-1")
        result = await tool.execute(brand="兰蔻", product_name="小黑瓶")
        payload = json.loads(result.content)
        self.assertEqual(payload["card"]["card_kind"], "task")
        self.assertEqual(payload["card"]["task"]["status"], "failed")

    async def test_list_unrecorded_products_returns_decision_card(self) -> None:
        tool = ListSkincareCabinetProductsTool(
            cabinet_repo=_CabinetRepo(products=[
                {"id": 1, "brand": "A", "product_name": "One", "in_cabinet": 0},
                {"id": 2, "brand": "B", "product_name": "Two", "in_cabinet": 0},
            ]),
        )
        tool.set_context(tenant_key="tenant-1")
        result = await tool.execute(scope="researched_not_recorded")
        payload = json.loads(result.content)
        self.assertEqual(payload["card"]["card_kind"], "decision")
        self.assertEqual(len(payload["card"]["options"]), 2)

    def test_single_unrecorded_product_card_is_decision(self) -> None:
        card = _list_products_card("researched_not_recorded", [{
            "product_id": 7,
            "brand": "A",
            "product_name": "One",
        }])
        self.assertEqual(card["card_kind"], "decision")
        self.assertEqual(len(card["options"]), 2)


class DeepResearchStatusCardTest(unittest.IsolatedAsyncioTestCase):
    async def test_completed_status_projects_result_card(self) -> None:
        repo = _RuntimeTaskRepo()
        consumer = DeepResearchStatusConsumer(repo)
        await consumer.handle_envelope({
            "event_type": "deep_research.completed",
            "msg_id": "msg-1",
            "idempotency_key": "deep_research:t-1:deep_research.completed",
            "task_id": "t-1",
            "payload": {
                "task_id": "t-1",
                "business_ref_id": "report-1",
                "content_id": "report-1",
                "result_summary": "深度报告已生成",
            },
        })
        self.assertEqual(len(repo.succeeded), 1)
        card = repo.succeeded[0][1]["output_json"]["deepResearch"]["card"]
        self.assertEqual(card["card_kind"], "result")

    async def test_failed_status_projects_failed_task_card(self) -> None:
        repo = _RuntimeTaskRepo()
        consumer = DeepResearchStatusConsumer(repo)
        await consumer.handle_envelope({
            "event_type": "deep_research.failed",
            "msg_id": "msg-2",
            "idempotency_key": "deep_research:t-2:deep_research.failed",
            "task_id": "t-2",
            "payload": {
                "task_id": "t-2",
                "error_code": "TIMEOUT",
                "message": "generation timeout",
                "retryable": True,
            },
        })
        self.assertEqual(len(repo.failed), 1)
        card = repo.failed[0][2]["output_patch"]["deepResearch"]["card"]
        self.assertEqual(card["card_kind"], "task")
        self.assertEqual(card["task"]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
