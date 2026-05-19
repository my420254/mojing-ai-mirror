from __future__ import annotations

import unittest

from simpleclaw.context.providers import ContextBuildContext

from Mojing.context.providers import SkinDiaryCompletionAttentionProvider


class _RuntimeTaskRepo:
    def __init__(self, latest: dict | None) -> None:
        self.latest = latest

    async def find_latest_task_for(self, *, tenant_key: str, task_type: str):
        del tenant_key, task_type
        return self.latest


class SkinDiaryCompletionAttentionProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_emits_once_when_generation_succeeds(self) -> None:
        provider = SkinDiaryCompletionAttentionProvider(
            runtime_task_repo=_RuntimeTaskRepo({
                "task_id": "g1",
                "status": "succeeded",
                "updated_at": "2026-05-19 15:00:00",
            }),
            emission_state={},
        )
        ctx = ContextBuildContext(
            tenant_key="tenant-1",
            history=[],
            query="",
            metadata={},
        )

        first = await provider.collect_attention(ctx)
        second = await provider.collect_attention(ctx)

        self.assertEqual(len(first), 1)
        self.assertIn("肌肤日记已经完成", first[0].content)
        self.assertEqual(second, [])

    async def test_does_not_emit_before_generation_succeeds(self) -> None:
        provider = SkinDiaryCompletionAttentionProvider(
            runtime_task_repo=_RuntimeTaskRepo({
                "task_id": "g1",
                "status": "running",
                "updated_at": "2026-05-19 15:00:00",
            }),
            emission_state={},
        )
        ctx = ContextBuildContext(
            tenant_key="tenant-1",
            history=[],
            query="",
            metadata={},
        )

        packets = await provider.collect_attention(ctx)

        self.assertEqual(packets, [])
