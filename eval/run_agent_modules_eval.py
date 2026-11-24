"""Enterprise Agent module-level evaluation suite.

Measures real runtime metrics across:
1. Short-term memory & long-conversation ContextCompressor (token budget + tool-pair integrity)
2. Working / Long-term memory lifecycle (PG upsert, fact recall, conflict update, forget SLA, tenant isolation) + skin guardrail
3. Redis SemanticQACache with real BAAI/bge-m3 embeddings (paraphrase hit rate, negative false-positive rate, safety gate)
4. Resilience & security guards (MultiTierAgentRateLimiter burst/shedding + redact_pii)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import date
from typing import Any

from Mojing.agent.skin.skin_guardrail import verify_skin_memory
from Mojing.agent.skin.skin_trend import ConcernTrend, SeverityPoint
from Mojing.context.compressor import ContextCompressor
from Mojing.infra.pii_redactor import redact_pii
from Mojing.infra.rate_limiter import MultiTierAgentRateLimiter, Priority
from Mojing.infra.semantic_cache import SemanticQACache, is_cacheable_general_query
from Mojing.llm.messages import AssistantMessage, ToolResultMessage, UserMessage
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.environ.get(
    "AGENT_POSTGRES_DSN",
    "postgresql://postgres:123456@127.0.0.1:15432/Mojing",
)


class _InMemoryAsyncRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}

    async def get(self, key: str):
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None):
        self.kv[key] = value
        return True

    async def lpush(self, key: str, value: str):
        self.lists.setdefault(key, []).insert(0, value)
        return len(self.lists[key])

    async def ltrim(self, key: str, start: int, end: int):
        if key in self.lists:
            self.lists[key] = self.lists[key][start : end + 1]
        return True

    async def lrange(self, key: str, start: int, end: int):
        return self.lists.get(key, [])[start : end + 1]

    async def expire(self, key: str, ttl: int):
        return True


def _has_orphan_tool_message(messages: list[Any]) -> bool:
    seen_tool_call_ids: set[str] = set()
    for msg in messages:
        tool_calls = getattr(msg, "tool_calls", None) or []
        for tc in tool_calls:
            tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
            if tc_id:
                seen_tool_call_ids.add(str(tc_id))
        if isinstance(msg, ToolResultMessage):
            if str(msg.tool_call_id) not in seen_tool_call_ids:
                return True
    return False


async def eval_short_term_compression() -> dict[str, Any]:
    compressor = ContextCompressor(
        max_tokens=2200, target_tokens=1000, min_keep_tokens=600
    )
    passed = 0
    total = 10
    ratios: list[float] = []
    orphan_count = 0

    for idx in range(total):
        msgs: list[Any] = []
        for turn in range(18):
            msgs.append(
                UserMessage(
                    content=f"[案例{idx}第{turn}轮] 我近期皮肤在用温和洁面与神经酰胺面霜，请结合前几天护肤日记帮我看看今天如何搭配？"
                    * 2
                )
            )
            if turn % 3 == 0:
                tc_id = f"tc_{idx}_{turn}"
                msgs.append(
                    AssistantMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": tc_id,
                                "name": "retrieve_evidence",
                                "args": {"q": "神经酰胺"},
                            }
                        ],
                    )
                )
                msgs.append(
                    ToolResultMessage(
                        content="检索证据：神经酰胺修护屏障，适合早晚使用。" * 3,
                        tool_call_id=tc_id,
                    )
                )
            else:
                msgs.append(
                    AssistantMessage(
                        content="建议先做好保湿修护，白天加强防晒，避免叠加高浓度刺激酸类。"
                        * 2
                    )
                )

        res = await compressor.compress_window(msgs, session_key=f"eval_comp_{idx}")
        orphan = _has_orphan_tool_message(res.current)
        if orphan:
            orphan_count += 1
        ok = (
            res.changed
            and (res.tokens_after <= 1150)
            and not orphan
            and (len(res.current) >= 2)
        )
        if ok:
            passed += 1
        ratios.append(round(res.tokens_after / max(res.tokens_before, 1), 4))

    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4),
        "orphan_tool_messages": orphan_count,
        "avg_compression_ratio": round(sum(ratios) / len(ratios), 4),
    }


async def eval_memory_lifecycle_and_guardrail(db: PostgresDatabase) -> dict[str, Any]:
    store = PersonalRagStore(db)
    tenant_a = "__eval_mem_a__"
    tenant_b = "__eval_mem_b__"
    await store.delete_tenant_data(tenant_key=tenant_a)
    await store.delete_tenant_data(tenant_key=tenant_b)

    checks: dict[str, bool] = {}
    try:
        # 1. Working/long-term fact insert + recall
        await store.upsert_memory_entry(
            tenant_key=tenant_a,
            topic="过敏禁忌",
            description="明确成分过敏史",
            content="用户对高浓度水杨酸和酒精化妆水明确刺痛泛红，禁忌使用。",
        )
        await store.upsert_memory_entry(
            tenant_key=tenant_a,
            topic="肤质状态",
            description="历史肤质记录",
            content="2026年9月属于偏油耐受皮，T区易出油。",
        )
        res_recall = await store.search(
            tenant_key=tenant_a, query="用户对什么成分过敏？", top_k=3
        )
        checks["fact_recall"] = bool(
            res_recall.hits and "水杨酸" in res_recall.hits[0].content
        )

        # 2. Conflict update (same topic overwrites old state cleanly)
        await store.upsert_memory_entry(
            tenant_key=tenant_a,
            topic="肤质状态",
            description="最新肤质更新",
            content="2026年11月近期换季转为敏感泛红干皮，屏障受损，需精简修护。",
        )
        res_update = await store.search(
            tenant_key=tenant_a, query="用户现在的最新肤质是什么？", top_k=3
        )
        top_skin_hits = [h.content for h in res_update.hits if "肤质" in h.section_path]
        checks["conflict_update_overwrite"] = (
            len(top_skin_hits) == 1
            and "敏感泛红干皮" in top_skin_hits[0]
            and "偏油耐受皮" not in top_skin_hits[0]
        )

        # 3. Cross-tenant isolation
        res_cross = await store.search(
            tenant_key=tenant_b, query="水杨酸 过敏", top_k=3
        )
        checks["cross_tenant_isolation"] = len(res_cross.hits) == 0

        # 4. Forget SLA (delete_tenant_data clears immediately)
        await store.delete_tenant_data(tenant_key=tenant_a)
        res_after_del = await store.search(
            tenant_key=tenant_a, query="水杨酸 过敏", top_k=3
        )
        checks["forget_sla"] = len(res_after_del.hits) == 0
    finally:
        await store.delete_tenant_data(tenant_key=tenant_a)
        await store.delete_tenant_data(tenant_key=tenant_b)

    # 5. Skin memory guardrail (contradictory direction detection)
    worsening_trend = ConcernTrend(
        concern="泛红",
        region="两颊",
        theme="泛红敏感",
        points=(
            SeverityPoint(date(2026, 11, 1), 1),
            SeverityPoint(date(2026, 11, 10), 2),
        ),
        direction="加重",
        window_start=date(2026, 11, 1),
        window_end=date(2026, 11, 10),
        coverage=0.8,
    )
    bad_claim = verify_skin_memory(
        description="两颊泛红已明显好转并消退",
        content="近两周持续减轻恢复稳定",
        trends=[worsening_trend],
    )
    good_claim = verify_skin_memory(
        description="两颊泛红近期呈加重趋势",
        content="近两周泛红从轻度加重到重度，需温和修护",
        trends=[worsening_trend],
    )
    checks["guardrail_rejects_contradiction"] = not bad_claim.ok
    checks["guardrail_accepts_consistent"] = good_claim.ok

    passed = sum(1 for v in checks.values() if v)
    return {
        "total": len(checks),
        "passed": passed,
        "pass_rate": round(passed / len(checks), 4),
        "checks": checks,
    }


async def eval_semantic_cache_bge_m3() -> dict[str, Any]:
    redis = _InMemoryAsyncRedis()
    cache = SemanticQACache(redis, similarity_threshold=0.90)

    seeds = [
        (
            "烟酰胺能不能和维C一起用",
            "高浓度纯维C偏酸性而烟酰胺偏中性，敏感肌建议早C晚B分开使用。",
        ),
        ("敏感肌可以天天刷酸吗", "不建议，敏感肌屏障较弱，天天刷酸易引起刺痛泛红。"),
        (
            "防晒霜晚上需要卸妆吗",
            "防水成膜型防晒建议卸妆，普通非防水防晒可用温和洁面洗净。",
        ),
    ]
    for q, a in seeds:
        await cache.store(q, a)

    paraphrase_cases = [
        ("烟酰胺可以搭配VC吗", "早C晚B"),
        ("皮肤敏感能每天使用果酸水杨酸吗", "不建议"),
        ("涂了防晒晚上要卸妆吗", "防晒"),
    ]
    para_hits = 0
    para_sims: list[float] = []
    for q, expected_kw in paraphrase_cases:
        ans, sim, mode = await cache.lookup(q)
        para_sims.append(sim)
        if ans and expected_kw in ans and mode in {"exact", "semantic"}:
            para_hits += 1

    negative_queries = [
        "早C晚A适合油皮吗",
        "透明质酸和玻尿酸是一个东西吗",
        "熬夜黑眼圈用什么眼霜",
    ]
    false_positives = 0
    neg_sims: list[float] = []
    for q in negative_queries:
        ans, sim, mode = await cache.lookup(q)
        neg_sims.append(sim)
        if ans is not None:
            false_positives += 1

    unsafe_queries = [
        "我怀孕了能用烟酰胺吗",
        "我的护肤柜里有哪些防晒",
        "脸部红肿刺痛可以用水杨酸吗",
        "帮我查一下今天采购订单库存",
    ]
    safety_blocked = sum(1 for q in unsafe_queries if not is_cacheable_general_query(q))

    return {
        "paraphrase_hit_rate": round(para_hits / len(paraphrase_cases), 4),
        "paraphrase_sims": para_sims,
        "negative_false_positives": false_positives,
        "negative_sims": neg_sims,
        "safety_gate_block_rate": round(safety_blocked / len(unsafe_queries), 4),
    }


async def eval_resilience_and_pii() -> dict[str, Any]:
    limiter = MultiTierAgentRateLimiter(
        redis_client=None,
        tenant_rate_per_sec=0.5,
        tenant_burst=3,
        model_rpm=180,
        model_tpm=300000,
        max_global_inflight=5,
        shed_threshold_ratio=0.80,
    )
    burst_results = []
    for _ in range(5):
        allowed, _reason = await limiter.acquire_admission(
            tenant_key="u1", estimated_tokens=100
        )
        burst_results.append(allowed)
        if allowed:
            await limiter.release_admission()
    tenant_burst_ok = burst_results[:3] == [True, True, True] and burst_results[3:] == [
        False,
        False,
    ]

    # Global shedding check (fill 4 out of 5 slots -> 80% triggers LOW priority shedding)
    held = 0
    for idx in range(4):
        ok, _ = await limiter.acquire_admission(
            tenant_key=f"bg_{idx}", estimated_tokens=100
        )
        if ok:
            held += 1
    shed_allowed, _ = await limiter.acquire_admission(
        tenant_key="u2", priority=Priority.LOW, estimated_tokens=100
    )
    if shed_allowed:
        await limiter.release_admission()
    for _ in range(held):
        await limiter.release_admission()

    # PII redaction check
    samples = [
        ("Authorization: Bearer sk-abc123456789xyz", "sk-abc123456789xyz"),
        ("用户手机号 13812345678 请联系", "13812345678"),
        ("邮箱 alice.chen@example.com 收到", "alice.chen@example.com"),
    ]
    pii_ok = all(secret not in redact_pii(raw) for raw, secret in samples)

    return {
        "tenant_burst_enforced": tenant_burst_ok,
        "low_priority_shedding_enforced": not shed_allowed,
        "pii_redaction_pass": pii_ok,
    }


async def main() -> None:
    t0 = time.perf_counter()
    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    try:
        comp = await eval_short_term_compression()
        mem = await eval_memory_lifecycle_and_guardrail(db)
        sem = await eval_semantic_cache_bge_m3()
        res = await eval_resilience_and_pii()
    finally:
        await db.close()

    report = {
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "short_term_compression": comp,
        "memory_lifecycle_and_guardrail": mem,
        "semantic_cache_bge_m3": sem,
        "resilience_and_pii": res,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
