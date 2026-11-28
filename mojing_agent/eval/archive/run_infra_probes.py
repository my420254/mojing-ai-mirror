"""Stage 3: Real Enterprise Infrastructure & Troubleshooting Probes.

Executes against live local containers & Volcengine Ark API:
1. TTFT Segmented Latency Probe:
   - Compares Legacy LLM Memory Filter (`_lite_model_select`) vs PG Hybrid RAG (`pgvector` HNSW + BM25)
   - Measures real streaming TTFT (`llm.prepared -> llm.first_event`) and total stream time across
     `doubao-seed-2-0-mini-260428`, `doubao-seed-2-0-lite-260428`, and `doubao-seed-2-0-pro-260215`
2. Redis Streams PEL Stuck Message & `XAUTOCLAIM` + DLQ Probe (`127.0.0.1:16379` `scaffold_redis`)
3. Kafka Consumer Lag Diagnosis (`get_watermark_offsets`) & Drain Probe (`127.0.0.1:19092` `scaffold_kafka`)
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

import asyncpg
import redis.asyncio as aioredis
from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from openai import AsyncOpenAI

from eval._schemas import load_tools

ROOT = Path(__file__).resolve().parent
REPORT_DIR = ROOT / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)


def _load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


MJ_ENV = _load_env_file(Path("/home/yang/mojing/mojing_agent/.env"))
ARK_BASE_URL = MJ_ENV.get(
    "VOLCENGINE_API_BASE", "https://ark.cn-beijing.volces.com/api/v3"
)
ARK_API_KEY = MJ_ENV.get("VOLCENGINE_MAIN_API_KEY", "")
ARK_PRO_MODEL = MJ_ENV.get("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215")
ARK_LITE_MODEL = MJ_ENV.get("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428")
ARK_MINI_MODEL = MJ_ENV.get(
    "VOLCENGINE_FIRST_TOKEN_MODEL", "doubao-seed-2-0-mini-260428"
)
PG_DSN = MJ_ENV.get(
    "AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing"
)
REDIS_URL = "redis://127.0.0.1:16379/0"
KAFKA_BOOTSTRAP = "127.0.0.1:19092"


# ==================== 1. TTFT & End-to-End Critical Path Probe ====================
async def probe_ttft_and_critical_path() -> dict[str, Any]:
    client = AsyncOpenAI(api_key=ARK_API_KEY, base_url=ARK_BASE_URL)
    conn = await asyncpg.connect(dsn=PG_DSN)
    tools = load_tools()[:16]  # Main agent tools

    try:
        # 1a. Time one pgvector nearest-neighbor query. This is not BM25, RRF, or a SQL metadata filter.
        t0 = time.perf_counter()
        sample_row = await conn.fetchrow(
            "SELECT embedding::text AS emb_txt FROM agent.skinvault_rag_chunks LIMIT 1;"
        )
        emb_txt = sample_row["emb_txt"]
        rows = await conn.fetch(
            """
            SELECT doc_id, title, 1.0 - (embedding <=> $1::vector) AS score
            FROM agent.skinvault_rag_chunks
            ORDER BY embedding <=> $1::vector
            LIMIT 5;
            """,
            emb_txt,
        )
        vector_topk_ms = (time.perf_counter() - t0) * 1000.0

        # 1b. Measure Legacy `_lite_model_select` LLM Memory Selection Latency (what Mojing did before)
        memory_candidates = [
            f"[{i}] 用户历史护肤记录条目 {i}：两颊角质层偏薄，对高浓度变性乙醇敏感。"
            for i in range(1, 21)
        ]
        t0 = time.perf_counter()
        await client.chat.completions.create(
            model=ARK_LITE_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "从以下20条记忆中选出与用户问题最相关的最多3条编号，以JSON数组返回，如[1,3]。",
                },
                {
                    "role": "user",
                    "content": "问题：兰蔻小黑瓶适合我吗？\n候选记忆：\n"
                    + "\n".join(memory_candidates),
                },
            ],
            temperature=0.0,
            max_tokens=32,
        )
        legacy_llm_memory_select_ms = (time.perf_counter() - t0) * 1000.0

        # 1c. Measure Streaming TTFT across Mini / Lite / Pro (with 16 tool schemas vs compact prompt)
        async def _measure_stream(
            model_name: str, with_tools: bool, runs: int = 3
        ) -> dict[str, float]:
            ttfts: list[float] = []
            totals: list[float] = []
            sys_prompt = (
                "你是魔镜智能护肤助手。请根据用户的皮肤状态与成分药理知识给出专业、温和、简洁的建议。"
                * 8
            )
            for r in range(runs):
                t_start = time.perf_counter()
                t_first: float | None = None
                kwargs: dict[str, Any] = {
                    "model": model_name,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {
                            "role": "user",
                            "content": f"我刚刷完水杨酸棉片，脸有点泛红，能马上涂Olay小白瓶吗？（测试轮次 {r + 1}）",
                        },
                    ],
                    "temperature": 0.2,
                    "max_tokens": 96,
                    "stream": True,
                }
                if with_tools:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = "none"
                stream = await client.chat.completions.create(**kwargs)
                async for chunk in stream:
                    delta = chunk.choices[0].delta if chunk.choices else None
                    if delta and (delta.content or getattr(delta, "tool_calls", None)):
                        if t_first is None:
                            t_first = (time.perf_counter() - t_start) * 1000.0
                t_total = (time.perf_counter() - t_start) * 1000.0
                ttfts.append(t_first if t_first is not None else t_total)
                totals.append(t_total)
            ttfts.sort()
            totals.sort()
            return {
                "ttft_min_ms": round(ttfts[0], 2),
                "ttft_p50_ms": round(ttfts[len(ttfts) // 2], 2),
                "ttft_max_ms": round(ttfts[-1], 2),
                "total_stream_p50_ms": round(totals[len(totals) // 2], 2),
            }

        mini_no_tools = await _measure_stream(ARK_MINI_MODEL, with_tools=False, runs=3)
        lite_with_tools = await _measure_stream(ARK_LITE_MODEL, with_tools=True, runs=3)
        pro_with_tools = await _measure_stream(ARK_PRO_MODEL, with_tools=True, runs=3)
        pro_compact = await _measure_stream(ARK_PRO_MODEL, with_tools=False, runs=3)

        # These sums are two separate timers added together. They are not one user turn.
        separate_sum_before_ms = round(
            legacy_llm_memory_select_ms + pro_with_tools["ttft_p50_ms"], 2
        )
        separate_sum_after_ms = round(vector_topk_ms + pro_with_tools["ttft_p50_ms"], 2)

        return {
            "pre_llm_retrieval_comparison": {
                "lite_memory_select_20_items_ms": round(legacy_llm_memory_select_ms, 2),
                "pgvector_nearest_neighbor_top5_ms": round(vector_topk_ms, 2),
                "separate_call_time_ratio": round(
                    legacy_llm_memory_select_ms / max(vector_topk_ms, 0.1), 1
                ),
                "includes_bm25": False,
                "includes_rrf": False,
                "includes_sql_metadata_filter": False,
                "note": "向量查询用表里已有的一行向量做 Top-5。它和 Lite 挑选 20 条记忆是两次分开的计时，不是一条混合检索链路。",
            },
            "model_streaming_ttft": {
                f"mini ({ARK_MINI_MODEL}, filler)": mini_no_tools,
                f"lite ({ARK_LITE_MODEL}, 16 tools)": lite_with_tools,
                f"pro ({ARK_PRO_MODEL}, 16 tools)": pro_with_tools,
                f"pro ({ARK_PRO_MODEL}, compact no tools)": pro_compact,
            },
            "sum_of_separate_probes_ms": {
                "lite_memory_select_plus_pro_ttft": separate_sum_before_ms,
                "vector_topk_plus_pro_ttft": separate_sum_after_ms,
                "note": "两段计时相加，不是一次用户请求的首字时间。",
            },
        }
    finally:
        await conn.close()


# ==================== 2. Redis Streams PEL Stuck Message & XAUTOCLAIM Probe ====================
async def probe_redis_streams_pel_recovery() -> dict[str, Any]:
    r = aioredis.from_url(REDIS_URL, decode_responses=True)
    stream_key = "mojing:eval:inbound_stream"
    dlq_key = "mojing:eval:inbound_dlq"
    group_name = "cg_mojing_agent_workers"
    try:
        await r.delete(stream_key, dlq_key)
        await r.xgroup_create(stream_key, group_name, id="0-0", mkstream=True)

        # 1. Produce 10 inbound user messages
        msg_ids: list[str] = []
        for i in range(1, 11):
            mid = await r.xadd(
                stream_key,
                {
                    "request_id": f"req_{1000 + i}",
                    "tenant_key": f"user_{(i % 3) + 1}",
                    "query": f"测试护肤咨询消息 #{i}",
                    "ts": str(int(time.time() * 1000)),
                },
            )
            msg_ids.append(mid)

        # 2. Simulate `worker-crashed-01` pulling 4 messages without XACK
        crashed_read = await r.xreadgroup(
            groupname=group_name,
            consumername="worker-crashed-01",
            streams={stream_key: ">"},
            count=4,
        )
        # Simulate poison message #1 being retried 3 times so delivery_count reaches 4 -> triggers DLQ
        poison_entry_id = crashed_read[0][1][0][0]
        for _ in range(3):
            await r.xclaim(
                stream_key,
                group_name,
                "worker-crashed-01",
                min_idle_time=0,
                message_ids=[poison_entry_id],
            )

        await asyncio.sleep(0.06)  # 60ms idle time (> 50ms threshold for test probe)

        # 3. Inspect PEL before recovery using XPENDING
        pending_before = await r.xpending_range(
            stream_key, group_name, min="-", max="+", count=20
        )

        # 4. Run Enterprise XAUTOCLAIM Reconciler from `worker-healthy-02`
        t0 = time.perf_counter()
        next_start_id, claimed_entries, _ = await r.xautoclaim(
            name=stream_key,
            groupname=group_name,
            consumername="worker-healthy-02",
            min_idle_time=50,
            start_id="0-0",
            count=10,
        )

        recovered_count = 0
        dlq_routed_count = 0
        idempotent_locked_count = 0
        pending_delivery_map = {
            item["message_id"]: item["times_delivered"] for item in pending_before
        }

        for entry_id, fields in claimed_entries:
            deliveries = pending_delivery_map.get(entry_id, 1)
            req_id = fields["request_id"]
            if deliveries > 3:
                # Exceeded max retry -> push to DLQ and XACK
                await r.xadd(
                    dlq_key,
                    {
                        **fields,
                        "orig_entry_id": entry_id,
                        "reason": f"max_deliveries_exceeded ({deliveries})",
                    },
                )
                await r.xack(stream_key, group_name, entry_id)
                dlq_routed_count += 1
            else:
                # Idempotency guard via SET NX EX
                lock_key = f"mojing:eval:idem:{req_id}"
                acquired = await r.set(lock_key, "done", ex=60, nx=True)
                if acquired:
                    idempotent_locked_count += 1
                await r.xack(stream_key, group_name, entry_id)
                recovered_count += 1

        # 5. Also consume the remaining 6 normal messages on `worker-healthy-02`
        normal_read = await r.xreadgroup(
            groupname=group_name,
            consumername="worker-healthy-02",
            streams={stream_key: ">"},
            count=10,
        )
        normal_acked = 0
        if normal_read:
            for _, entries in normal_read:
                for eid, _ in entries:
                    await r.xack(stream_key, group_name, eid)
                    normal_acked += 1

        reconcile_ms = (time.perf_counter() - t0) * 1000.0
        pending_after = await r.xpending(stream_key, group_name)
        dlq_len = await r.xlen(dlq_key)

        return {
            "redis_target": REDIS_URL,
            "stream_key": stream_key,
            "consumer_group": group_name,
            "total_messages_produced": 10,
            "crashed_worker_unacked_pel": len(pending_before),
            "pel_snapshot_before_recovery": [
                {
                    "entry_id": item["message_id"],
                    "consumer": item["consumer"],
                    "idle_ms": item["time_since_delivered"],
                    "times_delivered": item["times_delivered"],
                }
                for item in pending_before
            ],
            "xautoclaim_claimed_count": len(claimed_entries),
            "reclaimed_and_processed_ok": recovered_count,
            "poison_routed_to_dlq": dlq_routed_count,
            "normal_messages_acked": normal_acked,
            "pel_pending_after_recovery": pending_after["pending"],
            "dlq_final_length": dlq_len,
            "reconcile_latency_ms": round(reconcile_ms, 2),
        }
    finally:
        await r.close()


# ==================== 3. Kafka Consumer Lag & Async Drain Probe ====================
def probe_kafka_consumer_lag_and_drain() -> dict[str, Any]:
    topic = f"mojing.skin.analysis.probe.{uuid.uuid4().hex[:6]}"
    group_id = f"mojing-skin-worker-{uuid.uuid4().hex[:6]}"

    admin = AdminClient({"bootstrap.servers": KAFKA_BOOTSTRAP})
    fs = admin.create_topics([NewTopic(topic, num_partitions=1, replication_factor=1)])
    for _, f in fs.items():
        try:
            f.result(timeout=10)
        except Exception:
            pass

    # 1. Produce burst of 20 async skin_analysis events
    producer = Producer(
        {"bootstrap.servers": KAFKA_BOOTSTRAP, "client.id": "mojing-probe-producer"}
    )
    t_prod_start = time.perf_counter()
    for i in range(20):
        payload = json.dumps(
            {
                "job_id": f"skin_job_{2000 + i}",
                "tenant_key": f"user_{(i % 4) + 1}",
                "event_type": "skin_analysis_completed",
                "seq": i,
            }
        ).encode("utf-8")
        producer.produce(topic, key=f"user_{(i % 4) + 1}".encode(), value=payload)
    producer.flush(timeout=10)
    produce_20_ms = (time.perf_counter() - t_prod_start) * 1000.0

    # 2. Consumer reads only first 8 messages (simulating slow synchronous LLM callback bottleneck)
    consumer = Consumer(
        {
            "bootstrap.servers": KAFKA_BOOTSTRAP,
            "group.id": group_id,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe([topic])

    read_first_batch = 0
    deadline = time.time() + 10.0
    last_msg = None
    while read_first_batch < 8 and time.time() < deadline:
        msg = consumer.poll(0.5)
        if msg is None or msg.error():
            continue
        read_first_batch += 1
        last_msg = msg

    if last_msg is not None:
        consumer.commit(message=last_msg, asynchronous=False)

    # 3. Run Enterprise Kafka Lag Diagnostic (`get_watermark_offsets` vs `committed`)
    tp = TopicPartition(topic, 0)
    low_offset, high_offset = consumer.get_watermark_offsets(tp, timeout=5.0)
    committed_list = consumer.committed([tp], timeout=5.0)
    committed_offset = (
        committed_list[0].offset
        if committed_list and committed_list[0].offset >= 0
        else 0
    )
    lag_during_backlog = high_offset - committed_offset

    # 4. Drain remaining messages asynchronously & commit
    t_drain_start = time.perf_counter()
    drained_count = 0
    while (read_first_batch + drained_count) < 20 and time.time() < deadline:
        msg = consumer.poll(0.5)
        if msg is None or msg.error():
            continue
        drained_count += 1
        last_msg = msg

    if last_msg is not None:
        consumer.commit(message=last_msg, asynchronous=False)
    drain_ms = (time.perf_counter() - t_drain_start) * 1000.0

    _, high_after = consumer.get_watermark_offsets(tp, timeout=5.0)
    committed_after_list = consumer.committed([tp], timeout=5.0)
    committed_after = (
        committed_after_list[0].offset
        if committed_after_list and committed_after_list[0].offset >= 0
        else 0
    )
    lag_after_drain = high_after - committed_after
    consumer.close()

    return {
        "kafka_bootstrap": KAFKA_BOOTSTRAP,
        "topic": topic,
        "consumer_group": group_id,
        "messages_produced": 20,
        "produce_20_messages_ms": round(produce_20_ms, 2),
        "backlog_diagnostic_snapshot": {
            "low_watermark": low_offset,
            "high_watermark": high_offset,
            "committed_offset": committed_offset,
            "measured_consumer_lag": lag_during_backlog,
        },
        "after_async_worker_drain": {
            "drained_remaining_messages": drained_count,
            "committed_offset_after": committed_after,
            "measured_consumer_lag_after": lag_after_drain,
            "drain_12_messages_ms": round(drain_ms, 2),
        },
    }


async def main() -> None:
    print("Running Probe 1: TTFT & Critical Path...")
    ttft_report = await probe_ttft_and_critical_path()
    print("Running Probe 2: Redis Streams PEL & XAUTOCLAIM...")
    redis_report = await probe_redis_streams_pel_recovery()
    print("Running Probe 3: Kafka Consumer Lag & Async Drain...")
    kafka_report = await asyncio.to_thread(probe_kafka_consumer_lag_and_drain)

    full_report = {
        "ttft_and_critical_path": ttft_report,
        "redis_streams_pel_recovery": redis_report,
        "kafka_consumer_lag_probe": kafka_report,
    }
    out_path = REPORT_DIR / "infra_probes_report.json"
    out_path.write_text(
        json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("=== STAGE 3: INFRASTRUCTURE PROBES REPORT ===")
    print(json.dumps(full_report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
