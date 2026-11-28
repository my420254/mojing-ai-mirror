from __future__ import annotations

import asyncio
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.agent import semantic_router  # noqa: E402


class TestMemoryConcurrencyAndCPUDecoupling(unittest.IsolatedAsyncioTestCase):
    async def test_aencode_offloads_from_event_loop_and_caps_concurrency(self) -> None:
        active = 0
        peak = 0
        lock = threading.Lock()
        max_loop_lag_ms = 0.0
        probing = True

        def slow_encode(text: str) -> np.ndarray:
            nonlocal active, peak
            with lock:
                active += 1
                if active > peak:
                    peak = active
            try:
                time.sleep(0.03)
                vec = np.ones(8, dtype=np.float32)
                return vec / np.linalg.norm(vec)
            finally:
                with lock:
                    active -= 1

        async def loop_heartbeat() -> None:
            nonlocal max_loop_lag_ms
            while probing:
                t0 = time.perf_counter()
                await asyncio.sleep(0.005)
                lag = (time.perf_counter() - t0 - 0.005) * 1000.0
                if lag > max_loop_lag_ms:
                    max_loop_lag_ms = lag

        with (
            patch.dict(
                "os.environ",
                {
                    "MOJING_EMBED_MAX_WORKERS": "2",
                    "MOJING_EMBED_MAX_CONCURRENCY": "2",
                    "MOJING_EMBED_QUEUE_TIMEOUT_S": "1.0",
                },
                clear=False,
            ),
            patch.object(semantic_router, "encode_semantic_text", side_effect=slow_encode),
        ):
            semantic_router.reset_async_embed_runtime_for_tests()
            hb = asyncio.create_task(loop_heartbeat())
            try:
                results = await asyncio.gather(
                    *[
                        semantic_router.aencode_semantic_text(f"query-{i}")
                        for i in range(16)
                    ]
                )
            finally:
                probing = False
                await hb

        self.assertTrue(all(v is not None for v in results))
        self.assertLessEqual(peak, 2)
        self.assertLess(max_loop_lag_ms, 25.0)

    async def test_aencode_queue_timeout_falls_back_gracefully(self) -> None:
        gate = threading.Event()

        def blocking_encode(_text: str) -> np.ndarray:
            gate.wait(timeout=1.0)
            return np.ones(4, dtype=np.float32)

        with (
            patch.dict(
                "os.environ",
                {
                    "MOJING_EMBED_MAX_WORKERS": "1",
                    "MOJING_EMBED_MAX_CONCURRENCY": "1",
                    "MOJING_EMBED_QUEUE_TIMEOUT_S": "1.0",
                },
                clear=False,
            ),
            patch.object(semantic_router, "encode_semantic_text", side_effect=blocking_encode),
        ):
            semantic_router.reset_async_embed_runtime_for_tests()
            t1 = asyncio.create_task(semantic_router.aencode_semantic_text("first", timeout_s=1.0))
            await asyncio.sleep(0.005)
            # Second request cannot acquire the 1-slot semaphore within 20ms -> fails open to None
            second = await semantic_router.aencode_semantic_text("second", timeout_s=0.02)
            gate.set()
            first = await t1

        self.assertIsNotNone(first)
        self.assertIsNone(second)

    async def test_memory_snapshot_accepts_source_without_metadata_error(self) -> None:
        from types import SimpleNamespace
        from Mojing.memory.memory_extract import _memory_snapshot

        snap = _memory_snapshot(
            [SimpleNamespace(key="k1", description="d1", content="c1")],
            source="main",
        )
        self.assertEqual(snap.source, "main")
        self.assertEqual(len(snap.items), 1)
        self.assertEqual(snap.items[0]["key"], "k1")


if __name__ == "__main__":
    unittest.main()
