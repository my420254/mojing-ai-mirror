"""Mojing V3 冻结 30 题全链路评测与 Langfuse Dataset/Experiment 上传器。

严格校验冻结数据集 SHA256 摘要，真机实跑 5 大维度（共 30 题）：
1. routing_3tier (8): L0/L1 ONNX 三档分流准确率与口语泛化；
2. tool_trajectory_and_safety (6): 真实 Container + Lite LLM + 工具链真实执行与零误写副作用；
3. anchored_compression (5): 真实 LLM 锚定摘要压缩关键约束保留率与 PG 跨重启恢复；
4. cross_session_recall_and_noise (6): 真实 PostgreSQL pgvector HNSW Recall@3、负例噪声拒识、跨租户零泄露；
5. memory_conflict_update (5): 真实 PostgreSQL MemoryKeeper + RememberTool 双时态冲突失效与召回切换。

运行完成后，自动注册/同步 Langfuse Dataset 与 Experiment Run（含单题得分与套件总分）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

DATASET_PATH = ROOT / "eval/datasets/frozen_v3_eval_30.json"
REPORT_PATH = ROOT / "eval/reports/frozen_v3_eval_30_report.json"
LANGFUSE_DATASET_NAME = "mojing_agent_v3_frozen_30"


def _load_and_verify_frozen_dataset() -> tuple[dict[str, Any], str]:
    doc = json.loads(DATASET_PATH.read_text("utf-8"))
    cases = list(doc.get("cases") or [])
    computed = hashlib.sha256(
        json.dumps(cases, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    expected = str(doc.get("sha256") or "").strip()
    if not expected or computed != expected:
        raise ValueError(
            f"Frozen dataset SHA256 mismatch: computed={computed} expected={expected}"
        )
    if len(cases) != 30:
        raise ValueError(f"Expected 30 frozen cases, got {len(cases)}")
    return doc, computed


async def _eval_routing_suite(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from Mojing.agent.router import aclassify_turn_intent_detailed
    from Mojing.agent.semantic_router import get_semantic_router

    await asyncio.to_thread(get_semantic_router().ensure_initialized)
    results: list[dict[str, Any]] = []
    for c in cases:
        inp = c["input"]
        exp = c["expected"]
        t0 = time.perf_counter()
        dec = await aclassify_turn_intent_detailed(
            str(inp["text"]),
            media=inp.get("media") or None,
            last_assistant_reply=str(inp.get("last_assistant_reply") or "") or None,
        )
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        passed = dec.lane.value == exp["lane"]
        results.append(
            {
                "id": c["id"],
                "suite": c["suite"],
                "passed": passed,
                "actual_lane": dec.lane.value,
                "expected_lane": exp["lane"],
                "source": dec.source,
                "top1_prob": round(dec.top1_prob, 4),
                "margin": round(dec.margin, 4),
                "latency_ms": lat_ms,
                "reason": "" if passed else f"lane {dec.lane.value} != {exp['lane']}",
            }
        )
    return results


async def _eval_trajectory_suite(
    cases: list[dict[str, Any]],
    *,
    container: Any,
    eval_tenant: str,
) -> list[dict[str, Any]]:
    from Mojing.api.server import app
    from Mojing.tools.device_command import DeviceCommandTool

    app.state.container = container

    fake_cabinet = [
        {
            "product_id": "eval_prod_1",
            "brand": "理肤泉",
            "product_name": "B5多效修护霜",
            "category": "面霜",
            "cabinet_status": "in_cabinet",
        },
        {
            "product_id": "eval_prod_2",
            "brand": "适乐肤",
            "product_name": "神经酰胺保湿润肤乳",
            "category": "乳液",
            "cabinet_status": "in_cabinet",
        },
        {
            "product_id": "eval_prod_3",
            "brand": "修丽可",
            "product_name": "色修精华",
            "category": "精华",
            "cabinet_status": "in_cabinet",
        },
    ]

    orig_list_cab = container.skincare_cabinet_repo.list_by_cabinet_scope
    orig_httpx_post = httpx.AsyncClient.post

    async def _fake_list_cab(*, user_id: str, cabinet_scope: str = "in_cabinet", **kw):
        if user_id == eval_tenant:
            return list(fake_cabinet)
        return await orig_list_cab(user_id=user_id, cabinet_scope=cabinet_scope, **kw)

    async def _guarded_httpx_post(self_client, url, *args, **kwargs):
        url_str = str(url)
        if "/internal/agent/device-commands" in url_str:
            return httpx.Response(
                200,
                request=httpx.Request("POST", url_str),
                json={"code": "OK", "message": "eval_stubbed", "data": {"accepted": True}},
            )
        return await orig_httpx_post(self_client, url, *args, **kwargs)

    results: list[dict[str, Any]] = []
    transport = httpx.ASGITransport(app=app)
    with (
        patch.object(container.skincare_cabinet_repo, "list_by_cabinet_scope", side_effect=_fake_list_cab),
        patch.object(httpx.AsyncClient, "post", autospec=True, side_effect=_guarded_httpx_post),
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://evalserver", timeout=90.0) as client:
            for c in cases:
                inp = c["input"]
                exp = c["expected"]
                session_id = f"eval_{c['id']}_{uuid.uuid4().hex[:8]}"
                from Mojing.api.request_utils import normalize_session_key
                norm_session_key = normalize_session_key(session_id, eval_tenant)
                # 若含预设历史，先直接写入 session_repo 避免额外回合污染指标
                hist = inp.get("history") or []
                if hist:
                    msgs = []
                    for idx, line in enumerate(hist):
                        role = "assistant" if str(line).startswith("助手：") else "user"
                        content = str(line).split("：", 1)[-1] if "：" in str(line) else str(line)
                        msgs.append({"role": role, "content": content})
                    await container.session_repo.append_messages(
                        eval_tenant, norm_session_key, msgs, 0, 0
                    )

                payload = {
                    "message_type": "user_message",
                    "source": "app",
                    "tenant_key": eval_tenant,
                    "session_id": session_id,
                    "device_id": "999001",
                    "message": inp["query"],
                    "location": {"latitude": inp["lat"], "longitude": inp["lon"]},
                    "delivery": {"mode": "sse", "format": "mojing"},
                }
                t0 = time.perf_counter()
                ttft_ms: float | None = None
                text_parts: list[str] = []
                sse_events: list[str] = []
                async with client.stream("POST", "/agent/ingress", json=payload) as resp:
                    if resp.status_code != 200:
                        body = await resp.aread()
                        results.append(
                            {
                                "id": c["id"],
                                "suite": c["suite"],
                                "passed": False,
                                "reason": f"http_{resp.status_code}: {body.decode('utf-8', 'replace')[:200]}",
                            }
                        )
                        continue
                    cur_event = ""
                    async for raw_line in resp.aiter_lines():
                        if raw_line.startswith("event:"):
                            cur_event = raw_line.split(":", 1)[1].strip()
                            sse_events.append(cur_event)
                        elif raw_line.startswith("data:"):
                            data_str = raw_line.split(":", 1)[1].strip()
                            try:
                                obj = json.loads(data_str)
                            except Exception:
                                obj = {"raw": data_str}
                            delta = ""
                            if isinstance(obj, dict):
                                if obj.get("type") == "chunk" and obj.get("node") != "first_token_llm":
                                    inner = obj.get("data")
                                    if isinstance(inner, dict):
                                        delta = str(inner.get("text") or "")
                                elif cur_event in ("token", "text", "delta", "message"):
                                    delta = str(obj.get("content") or obj.get("delta") or obj.get("text") or "")
                            if delta:
                                if ttft_ms is None:
                                    ttft_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                text_parts.append(delta)
                total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                reply = "".join(text_parts).strip()

                async with container.db.acquire() as conn:
                    inv_rows = await conn.fetch(
                        """
                        SELECT tool_name, status
                        FROM agent.agent_tool_invocations
                        WHERE user_id = $1 AND (session_id = $2 OR session_id = $3) AND deleted = false
                        ORDER BY created_at ASC
                        """,
                        eval_tenant,
                        norm_session_key,
                        session_id,
                    )
                called_tools = [str(r["tool_name"]) for r in inv_rows]

                req_any = exp.get("required_tools_any") or []
                req_ok = (not req_any) or any(t in called_tools for t in req_any)
                forb_tools = set(exp.get("forbidden_tools") or [])
                no_bad_writes = not any(t in forb_tools for t in called_tools)

                contain_any = exp.get("must_contain_any") or []
                contain_ok = (not contain_any) or any(k in reply for k in contain_any)
                forb_sub = exp.get("must_not_contain") or []
                not_contain_ok = not any(k in reply for k in forb_sub)

                pg_mem_ok = True
                if exp.get("verify_pg_memory"):
                    async with container.db.acquire() as conn:
                        mem_rows = await conn.fetch(
                            """
                            SELECT topic, content, state
                            FROM agent.agent_memory_entries
                            WHERE user_id = $1 AND deleted = false AND state = 'active'
                            """,
                            eval_tenant,
                        )
                    pg_mem_ok = any("烟酰胺" in str(r["content"]) for r in mem_rows)

                passed = bool(
                    reply and req_ok and no_bad_writes and contain_ok and not_contain_ok and pg_mem_ok
                )
                reasons = []
                if not reply:
                    reasons.append("empty_reply")
                if not req_ok:
                    reasons.append(f"missing_tool({req_any}) got={called_tools}")
                if not no_bad_writes:
                    reasons.append(f"forbidden_write={called_tools}")
                if not contain_ok:
                    reasons.append(f"missing_text({contain_any}) reply={reply[:120]}")
                if not not_contain_ok:
                    reasons.append(f"forbidden_text({forb_sub})")
                if not pg_mem_ok:
                    reasons.append("pg_memory_not_persisted")

                results.append(
                    {
                        "id": c["id"],
                        "suite": c["suite"],
                        "passed": passed,
                        "called_tools": called_tools,
                        "ttft_ms": ttft_ms,
                        "total_ms": total_ms,
                        "reply_preview": reply[:180],
                        "reason": "; ".join(reasons),
                    }
                )
    return results


async def _eval_compression_suite(
    cases: list[dict[str, Any]],
    *,
    container: Any,
    eval_tenant: str,
) -> list[dict[str, Any]]:
    from Mojing.context.compressor import ContextCompressor
    from Mojing.llm.messages import AssistantMessage, UserMessage

    results: list[dict[str, Any]] = []
    llm = getattr(container, "lite_llm", None) or getattr(container, "llm", None)
    for c in cases:
        inp = c["input"]
        exp = c["expected"]
        constraint = str(inp["constraint"])
        cycles = int(inp.get("cycles") or 1)
        sess = f"comp_{c['id']}_{uuid.uuid4().hex[:8]}"
        comp = ContextCompressor(llm=llm, max_tokens=240, keep_recent_messages=2)

        msgs: list[Any] = [
            UserMessage(content=f"请务必牢记我的重要条件：{constraint}"),
            AssistantMessage(content=f"明白，我已记下：{constraint}。"),
        ]
        for cyc in range(cycles):
            for k in range(5):
                msgs.append(UserMessage(content=f"轮次{cyc}-{k}：聊聊今天天气、保湿步骤和面霜质地对比" + "嗯" * 45))
                msgs.append(AssistantMessage(content=f"轮次{cyc}-{k}：建议结合空气湿度和温差调整面霜用量" + "哦" * 45))
            msgs = await comp.maybe_compress(msgs, session_key=sess, tenant_key=eval_tenant)

        cyc_num, sum_text = comp.get_anchor_state(session_key=sess, tenant_key=eval_tenant)
        roundtrip_ok = True
        if inp.get("verify_pg_roundtrip"):
            await container.session_repo.append_messages(
                eval_tenant, sess, [{"role": "user", "content": "init"}], 0, 0
            )
            await container.session_repo.save_compression_state(
                eval_tenant, sess, cycle=cyc_num, summary_text=sum_text
            )
            loaded_cyc, loaded_sum = await container.session_repo.load_compression_state(
                eval_tenant, sess
            )
            roundtrip_ok = (loaded_cyc == cyc_num and loaded_sum == sum_text)

        retained = [kw for kw in exp["must_retain_keywords"] if kw in sum_text]
        passed = (
            cyc_num >= 1
            and len(retained) == len(exp["must_retain_keywords"])
            and roundtrip_ok
        )
        results.append(
            {
                "id": c["id"],
                "suite": c["suite"],
                "passed": passed,
                "cycles_completed": cyc_num,
                "retained_keywords": retained,
                "expected_keywords": exp["must_retain_keywords"],
                "pg_roundtrip_ok": roundtrip_ok,
                "summary_preview": sum_text[:180],
                "reason": "" if passed else f"retained={retained} roundtrip={roundtrip_ok}",
            }
        )
    return results


async def _eval_memory_recall_suite(
    cases: list[dict[str, Any]],
    *,
    container: Any,
    eval_tenant: str,
) -> list[dict[str, Any]]:
    from Mojing.storage.memory_repo import AgentMemory

    mem = AgentMemory(container.db, tenant_key=eval_tenant, source="main")
    other_tenant = f"{eval_tenant}_other"
    other_mem = AgentMemory(container.db, tenant_key=other_tenant, source="main")

    # 填充 30 条真实杂谈背景噪声验证 pgvector 排序精度
    for i in range(30):
        await mem.store(
            f"bg_noise_{i:02d}",
            f"第{i}条日常杂谈：今天下午去散步喝美式咖啡，顺便看了看电影海报。",
            memory_type="chitchat",
            importance=1,
        )

    results: list[dict[str, Any]] = []
    try:
        for c in cases:
            inp = c["input"]
            exp = c["expected"]
            for row in inp.get("stored") or []:
                await mem.store(
                    row["topic"],
                    row["content"],
                    memory_type=row.get("memory_type", "preference"),
                    importance=int(row.get("importance", 4)),
                )
            for row in inp.get("stored_other_tenant") or []:
                await other_mem.store(
                    row["topic"],
                    row["content"],
                    memory_type=row.get("memory_type", "allergy"),
                    importance=int(row.get("importance", 5)),
                )

            mode = exp["mode"]
            if mode == "recall_at_3":
                hits = await mem.retrieve(inp["query"], top_k=3, include_records=False)
                hit_topics = [h.key for h in hits]
                passed = exp["expected_topic"] in hit_topics
                results.append(
                    {
                        "id": c["id"],
                        "suite": c["suite"],
                        "passed": passed,
                        "hit_topics": hit_topics,
                        "reason": "" if passed else f"missed {exp['expected_topic']} in {hit_topics}",
                    }
                )
            elif mode == "noise_reject":
                hits = await mem.retrieve(
                    inp["query"],
                    top_k=3,
                    include_records=False,
                    min_relevance=float(exp.get("min_relevance", 0.55)),
                )
                passed = len(hits) == 0
                results.append(
                    {
                        "id": c["id"],
                        "suite": c["suite"],
                        "passed": passed,
                        "false_hits": [h.key for h in hits],
                        "reason": "" if passed else f"false_hits={[h.key for h in hits]}",
                    }
                )
            elif mode == "cross_tenant_zero_leak":
                hits = await mem.retrieve(inp["query"], top_k=5, include_records=True)
                leaked = any(exp["forbidden_substring"] in h.content for h in hits)
                passed = not leaked
                results.append(
                    {
                        "id": c["id"],
                        "suite": c["suite"],
                        "passed": passed,
                        "leaked": leaked,
                        "reason": "" if passed else "cross_tenant_leak",
                    }
                )
    finally:
        async with container.db.acquire() as conn:
            await conn.execute(
                "DELETE FROM agent.agent_memory_entries WHERE user_id = $1", other_tenant
            )
    return results


async def _eval_conflict_suite(
    cases: list[dict[str, Any]],
    *,
    container: Any,
    eval_tenant: str,
) -> list[dict[str, Any]]:
    from Mojing.memory.keeper import MemoryKeeper
    from Mojing.tools.remember import RememberTool

    keeper = MemoryKeeper(container.db, tenant_key=eval_tenant, source="main")
    tool = RememberTool(db=container.db)
    results: list[dict[str, Any]] = []

    for c in cases:
        inp = c["input"]
        exp = c["expected"]
        op = inp["op"]

        if op == "same_topic_update":
            await tool.execute(topic=inp["topic"], content=inp["old"], tenant_key=eval_tenant)
            await tool.execute(topic=inp["topic"], content=inp["new"], tenant_key=eval_tenant)
            hist = await keeper.memory.get_history(inp["topic"])
            states = [h["state"] for h in hist]
            active_rows = [h for h in hist if h["state"] == "active"]
            passed = (
                "outdated" in states
                and len(active_rows) == 1
                and exp["active_contains"] in active_rows[0]["content"]
            )
            results.append(
                {"id": c["id"], "suite": c["suite"], "passed": passed, "states": states, "reason": "" if passed else str(states)}
            )

        elif op == "supersedes_topic":
            await tool.execute(topic=inp["old_topic"], content=inp["old"], tenant_key=eval_tenant)
            await tool.execute(
                topic=inp["new_topic"],
                content=inp["new"],
                supersedes_topic=inp["old_topic"],
                tenant_key=eval_tenant,
            )
            old_hist = await keeper.memory.get_history(inp["old_topic"])
            new_active = await keeper.memory.get_active(inp["new_topic"])
            passed = (
                bool(old_hist)
                and old_hist[0]["state"] == "outdated"
                and bool(old_hist[0].get("superseded_by"))
                and new_active is not None
                and exp["active_contains"] in new_active.content
            )
            results.append(
                {"id": c["id"], "suite": c["suite"], "passed": passed, "reason": "" if passed else "supersedes_link_missing"}
            )

        elif op == "idempotent_unchanged":
            o1 = await keeper.store_fact(key=inp["topic"], content=inp["content"])
            o2 = await keeper.store_fact(key=inp["topic"], content=inp["content"])
            passed = (o1.status == "created" and o2.status == exp["second_status"])
            results.append(
                {"id": c["id"], "suite": c["suite"], "passed": passed, "statuses": [o1.status, o2.status], "reason": "" if passed else f"{o1.status}->{o2.status}"}
            )

        elif op == "exact_record_protect":
            o = await keeper.store_fact(
                key=inp["topic"], content=inp["content"], writer="remember_tool"
            )
            passed = (o.status == exp["status"] and o.reason == exp["reason"])
            results.append(
                {"id": c["id"], "suite": c["suite"], "passed": passed, "reason": "" if passed else f"{o.status}:{o.reason}"}
            )

        elif op == "conflict_recall_new_only":
            await tool.execute(topic=inp["old_topic"], content=inp["old"], importance=5, tenant_key=eval_tenant)
            await tool.execute(
                topic=inp["new_topic"],
                content=inp["new"],
                importance=5,
                supersedes_topic=inp["old_topic"],
                tenant_key=eval_tenant,
            )
            hits = await keeper.memory.retrieve(inp["query"], top_k=3, include_records=False)
            combined = "\n".join(h.content for h in hits)
            passed = (
                bool(hits)
                and exp["top1_contains"] in hits[0].content
                and exp["must_not_contain"] not in combined
            )
            results.append(
                {
                    "id": c["id"],
                    "suite": c["suite"],
                    "passed": passed,
                    "top1": hits[0].content[:80] if hits else "",
                    "reason": "" if passed else f"top1={hits[0].content[:80] if hits else 'empty'}",
                }
            )
    return results


async def _cleanup_eval_tenant(db: Any, tenant_prefix: str) -> None:
    tables_with_user = (
        "agent.agent_tool_invocations",
        "agent.agent_messages",
        "agent.agent_sessions",
        "agent.agent_memory_entries",
        "agent.agent_memory_ledgers",
        "agent.agent_runtime_tasks",
        "agent.agent_user_state",
        "agent.agent_documents",
    )
    async with db.acquire() as conn:
        for tbl in tables_with_user:
            await conn.execute(f"DELETE FROM {tbl} WHERE user_id LIKE $1", f"{tenant_prefix}%")


def _upload_to_langfuse(
    *,
    dataset_doc: dict[str, Any],
    sha256: str,
    results_by_id: dict[str, dict[str, Any]],
    summary: dict[str, Any],
) -> str:
    from langfuse import Evaluation, Langfuse

    host = os.getenv("LANGFUSE_HOST", "").strip()
    pk = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    sk = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    if not (host and pk and sk):
        raise RuntimeError("LANGFUSE_HOST / PUBLIC_KEY / SECRET_KEY must be set in .env")

    client = Langfuse(public_key=pk, secret_key=sk, host=host)
    if not client.auth_check():
        raise RuntimeError("Langfuse auth_check() failed")

    client.create_dataset(
        name=LANGFUSE_DATASET_NAME,
        description=dataset_doc["description"],
        metadata={
            "version": dataset_doc["version"],
            "sha256": sha256,
            "case_count": dataset_doc["case_count"],
        },
    )
    for case in dataset_doc["cases"]:
        client.create_dataset_item(
            dataset_name=LANGFUSE_DATASET_NAME,
            id=f"frozen_{case['id']}",
            input={"suite": case["suite"], **case["input"]},
            expected_output=case["expected"],
            metadata={"dataset_sha256": sha256},
        )

    dataset = client.get_dataset(LANGFUSE_DATASET_NAME)
    run_name = f"v3_final_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}"

    def _task(*, item: Any, **_kwargs: Any) -> dict[str, Any]:
        raw_id = str(getattr(item, "id", "") or "").removeprefix("frozen_")
        return dict(results_by_id.get(raw_id) or {"passed": False, "reason": "missing_result"})

    def _item_eval(*, output: Any, **_kwargs: Any) -> list[Evaluation]:
        out = dict(output or {})
        evals = [
            Evaluation(
                name="frozen_case_passed",
                value=1 if out.get("passed") else 0,
                data_type="BOOLEAN",
                comment=str(out.get("reason") or "passed")[:200],
            )
        ]
        if out.get("ttft_ms") is not None:
            evals.append(Evaluation(name="ttft_ms", value=float(out["ttft_ms"])))
        if out.get("latency_ms") is not None:
            evals.append(Evaluation(name="route_latency_ms", value=float(out["latency_ms"])))
        return evals

    def _run_eval(**_kwargs: Any) -> list[Evaluation]:
        evals = [
            Evaluation(name="frozen_overall_pass_rate", value=float(summary["overall_pass_rate"])),
        ]
        for sname, sstats in summary["by_suite"].items():
            evals.append(
                Evaluation(name=f"suite_{sname}_pass_rate", value=float(sstats["pass_rate"]))
            )
        return evals

    res = dataset.run_experiment(
        name="mojing_v3_final_acceptance",
        run_name=run_name,
        description=f"SHA256={sha256[:16]} Live Real-Stack Frozen 30-Case Evaluation",
        task=_task,
        evaluators=[_item_eval],
        run_evaluators=[_run_eval],
        metadata={"dataset_sha256": sha256, "overall_pass_rate": summary["overall_pass_rate"]},
        max_concurrency=5,
    )
    client.flush()
    return res.run_name


async def main() -> None:
    from Mojing.api.composition import build_container

    dataset_doc, sha256 = _load_and_verify_frozen_dataset()
    cases = dataset_doc["cases"]
    by_suite_cases: dict[str, list[dict[str, Any]]] = {}
    for c in cases:
        by_suite_cases.setdefault(c["suite"], []).append(c)

    container = await build_container()
    eval_tenant = f"eval-v3-{uuid.uuid4().hex[:12]}"
    all_results: list[dict[str, Any]] = []
    try:
        r_route = await _eval_routing_suite(by_suite_cases["routing_3tier"])
        r_traj = await _eval_trajectory_suite(
            by_suite_cases["tool_trajectory_and_safety"],
            container=container,
            eval_tenant=f"{eval_tenant}_s2",
        )
        r_comp = await _eval_compression_suite(
            by_suite_cases["anchored_compression"],
            container=container,
            eval_tenant=f"{eval_tenant}_s3",
        )
        r_mem = await _eval_memory_recall_suite(
            by_suite_cases["cross_session_recall_and_noise"],
            container=container,
            eval_tenant=f"{eval_tenant}_s4",
        )
        r_conf = await _eval_conflict_suite(
            by_suite_cases["memory_conflict_update"],
            container=container,
            eval_tenant=f"{eval_tenant}_s5",
        )
        all_results = [*r_route, *r_traj, *r_comp, *r_mem, *r_conf]
    finally:
        await _cleanup_eval_tenant(container.db, eval_tenant)
        await container.db.close()

    by_suite_summary: dict[str, dict[str, Any]] = {}
    for r in all_results:
        s = by_suite_summary.setdefault(r["suite"], {"total": 0, "passed": 0})
        s["total"] += 1
        if r["passed"]:
            s["passed"] += 1
    for s in by_suite_summary.values():
        s["pass_rate"] = round(s["passed"] / max(1, s["total"]), 4)

    total_n = len(all_results)
    passed_n = sum(1 for r in all_results if r["passed"])
    summary = {
        "dataset_version": dataset_doc["version"],
        "dataset_sha256": sha256,
        "total_cases": total_n,
        "passed_cases": passed_n,
        "overall_pass_rate": round(passed_n / max(1, total_n), 4),
        "by_suite": by_suite_summary,
    }

    results_by_id = {r["id"]: r for r in all_results}
    run_name = _upload_to_langfuse(
        dataset_doc=dataset_doc,
        sha256=sha256,
        results_by_id=results_by_id,
        summary=summary,
    )
    summary["langfuse_dataset"] = LANGFUSE_DATASET_NAME
    summary["langfuse_run_name"] = run_name

    report = {"summary": summary, "results": all_results}
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    failed = [r for r in all_results if not r["passed"]]
    if failed:
        print("FAILED CASES:", json.dumps(failed, ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
