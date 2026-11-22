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
from Mojing.runtime.memory_coalescer import TenantTaskCoalescer  # noqa: E402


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

    async def test_tenant_task_coalescer_folds_bursts_and_isolates_tenants_and_errors(self) -> None:
        in_flight = 0
        peak_concurrency = 0
        processed_by_tenant: dict[str, list[dict]] = {}

        async def runner(tenant_key: str, payload: dict) -> None:
            nonlocal in_flight, peak_concurrency
            in_flight += 1
            if in_flight > peak_concurrency:
                peak_concurrency = in_flight
            try:
                await asyncio.sleep(0.01)
                if tenant_key == "tenant-fail":
                    raise RuntimeError("injected tenant failure")
                processed_by_tenant.setdefault(tenant_key, []).append(payload)
            finally:
                in_flight -= 1

        recorded_errors: list[tuple[str, Exception]] = []
        coalescer: TenantTaskCoalescer[dict] = TenantTaskCoalescer(
            runner,
            max_concurrency=4,
            debounce_s=0.015,
            on_error=lambda t, exc: recorded_errors.append((t, exc)),
        )

        # 50 tenants x 20 burst signals = 1,000 submissions
        for seq in range(20):
            for idx in range(50):
                tkey = "tenant-fail" if idx == 0 else f"tenant-{idx}"
                coalescer.submit(tkey, {"seq": seq, "tenant": tkey})

        await coalescer.drain()
        await coalescer.close()

        self.assertLessEqual(peak_concurrency, 4)
        total_runs = sum(len(v) for v in processed_by_tenant.values())
        self.assertGreaterEqual(total_runs, 49)
        self.assertLess(total_runs, 200)  # massively coalesced from 1,000 bursts
        for idx in range(1, 50):
            tkey = f"tenant-{idx}"
            runs = processed_by_tenant.get(tkey, [])
            self.assertGreaterEqual(len(runs), 1)
            self.assertEqual(runs[-1]["tenant"], tkey)
            self.assertEqual(runs[-1]["seq"], 19)  # latest payload never dropped
        self.assertGreaterEqual(len(recorded_errors), 1)
        self.assertEqual(coalescer.pending_count, 0)
