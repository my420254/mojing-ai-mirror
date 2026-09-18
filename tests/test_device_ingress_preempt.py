from __future__ import annotations

import asyncio
import unittest

from Mojing.api.session_ingress import (
    MainSessionIngressCoordinator,
    UserTurnExecutionContext,
)


def _identity(value: str) -> str:
    return value


class DeviceIngressPreemptTest(unittest.IsolatedAsyncioTestCase):
    async def test_newer_forward_seq_preempts_older_running_turn(self) -> None:
        first_started = asyncio.Event()
        first_ctx: dict[str, UserTurnExecutionContext] = {}

        async def run_turn(ctx: UserTurnExecutionContext) -> None:
            first_ctx[ctx.message] = ctx
            if ctx.message == "old":
                first_started.set()
                await ctx.interrupt_event.wait()
            await ctx.queue.put(ctx.on_done())
            await ctx.queue.put(None)

        coordinator = MainSessionIngressCoordinator(run_turn)
        old_id = await _submit_device(coordinator, "old", forward_seq=4)
        await asyncio.wait_for(first_started.wait(), timeout=1.0)
        new_id = await _submit_device(coordinator, "new", forward_seq=5)
        await asyncio.sleep(0.05)

        old_item = await coordinator.store.get(old_id)
        old_ctx = first_ctx["old"]
        self.assertTrue(old_ctx.interrupt_event.is_set())
        self.assertTrue(old_ctx.cancelled)
        self.assertIsNotNone(old_item)
        self.assertNotEqual(old_id, new_id)

    async def test_older_seq_does_not_preempt_newer_request(self) -> None:
        coordinator = MainSessionIngressCoordinator(_idle_turn)
        newer_id = await _submit_device(coordinator, "new", forward_seq=9)
        await coordinator._preempt_older_device_user_turns(
            "main:dev-1",
            arrival_seq=8,
        )

        newer = await coordinator.store.get(newer_id)
        self.assertIsNotNone(newer)
        self.assertNotEqual(newer.status, "superseded")  # type: ignore[union-attr]


async def _idle_turn(ctx: UserTurnExecutionContext) -> None:
    await ctx.queue.put(ctx.on_done())
    await ctx.queue.put(None)


async def _submit_device(
    coordinator: MainSessionIngressCoordinator,
    message: str,
    *,
    forward_seq: int,
) -> str:
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    return await coordinator.submit_user_message(
        session_key="main:dev-1",
        tenant_key="user-1",
        message=message,
        queue=queue,
        on_text=_identity,
        on_done=lambda: "done",
        on_error=_identity,
        prompt_surface="device",
        device_id="dev-1",
        forward_seq=forward_seq,
    )


if __name__ == "__main__":
    unittest.main()
