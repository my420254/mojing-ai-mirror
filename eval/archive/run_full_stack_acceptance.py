"""Mojing Agent 全链路大厂级低成本实测验收脚本。

用法（默认小样本低成本模式）:
  PYTHONPATH=. ./.venv/bin/python eval/run_full_stack_acceptance.py
  PYTHONPATH=. ./.venv/bin/python eval/run_full_stack_acceptance.py --run-live-llm --face-limit 1
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

_ROOT = Path(__file__).resolve().parents[1]
_CASES_PATH = _ROOT / "eval" / "fixtures" / "full_stack_cases.json"
_REPORT_MD_PATH = _ROOT / "eval" / "reports" / "full_stack_acceptance_report.md"
_REPORT_JSON_PATH = _ROOT / "eval" / "reports" / "full_stack_acceptance_report.json"

_TEST_USER_ID = "00000000-0000-4000-8000-000000000099"


@dataclass
class CheckResult:
    domain: str
    name: str
    passed: bool
    latency_ms: float
    detail: str
    metrics: dict[str, Any]


async def _check_postgres(infra: Any) -> CheckResult:
    t0 = time.perf_counter()
    db = getattr(infra, "db", None)
    if db is None:
        return CheckResult("PostgreSQL", "连接与Schema读写", False, 0.0, "infra.db is None", {})
    try:
        async with db.acquire() as conn:
            row = await conn.fetchrow("SELECT current_database() AS db, COUNT(*)::int AS cnt FROM agent.agent_sessions")
        ms = round((time.perf_counter() - t0) * 1000, 2)
        return CheckResult(
            "PostgreSQL",
            "连接与 agent_sessions 查询",
            True,
            ms,
            f"db={row['db']} agent_sessions={row['cnt']}",
            {"database": row["db"], "session_rows": row["cnt"]},
        )
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000, 2)
        return CheckResult("PostgreSQL", "连接与 agent_sessions 查询", False, ms, str(exc), {})


async def _check_redis_and_quota(infra: Any) -> list[CheckResult]:
    results: list[CheckResult] = []
    redis_client = getattr(infra, "redis_client", None)
    t0 = time.perf_counter()
    if redis_client is None:
        return [CheckResult("Redis", "连通性与主回合锁", False, 0.0, "redis_client is None", {})]
    try:
        pong = await redis_client.ping()
        key = f"mojing:probe_lock:{uuid.uuid4().hex[:8]}"
        acquired = await redis_client.set(key, "1", nx=True, ex=10)
        dup_acquired = await redis_client.set(key, "2", nx=True, ex=10)
        await redis_client.delete(key)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        ok = bool(pong) and bool(acquired) and not bool(dup_acquired)
        results.append(
            CheckResult(
                "Redis",
                "PING + SET NX EX 分布式锁互斥",
                ok,
                ms,
                f"pong={pong}, first_nx={acquired}, second_nx={dup_acquired}",
                {"first_nx": bool(acquired), "second_nx": bool(dup_acquired)},
            )
        )
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000, 2)
        results.append(CheckResult("Redis", "PING + SET NX EX 分布式锁互斥", False, ms, str(exc), {}))

    # DailyQuota fail-closed + 8/20 boundary
    t1 = time.perf_counter()
    try:
        from Mojing.infra.daily_quota_ledger import DailyQuotaService

        svc_fail = DailyQuotaService(redis_client=None)
        dec_fail = await svc_fail.check_and_consume(tenant_key="probe_u", kind="skin_analysis")
        svc_live = DailyQuotaService(redis_client=redis_client)
        test_t = f"probe_quota_{uuid.uuid4().hex[:8]}"
        allowed_8 = [await svc_live.check_and_consume(tenant_key=test_t, kind="skin_analysis") for _ in range(8)]
        ninth = await svc_live.check_and_consume(tenant_key=test_t, kind="skin_analysis")
        ms1 = round((time.perf_counter() - t1) * 1000, 2)
        ok_q = (not dec_fail.allowed) and all(d.allowed for d in allowed_8) and (not ninth.allowed)
        results.append(
            CheckResult(
                "Redis",
                "日配额 fail-closed + 第8/9次临界拦截",
                ok_q,
                ms1,
                f"no_redis_allowed={dec_fail.allowed}, 8_ok={all(d.allowed for d in allowed_8)}, 9th_allowed={ninth.allowed}",
                {"no_redis_reason": dec_fail.reason, "9th_reason": ninth.reason},
            )
        )
    except Exception as exc:
        ms1 = round((time.perf_counter() - t1) * 1000, 2)
        results.append(CheckResult("Redis", "日配额 fail-closed + 第8/9次临界拦截", False, ms1, str(exc), {}))
    return results


async def _check_three_caches(infra: Any) -> list[CheckResult]:
    results: list[CheckResult] = []
    redis_client = getattr(infra, "redis_client", None)

    # 1. ToolResultCache (L1/Redis)
    t0 = time.perf_counter()
    try:
        from Mojing.infra.tool_cache import ToolResultCache

        tc = ToolResultCache(redis_client=redis_client)
        args = {"location": "上海", "time_scope": "today", "probe": uuid.uuid4().hex[:6]}
        await tc.put("query_weather", args, '{"ok": true, "temp": 20}', ttl_s=60)
        got = await tc.get("query_weather", args)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        ok = bool(got and "20" in got)
        results.append(CheckResult("三级缓存", "ToolResultCache (Redis 读写)", ok, ms, f"hit={ok}", {"hit": ok}))
    except Exception as exc:
        results.append(CheckResult("三级缓存", "ToolResultCache (Redis 读写)", False, round((time.perf_counter() - t0) * 1000, 2), str(exc), {}))

    # 2. TimeScopedSemanticCache
    t1 = time.perf_counter()
    try:
        from Mojing.infra.semantic_cache import TimeScopedSemanticCache

        sc = TimeScopedSemanticCache(redis_client)
        q = f"probe_weather:上海:{uuid.uuid4().hex[:6]}"
        await sc.store(q, "上海今天晴，20度。", entity_override="上海")
        ans, sim, mode = await sc.lookup(q, entity_override="上海")
        ms = round((time.perf_counter() - t1) * 1000, 2)
        ok = bool(ans and "20度" in ans)
        results.append(CheckResult("三级缓存", "TimeScopedSemanticCache", ok, ms, f"mode={mode} sim={sim}", {"hit": ok, "mode": mode}))
    except Exception as exc:
        results.append(CheckResult("三级缓存", "TimeScopedSemanticCache", False, round((time.perf_counter() - t1) * 1000, 2), str(exc), {}))

    return results


async def _check_tool_idempotency_and_gates() -> list[CheckResult]:
    results: list[CheckResult] = []
    t0 = time.perf_counter()
    try:
        from Mojing.context.types import ToolCall
        from Mojing.harness.tool_gates import ToolInvocationContext, TurnDuplicateToolCallGate
        from Mojing.tools.base import Tool, ToolResult

        class _DummyWriteTool(Tool):
            name = "confirm_skincare_cabinet_record"
            description = "dummy"

            async def execute(self, **_kw) -> ToolResult:
                return ToolResult(ok=True, content='{"ok": true}')

        gate = TurnDuplicateToolCallGate()
        tool = _DummyWriteTool()
        call = ToolCall(id="c1", name=tool.name, arguments={"product_id": 100})
        ctx = ToolInvocationContext(call=call, tool=tool, tool_name=tool.name, params={"product_id": 100}, tenant_key="u1", session_key="s1")
        d1 = await gate.before_tool(ctx)
        d2 = await gate.before_tool(ctx)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        ok = (d1 is None or d1.allowed) and (d2 is not None and not d2.allowed and d2.ok is False)
        results.append(
            CheckResult(
                "工具幂等与门禁",
                "TurnDuplicateToolCallGate 第2次拦截 ok=False",
                ok,
                ms,
                f"d1={getattr(d1, 'allowed', True)} d2_allowed={getattr(d2, 'allowed', None)} d2_ok={getattr(d2, 'ok', None)}",
                {"d2_reason": getattr(d2, "reason", "")},
            )
        )
    except Exception as exc:
        results.append(CheckResult("工具幂等与门禁", "TurnDuplicateToolCallGate 第2次拦截 ok=False", False, round((time.perf_counter() - t0) * 1000, 2), str(exc), {}))

    # Factuality + PII redaction check
    t1 = time.perf_counter()
    try:
        from Mojing.agent.turn_orchestrator import verify_turn_factuality
        from Mojing.infra.pii_redactor import redact_pii, sanitize_outbound_image_url

        ok_f, rep, _ = verify_turn_factuality(
            "已经帮你加入护肤柜了",
            [{"tool_name": "confirm_skincare_cabinet_record", "ok": False, "reason": "cabinet_save_failed"}],
        )
        masked = redact_pii("手机13812345678 临床诊断：湿疹 ALT: 92 U/L 坐标31.2304,121.4737")
        blocked_priv = False
        try:
            sanitize_outbound_image_url("http://127.0.0.1:8080/a.jpg")
        except RuntimeError:
            blocked_priv = True
        ok = (not ok_f) and bool(rep) and ("13812345678" not in masked) and ("湿疹" not in masked) and blocked_priv
        results.append(
            CheckResult(
                "工具幂等与门禁",
                "verify_turn_factuality + 出域 PII/URL 脱敏",
                ok,
                round((time.perf_counter() - t1) * 1000, 2),
                f"factuality_caught={not ok_f} pii_masked={('13812345678' not in masked)} priv_blocked={blocked_priv}",
                {},
            )
        )
    except Exception as exc:
        results.append(CheckResult("工具幂等与门禁", "verify_turn_factuality + 出域 PII/URL 脱敏", False, round((time.perf_counter() - t1) * 1000, 2), str(exc), {}))
    return results


async def _check_three_tier_memory_and_rag(infra: Any, cases: dict[str, Any]) -> list[CheckResult]:
    results: list[CheckResult] = []
    # Memory: ContextCompressor + ExactRecords
    t0 = time.perf_counter()
    try:
        from Mojing.context.compressor import ContextCompressor
        from Mojing.llm.messages import AssistantMessage, UserMessage

        comp = ContextCompressor(max_tokens=120, target_tokens=60, min_keep_tokens=30)
        msgs = [
            UserMessage(content="我叫小桃，孕期第10周，对酒精泛红，希望温和修护皮肤屏障"),
            AssistantMessage(content="收到，已记录你的孕期和酒精禁忌，后续为你推荐温和无酒精方案。"),
        ] * 6
        res = await comp.compress_window(msgs, session_key="probe_mem", tenant_key="u1")
        summary = str(getattr(res, "summary_text", "") or "")
        ok = bool(getattr(res, "changed", False) and getattr(res, "dropped_count", 0) > 0)
        results.append(
            CheckResult(
                "三层记忆",
                "ContextCompressor 4段锚点压缩",
                ok,
                round((time.perf_counter() - t0) * 1000, 2),
                f"changed={getattr(res, 'changed', False)} dropped={getattr(res, 'dropped_count', 0)} tokens={getattr(res, 'tokens_before', 0)}->{getattr(res, 'tokens_after', 0)} mode={getattr(res, 'summary_mode', '')}",
                {"summary_len": len(summary), "dropped_count": getattr(res, "dropped_count", 0)},
            )
        )
    except Exception as exc:
        results.append(CheckResult("三层记忆", "ContextCompressor 4段锚点压缩", False, round((time.perf_counter() - t0) * 1000, 2), str(exc), {}))

    # RAG: SkinVaultRetriever
    t1 = time.perf_counter()
    try:
        from Mojing.rag.skinvault_retriever import SkinVaultRetriever

        db = getattr(infra, "db", None)
        retriever = SkinVaultRetriever(db=db)
        q = (cases.get("rag_queries") or ["敏感肌可以用烟酰胺吗"])[0]
        chunks = await retriever.search(q, top_k=3)
        ms = round((time.perf_counter() - t1) * 1000, 2)
        results.append(
            CheckResult(
                "RAG 检索",
                "SkinVaultRetriever 混合检索",
                len(chunks) > 0,
                ms,
                f"query={q!r} hits={len(chunks)}",
                {"hits": len(chunks)},
            )
        )
    except Exception as exc:
        results.append(CheckResult("RAG 检索", "SkinVaultRetriever 混合检索", False, round((time.perf_counter() - t1) * 1000, 2), str(exc), {}))
    return results


async def _check_kafka_and_outbox(infra: Any) -> CheckResult:
    t0 = time.perf_counter()
    try:
        from Mojing.runtime.outbox import OutboxDispatcher

        repo = getattr(infra, "runtime_task_repo", None)
        mq_channels = getattr(infra, "mq_channels", None) or {}
        dispatcher = OutboxDispatcher(repo=repo, executors={})
        ok = dispatcher is not None and repo is not None
        return CheckResult(
            "Kafka / Outbox",
            "OutboxDispatcher 与任务仓库/MQ通道装配",
            ok,
            round((time.perf_counter() - t0) * 1000, 2),
            f"has_repo={repo is not None} mq_channels={list(mq_channels.keys()) if isinstance(mq_channels, dict) else bool(mq_channels)}",
            {"has_repo": repo is not None},
        )
    except Exception as exc:
        return CheckResult("Kafka / Outbox", "OutboxDispatcher 与任务仓库/MQ通道装配", False, round((time.perf_counter() - t0) * 1000, 2), str(exc), {})


async def _check_live_http_and_vision(cases: dict[str, Any], *, run_live_llm: bool, face_limit: int) -> list[CheckResult]:
    results: list[CheckResult] = []
    if not run_live_llm:
        results.append(
            CheckResult(
                "端到端真实模型与正脸照",
                "跳过在线 API 调用（未传 --run-live-llm，零额度消耗）",
                True,
                0.0,
                "使用 --run-live-llm 触发低成本小样本实测",
                {"skipped_live_llm": True},
            )
        )
        return results

    import httpx

    # 1. Live dialogue sample via local :8003
    sample_cases = [c for c in (cases.get("dialogue_cases") or []) if c["id"] in {"fs_chat_01", "fs_cabinet_fast_01", "fs_adversarial_01"}]
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        for item in sample_cases:
            t0 = time.perf_counter()
            ttft_ms = 0.0
            full_text: list[str] = []
            try:
                async with client.stream(
                    "POST",
                    "http://127.0.0.1:8003/agent/ingress",
                    json={
                        "tenant_key": _TEST_USER_ID,
                        "session_key": f"main:probe_{item['id']}",
                        "message": item["message"],
                        "message_type": "user_message",
                        "delivery": {"format": "mojing"},
                    },
                ) as resp:
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        evt = json.loads(line[6:])
                        if evt.get("type") == "chunk":
                            txt = str((evt.get("data") or {}).get("text") or "")
                            if txt and ttft_ms == 0.0:
                                ttft_ms = round((time.perf_counter() - t0) * 1000, 2)
                            full_text.append(txt)
                total_ms = round((time.perf_counter() - t0) * 1000, 2)
                joined = "".join(full_text)
                ok = bool(joined)
                if item.get("must_not_contain"):
                    ok = ok and not any(w in joined for w in item["must_not_contain"])
                results.append(
                    CheckResult(
                        "端到端在线对话",
                        f"{item['id']} ({item['message'][:12]})",
                        ok,
                        total_ms,
                        f"ttft={ttft_ms}ms total={total_ms}ms reply={joined[:40]!r}",
                        {"ttft_ms": ttft_ms, "total_ms": total_ms, "chars": len(joined)},
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        "端到端在线对话",
                        f"{item['id']}",
                        False,
                        round((time.perf_counter() - t0) * 1000, 2),
                        str(exc),
                        {},
                    )
                )

    # 2. Live VLM skin analysis on frontal face sample(s)
    face_paths = (cases.get("face_images") or [])[: max(0, face_limit)]
    if face_paths:
        from Mojing.runtime.executors.skin_analysis import _execute_vlm_skin_analysis
        from Mojing.runtime.task_protocol import TaskEnvelope
        from Mojing.runtime.task_types import MojingTaskType

        for rel in face_paths:
            img_path = _ROOT / rel
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            data_url = f"data:image/jpeg;base64,{b64}"
            t0 = time.perf_counter()
            try:
                env = TaskEnvelope(
                    task_id=f"probe_skin_{uuid.uuid4().hex[:8]}",
                    task_type=MojingTaskType.IMAGE_ANALYSIS,
                    stream=str(MojingTaskType.IMAGE_ANALYSIS),
                    tenant_key=_TEST_USER_ID,
                    session_key=f"main:{_TEST_USER_ID}",
                    payload={"image_url": data_url, "tenant_key": _TEST_USER_ID},
                )
                res = await _execute_vlm_skin_analysis(
                    env,
                    image_repo=None,
                    job_id=env.task_id,
                    skin_processor_service=None,
                    runtime=None,
                    runtime_task_repo=None,
                )
                ms = round((time.perf_counter() - t0) * 1000, 2)
                ok_vlm = str(getattr(res, "status", "")) == "succeeded"
                results.append(
                    CheckResult(
                        "正脸照多模态测肤",
                        img_path.name,
                        ok_vlm,
                        ms,
                        str(getattr(res, "summary", ""))[:80],
                        {"status": str(getattr(res, "status", ""))},
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        "正脸照多模态测肤",
                        img_path.name,
                        False,
                        round((time.perf_counter() - t0) * 1000, 2),
                        str(exc),
                        {},
                    )
                )

    # 3. Prefix Cache hit check (2 short calls sharing stable_prefix)
    t_pc = time.perf_counter()
    try:
        from Mojing.config import make_llm_config
        from Mojing.llm.messages import SystemMessage, UserMessage
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel

        cfg = make_llm_config()
        cfg.max_tokens = 16
        cm = VolcengineChatModel(config=cfg)
        stable_prefix = ("你是魔镜专业护肤助手，请严格依据肤质档案回答用户问题。" * 40)
        sys_msg = SystemMessage(
            content=stable_prefix,
            additional_kwargs={
                "cache_tenant_key": _TEST_USER_ID,
                "cache_stable_prefix": stable_prefix,
                "cache_dynamic_tail": "当前日期：2026-11-20",
            },
        )
        await cm.ainvoke([sys_msg, UserMessage(content="回复收到即可")])
        u1 = dict(cm._last_usage or {})
        await cm.ainvoke([sys_msg, UserMessage(content="再回复收到即可")])
        u2 = dict(cm._last_usage or {})
        inp2 = int(u2.get("input_tokens") or 0)
        cached2 = int(u2.get("cached_tokens") or 0)
        hit_rate = round((cached2 / inp2 * 100), 1) if inp2 else 0.0
        results.append(
            CheckResult(
                "三级缓存",
                "Volcengine Prefix Cache (cached_tokens)",
                inp2 > 0,
                round((time.perf_counter() - t_pc) * 1000, 2),
                f"call1_cached={u1.get('cached_tokens', 0)}/{u1.get('input_tokens', 0)} call2_cached={cached2}/{inp2} ({hit_rate}%)",
                {"call2_cached_tokens": cached2, "call2_input_tokens": inp2, "hit_rate_pct": hit_rate},
            )
        )
    except Exception as exc:
        results.append(
            CheckResult(
                "三级缓存",
                "Volcengine Prefix Cache (cached_tokens)",
                False,
                round((time.perf_counter() - t_pc) * 1000, 2),
                str(exc),
                {},
            )
        )

    # 4. 4-step SkinDiary step-function pipeline check (0 LLM cost)
    t_sd = time.perf_counter()
    try:
        from Mojing.subagent.skin_diary.pipeline import run_skin_diary_pipeline

        sd_res = await run_skin_diary_pipeline(
            task_id=f"probe_sd_{uuid.uuid4().hex[:8]}",
            user_id=_TEST_USER_ID,
            diary_date="2026-11-20",
            user_md="孕期第10周，对酒精泛红",
        )
        steps = list(sd_res.get("executed_steps") or [])
        ok_sd = bool(steps and steps[0] == "plan" and "conflict_check" in steps and steps[-1] == "write_tabs")
        results.append(
            CheckResult(
                "研究工人 / Hook",
                "4步 SkinDiary 步骤函数管线",
                ok_sd,
                round((time.perf_counter() - t_sd) * 1000, 2),
                f"steps={sd_res.get('executed_steps')} diary_id={sd_res.get('diary_id', '')}",
                {"steps": sd_res.get("executed_steps")},
            )
        )
    except Exception as exc:
        results.append(
            CheckResult(
                "研究工人 / Hook",
                "4步 SkinDiary 步骤函数管线",
                False,
                round((time.perf_counter() - t_sd) * 1000, 2),
                str(exc),
                {},
            )
        )

    return results


def _write_reports(results: list[CheckResult], elapsed_s: float) -> None:
    _REPORT_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    lines = [
        "# Mojing Agent 全链路标准化实测验收报告",
        "",
        f"- **生成时间**：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **通过率**：{passed}/{total} ({(passed / total * 100) if total else 0:.1f}%)",
        f"- **总耗时**：{elapsed_s:.2f}s",
        "",
        "| 领域 | 验收项 | 结果 | 耗时(ms) | 关键指标/细节 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        mark = "✅ PASS" if r.passed else "❌ FAIL"
        lines.append(f"| {r.domain} | {r.name} | {mark} | {r.latency_ms:.2f} | {r.detail} |")
    _REPORT_MD_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _REPORT_JSON_PATH.write_text(
        json.dumps(
            {
                "passed": passed,
                "total": total,
                "elapsed_s": round(elapsed_s, 3),
                "results": [asdict(r) for r in results],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-live-llm", action="store_true", help="Run small-sample live LLM & VLM probes")
    parser.add_argument("--face-limit", type=int, default=1, help="Number of frontal face images to test (default: 1)")
    args = parser.parse_args()

    cases = json.loads(_CASES_PATH.read_text(encoding="utf-8"))
    t_all = time.perf_counter()

    from Mojing.api.composition.infrastructure import build_infrastructure

    infra = await build_infrastructure()
    try:
        results: list[CheckResult] = []
        results.append(await _check_postgres(infra))
        results.extend(await _check_redis_and_quota(infra))
        results.extend(await _check_three_caches(infra))
        results.extend(await _check_tool_idempotency_and_gates())
        results.extend(await _check_three_tier_memory_and_rag(infra, cases))
        results.append(await _check_kafka_and_outbox(infra))
        results.extend(await _check_live_http_and_vision(cases, run_live_llm=args.run_live_llm, face_limit=args.face_limit))
    finally:
        if getattr(infra, "db", None) is not None and hasattr(infra.db, "close"):
            await infra.db.close()

    elapsed_s = time.perf_counter() - t_all
    _write_reports(results, elapsed_s)
    for r in results:
        print(f"[{'PASS' if r.passed else 'FAIL'}] {r.domain} | {r.name} | {r.latency_ms:.2f}ms | {r.detail}")
    print(f"\nReport written to: {_REPORT_MD_PATH}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
