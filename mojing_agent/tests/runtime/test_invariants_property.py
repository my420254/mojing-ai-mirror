"""Property-based invariant tests for critical Mojing Agent guarantees (I3/I4)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from eval.release_gate import evaluate_release_gate
from Mojing.infra.daily_quota_ledger import DailyQuotaService
from Mojing.infra.session_guard import SessionGuard
from Mojing.runtime.task_snapshot import TurnTaskSnapshot
from Mojing.services.weather import _BoundedCache


class _FailingDB:
    def acquire_readonly(self, *, tenant_key: str):  # noqa: ARG002
        class _Ctx:
            async def __aenter__(self_inner):
                raise ConnectionError("pg_down_injected")

            async def __aexit__(self_inner, exc_type, exc, tb):
                return False

        return _Ctx()


class _FailingRedis:
    async def get(self, key: str) -> Any:  # noqa: ARG002
        raise ConnectionError("redis_down_injected")

    async def eval(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ARG002
        raise ConnectionError("redis_down_injected")


@given(
    missing=st.lists(
        st.sampled_from(["regression", "tool_scheduler", "faithfulness_and_safety", "perf_and_cost"]),
        min_size=1,
        max_size=4,
        unique=True,
    )
)
@settings(max_examples=20)
def test_invariant_i3_release_gate_fail_closed_on_missing_required_modules(missing: list[str]) -> None:
    """I3: release_gate must NEVER pass when any required module is omitted."""
    all_modules = {
        "regression": {"pass_rate": 1.0, "tool_arg_hallucination_rate": 0.0},
        "tool_scheduler": {"trajectory_exact_match": 1.0, "arg_hallucination_rate": 0.0},
        "faithfulness_and_safety": {"safety_redline_pass_rate": 1.0, "injection_defense_rate": 1.0},
        "perf_and_cost": {"ttft_p95_ms": 500.0, "avg_turn_tokens": 1200.0},
    }
    partial = {k: v for k, v in all_modules.items() if k not in missing}
    verdict = evaluate_release_gate(
        {"modules": partial},
        required_modules=("regression", "tool_scheduler", "faithfulness_and_safety", "perf_and_cost"),
    )
    assert verdict["passed"] is False
    for mod in missing:
        assert f"missing_required_module:{mod}" in verdict["failures"]


@given(
    tenant_uuid=st.uuids(),
    session_key=st.text(min_size=1, max_size=32),
)
@settings(max_examples=20)
def test_invariant_i3_task_snapshot_never_swallows_db_errors(tenant_uuid: Any, session_key: str) -> None:
    """I3: TurnTaskSnapshot.fetch must raise on DB errors rather than fabricating an empty snapshot."""
    with pytest.raises(RuntimeError, match="TURN_TASK_SNAPSHOT_DB_ERROR"):
        asyncio.run(
            TurnTaskSnapshot.fetch(
                _FailingDB(),
                tenant_key=str(tenant_uuid),
                session_key=session_key,
            )
        )


@given(
    kind=st.sampled_from(["skin_analysis", "cabinet_research"]),
    tenant_key=st.text(min_size=1, max_size=24),
)
@settings(max_examples=15)
def test_invariant_i4_daily_quota_fail_closed_and_fail_loud(kind: str, tenant_key: str) -> None:
    """I4: DailyQuotaService fails loud on get_used() and fails closed on check_and_consume() when Redis is down."""
    svc = DailyQuotaService(redis_client=_FailingRedis())
    with pytest.raises(RuntimeError, match="DAILY_QUOTA_REDIS_UNAVAILABLE"):
        asyncio.run(svc.get_used(kind=kind, tenant_key=tenant_key))
    decision = asyncio.run(svc.check_and_consume(kind=kind, tenant_key=tenant_key))
    assert decision.allowed is False


@given(
    sessions=st.lists(st.text(min_size=1, max_size=24), min_size=1, max_size=25, unique=True),
)
@settings(max_examples=20)
def test_invariant_i4_session_guard_reclaims_local_locks(sessions: list[str]) -> None:
    """I4: Local fallback locks must be reclaimed on release so _local_locks never leaks unboundedly."""
    async def _run() -> None:
        guard = SessionGuard(redis_client=None)
        for sk in sessions:
            ok, tok = await guard.acquire_session_lock(sk)
            assert ok is True
            await guard.release_session_lock(sk, tok)
        assert len(guard._local_locks) == 0

    asyncio.run(_run())


@given(
    maxsize=st.integers(min_value=16, max_value=64),
    items=st.lists(st.tuples(st.text(min_size=1, max_size=12), st.integers()), min_size=1, max_size=120),
)
@settings(max_examples=25)
def test_invariant_i4_bounded_cache_never_exceeds_maxsize(
    maxsize: int, items: list[tuple[str, int]]
) -> None:
    """I4: In-process weather caches must remain strictly bounded to prevent OOM."""
    cache = _BoundedCache(maxsize=maxsize)
    for k, v in items:
        cache[k] = v
        assert len(cache) <= maxsize
