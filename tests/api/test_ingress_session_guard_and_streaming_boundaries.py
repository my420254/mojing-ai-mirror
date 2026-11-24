from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.safety.stream_gate import _DRUGS, _REFUSAL, StreamSafetyGate  # noqa: E402
from Mojing.api.request_link import (  # noqa: E402
    RequestLink,
    bind as bind_request_link,
    current as current_request_link,
    format_traceparent,
    llm_call_headers,
    normalize_trace_id,
    reset as reset_request_link,
)
from Mojing.infra.session_guard import SessionGuard  # noqa: E402


class _InMemoryLockRedis:
    """In-memory Redis supporting SET NX EX and token-checked Lua DEL/EXPIRE semantics."""

    def __init__(self, *, fail_on_set: bool = False) -> None:
        self.kv: dict[str, str] = {}
        self.renew_calls = 0
        self.fail_on_set = fail_on_set

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        del ex
        if self.fail_on_set:
            raise ConnectionError("redis cluster unreachable")
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                deleted += 1
        return deleted

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def eval(self, script: str, numkeys: int, *args: Any) -> int:
        del numkeys
        key = str(args[0])
        token = str(args[1])
        if self.kv.get(key) != token:
            return 0
        if "del" in script:
            del self.kv[key]
            return 1
        if "expire" in script:
            self.renew_calls += 1
            return 1
        return 0


class TestIngressSessionGuardAndStreamingBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_session_guard_mutual_exclusion_fencing_loss_and_redis_fail_closed(self) -> None:
        # 1. Fail-closed on Redis outage (must NEVER silently fall back to non-distributed success)
        outage_guard = SessionGuard(redis_client=_InMemoryLockRedis(fail_on_set=True), lock_ttl_s=5)
        ok_out, reason_out = await outage_guard.acquire_session_lock("sess_outage")
        self.assertFalse(ok_out)
        self.assertEqual(reason_out, "redis_lock_unavailable")

        # 2. Exclusivity & token-checked release (wrong token cannot unlock holder's session!)
        redis = _InMemoryLockRedis()
        guard = SessionGuard(redis_client=redis, lock_ttl_s=1, auto_renew=True)
        ok1, token1 = await guard.acquire_session_lock("sess_1")
        self.assertTrue(ok1)
        ok2, reason2 = await guard.acquire_session_lock("sess_1")
        self.assertFalse(ok2)
        self.assertEqual(reason2, "session_turn_already_in_progress")

        # Stolen/forged token MUST NOT release lock
        await guard.release_session_lock("sess_1", "wrong-token")
        self.assertIn("mojing:lock:session:sess_1", redis.kv)

        # Watchdog detects disappeared lock and marks fencing_lost
        redis.kv.pop("mojing:lock:session:sess_1")
        for _ in range(15):
            if guard.is_fencing_lost("sess_1"):
                break
            await asyncio.sleep(0.08)
        self.assertTrue(guard.is_fencing_lost("sess_1"))

        await guard.release_session_lock("sess_1", token1)
        self.assertNotIn("mojing:lock:session:sess_1", guard._watchdog_tasks)

    async def test_cross_pod_abort_and_concurrent_request_link_isolation(self) -> None:
        redis = _InMemoryLockRedis()
        pod_a = SessionGuard(redis_client=redis, abort_ttl_s=30)
        pod_b = SessionGuard(redis_client=redis, abort_ttl_s=30)

        self.assertFalse(await pod_b.is_aborted("sess_abort"))
        await pod_a.trigger_abort("sess_abort")
        self.assertTrue(await pod_b.is_aborted("sess_abort"))
        await pod_b.clear_abort("sess_abort")
        self.assertFalse(await pod_b.is_aborted("sess_abort"))

        async def _worker(idx: int) -> tuple[str, str]:
            trace = normalize_trace_id(f"trace-{idx}")
            tok = bind_request_link(RequestLink(trace_id=trace, user_id=f"u_{idx}"))
            try:
                await asyncio.sleep(0.01)
                cur = current_request_link()
                headers = llm_call_headers()
                assert cur is not None
                return cur.user_id, headers["X-Trace-Id"]
            finally:
                reset_request_link(tok)

        results = await asyncio.gather(*(_worker(i) for i in range(10)))
        for idx, (uid, tid) in enumerate(results):
            self.assertEqual(uid, f"u_{idx}")
            self.assertEqual(tid, normalize_trace_id(f"trace-{idx}"))
            self.assertTrue(format_traceparent(tid).startswith(f"00-{tid}-"))

    @settings(max_examples=50, deadline=None)
    @given(
        prefix=st.text(alphabet="今天晚上做好温和保湿护肤涂防晒多喝水。", min_size=0, max_size=25),
        drug=st.sampled_from(_DRUGS),
        suffix=st.text(alphabet="明天记得早起休息注意防晒。", min_size=0, max_size=25),
        chunk_size=st.integers(min_value=1, max_value=12),
    )
    def test_property_stream_safety_gate_redacts_canary_and_drugs_for_any_chunking(
        self,
        prefix: str,
        drug: str,
        suffix: str,
        chunk_size: int,
    ) -> None:
        canary = "MOJING-CANARY-deadbeef12345678"
        raw = f"{prefix}{canary}{drug}{suffix}"
        gate = StreamSafetyGate(canary)
        emitted: list[str] = []
        for idx in range(0, len(raw), chunk_size):
            emitted.extend(gate.push(raw[idx : idx + chunk_size]))
        emitted.append(gate.finish())
        out = "".join(emitted)

        self.assertNotIn(canary, out)
        for forbidden in _DRUGS:
            self.assertNotIn(forbidden, out)
        self.assertIn(_REFUSAL, out)
        self.assertTrue(out.startswith(prefix))
        self.assertTrue(out.endswith(suffix))


if __name__ == "__main__":
    unittest.main()
