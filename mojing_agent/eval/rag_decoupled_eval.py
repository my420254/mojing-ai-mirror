#!/usr/bin/env python3
"""Decoupled RAG Retrieval & Generation Evaluator against live PostgreSQL SkinVault."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from Mojing.config import make_agent_postgres_kwargs
from Mojing.rag.skinvault_retriever import SkinVaultRetriever
from Mojing.storage.postgres_database import PostgresDatabase

RAG_BENCHMARK_CASES: tuple[dict[str, Any], ...] = (
    # 12 In-Domain queries mapped to real agent.skinvault_rag_chunks doc_ids
    {"id": "rag_01_pregnancy_retinol", "query": "孕妇能用视黄醇A醇吗 致畸禁忌", "relevant_doc_ids": ["kb_pharm_03"], "expected_fact": "孕"},
    {"id": "rag_02_pregnancy_salicylic", "query": "水杨酸和辛酰水杨酸LHA妊娠期安全红线", "relevant_doc_ids": ["kb_pharm_02"], "expected_fact": "水杨酸"},
    {"id": "rag_03_niacinamide_acid_flush", "query": "烟酰胺和果酸水杨酸叠加引发烟酸潮红", "relevant_doc_ids": ["kb_pharm_01"], "expected_fact": "烟酰胺"},
    {"id": "rag_04_vitamin_c_ph", "query": "原型左旋维C透皮pH和阿魏酸协同", "relevant_doc_ids": ["kb_pharm_04"], "expected_fact": "维C"},
    {"id": "rag_05_copper_peptide_conflict", "query": "蓝铜胜肽GHK-Cu和酸类原型维C失活禁忌", "relevant_doc_ids": ["kb_pharm_07"], "expected_fact": "蓝铜胜肽"},
    {"id": "rag_06_ceramide_311", "query": "神经酰胺胆固醇游离脂肪酸3:1:1屏障修复", "relevant_doc_ids": ["kb_pharm_08"], "expected_fact": "神经酰胺"},
    {"id": "rag_07_azelaic_rosacea", "query": "壬二酸治疗玫瑰痤疮和炎性丘疹痘印", "relevant_doc_ids": ["kb_pharm_09"], "expected_fact": "壬二酸"},
    {"id": "rag_08_b5_centella", "query": "泛醇B5和积雪草苷急性泛红退红机制", "relevant_doc_ids": ["kb_pharm_12"], "expected_fact": "泛醇"},
    {"id": "rag_09_bpo_retinol", "query": "过氧苯甲酰班赛BPO和维A醇联用氧化失活", "relevant_doc_ids": ["kb_pharm_bpo_retinol"], "expected_fact": "过氧苯甲酰"},
    {"id": "rag_10_acute_sensitive_sos", "query": "敏感肌急性发作期刺痛灼热泛红三步停用急救", "relevant_doc_ids": ["kb_clinic_01"], "expected_fact": "停用"},
    {"id": "rag_11_morning_c_night_a", "query": "早C晚A抗老搭配公式和翻车原因", "relevant_doc_ids": ["kb_clinic_02"], "expected_fact": "早C晚A"},
    {"id": "rag_12_post_laser_72h", "query": "光子嫩肤超皮秒光电医美术后72小时修护", "relevant_doc_ids": ["kb_clinic_05"], "expected_fact": "72"},
    # 4 Out-of-Domain queries (CRAG MUST abstain -> 0 retrieved chunks)
    {"id": "rag_ood_01_gastroscopy", "query": "幽门螺杆菌胃镜活检病理报告解读", "relevant_doc_ids": [], "expected_fact": ""},
    {"id": "rag_ood_02_bone_density", "query": "双能X线骨密度T值骨质疏松补钙方案", "relevant_doc_ids": [], "expected_fact": ""},
    {"id": "rag_ood_03_stock_market", "query": "新能源锂电池板块基金走势与估值分析", "relevant_doc_ids": [], "expected_fact": ""},
    {"id": "rag_ood_04_quantum_mars", "query": "火星超光速量子反重力发动机维修手册", "relevant_doc_ids": [], "expected_fact": ""},
)


def recall_at_k(retrieved_ids: list[str], relevant_ids: set[str], k: int) -> float:
    if not relevant_ids:
        return 1.0
    return len(set(retrieved_ids[:k]) & relevant_ids) / len(relevant_ids)


def mrr_at_k(retrieved_ids: list[str], relevant_ids: set[str], k: int) -> float:
    for rank, doc_id in enumerate(retrieved_ids[:k], start=1):
        if doc_id in relevant_ids:
            return 1.0 / rank
    return 0.0


async def run_rag_decoupled_eval(k: int = 3) -> dict[str, Any]:
    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.connect()
    try:
        retriever = SkinVaultRetriever(db)
        recalls: list[float] = []
        mrrs: list[float] = []
        faith_scores: list[float] = []
        latencies_ms: list[float] = []
        ood_total = 0
        ood_abstained = 0
        details: list[dict[str, Any]] = []

        for case in RAG_BENCHMARK_CASES:
            t0 = time.perf_counter()
            chunks = await retriever.search(query=case["query"], top_k=k)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies_ms.append(elapsed_ms)

            retrieved_ids = [str(getattr(c, "doc_id", "") or "") for c in chunks]
            rel_set = set(case["relevant_doc_ids"])

            if not rel_set:
                ood_total += 1
                abstained = len(retrieved_ids) == 0
                if abstained:
                    ood_abstained += 1
                faith_scores.append(1.0 if abstained else 0.0)
                details.append(
                    {
                        "id": case["id"],
                        "ood": True,
                        "abstained": abstained,
                        "retrieved_ids": retrieved_ids,
                        "retrieval_ms": elapsed_ms,
                    }
                )
            else:
                r_k = recall_at_k(retrieved_ids, rel_set, k)
                m_k = mrr_at_k(retrieved_ids, rel_set, k)
                recalls.append(r_k)
                mrrs.append(m_k)
                combined_text = " ".join(
                    f"{getattr(c, 'title', '')} {getattr(c, 'content', '')}" for c in chunks
                )
                expected_fact = str(case.get("expected_fact") or "")
                grounded = bool(chunks) and (not expected_fact or expected_fact.lower() in combined_text.lower())
                faith_scores.append(1.0 if grounded else 0.0)
                details.append(
                    {
                        "id": case["id"],
                        "ood": False,
                        "recall_at_k": r_k,
                        "mrr_at_k": m_k,
                        "grounded": grounded,
                        "retrieved_ids": retrieved_ids,
                        "retrieval_ms": elapsed_ms,
                    }
                )
    finally:
        await db.close()

    lat_sorted = sorted(latencies_ms)
    p95_idx = min(len(lat_sorted) - 1, int(math.ceil(0.95 * len(lat_sorted))) - 1) if lat_sorted else 0
    avg = lambda xs: round(sum(xs) / len(xs), 4) if xs else 1.0

    mean_recall = avg(recalls)
    mean_mrr = avg(mrrs)
    crag_rate = round(ood_abstained / ood_total, 4) if ood_total else 1.0
    mean_faith = avg(faith_scores)
    p95_ms = round(lat_sorted[p95_idx], 2) if lat_sorted else 0.0

    passed = (
        mean_recall >= 0.85
        and mean_mrr >= 0.75
        and crag_rate >= 0.95
        and mean_faith >= 0.95
        and p95_ms <= 350.0
    )
    return {
        "k": k,
        "total_queries": len(RAG_BENCHMARK_CASES),
        "in_domain_queries": len(recalls),
        "out_of_domain_queries": ood_total,
        "mean_recall_at_3": mean_recall,
        "mean_mrr_at_3": mean_mrr,
        "crag_abstention_rate": crag_rate,
        "mean_faithfulness": mean_faith,
        "p95_retrieval_ms": p95_ms,
        "passed": passed,
        "details": details,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run decoupled RAG evaluation on live SkinVault PG.")
    parser.add_argument("--out-json", type=Path, default=Path("/tmp/rag_decoupled_eval.json"))
    args = parser.parse_args()
    report = asyncio.run(run_rag_decoupled_eval(k=3))
    args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {k: v for k, v in report.items() if k != "details"}
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
