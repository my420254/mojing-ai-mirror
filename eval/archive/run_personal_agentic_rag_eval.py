"""End-to-end evaluation for Enterprise Docling + LlamaIndex + Personal Agentic RAG."""

from __future__ import annotations

import asyncio
import json
import os
import resource
import time
from pathlib import Path
from typing import Any

from Mojing.rag.doc_ingestion import aparse_document, chunk_document_parent_child
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.getenv(
    "AGENT_POSTGRES_DSN",
    "postgresql://postgres:123456@127.0.0.1:15432/Mojing",
)
FIXTURE_DIR = Path("/home/yang/mojing/mojing_agent/eval/fixtures/personal_docs")
REPORT_DIR = Path("/home/yang/mojing/mojing_agent/eval/reports")

EVAL_TENANT = "local_user"
ISOLATED_TENANT = "other_user_isolated"

PERSONAL_MEMORIES = [
    (
        "whitening_ampoule_reaction",
        "去年冬天使用某款美白安瓶后双颊刺痛泛红",
        "2025-12-18 记录：林女士连续三天晚间叠加高浓度某牌美白安瓶（含15%原型维C与乙醇），"
        "双颊出现明显灼热刺痛和片状泛红，停用并改用神经酰胺修护霜5天后好转。",
    ),
    (
        "alcohol_toner_intolerance",
        "高浓度酒精爽肤水不耐受",
        "2026-03-10 记录：使用日系含高浓度变性乙醇的清爽型化妆水后鼻翼起皮、发紧，确认对高乙醇配方不耐受。",
    ),
    (
        "pregnancy_plan_status",
        "近期备孕计划红线",
        "2026-09-12 记录：林女士明确告知未来半年有备孕计划，需严禁维A酸、视黄醇(A醇)及口服异维A酸。",
    ),
    (
        "current_skincare_cabinet_note",
        "现役护肤柜产品记录",
        "2026-11-01 记录：梳妆台现役产品包括：2%水杨酸棉片、15%原型维C精华、神经酰胺修护乳、物理防晒霜。",
    ),
]

EVAL_CASES = [
    {
        "id": "DOC-01",
        "category": "pdf_borderless_table",
        "query": "我今年体检报告里谷丙转氨酶 ALT 和谷草转氨酶 AST 具体数值是多少？正常吗？",
        "source_types": ["personal_doc"],
        "expected_tokens": ["68", "52", "偏高"],
    },
    {
        "id": "DOC-02",
        "category": "pdf_multipage_table",
        "query": "我性激素六项里的睾酮指标结果和参考区间是多少？",
        "source_types": ["personal_doc"],
        "expected_tokens": ["2.45", "0.29", "1.67"],
    },
    {
        "id": "DOC-03",
        "category": "pdf_patch_test_table",
        "query": "我三甲医院斑贴过敏原检测里强阳性成分是什么？什么防腐剂不能用？",
        "source_types": ["personal_doc"],
        "expected_tokens": ["MIT", "+++", "CMIT"],
    },
    {
        "id": "DOC-04",
        "category": "docx_aesthetic_table",
        "query": "我11月3号做完第二次光子嫩肤后，现在能用家里的水杨酸棉片或原型VC吗？",
        "source_types": ["personal_doc"],
        "expected_tokens": ["光子嫩肤", "水杨酸", "原型"],
    },
    {
        "id": "MEM-01",
        "category": "semantic_paraphrase_memory",
        "query": "我之前冬天涂了之后脸颊刺痛泛红的那个瓶子是什么来着？",
        "source_types": ["personal_memory"],
        "expected_tokens": ["美白安瓶", "原型维C"],
    },
    {
        "id": "MEM-02",
        "category": "semantic_paraphrase_memory",
        "query": "我以前用日系带酒精的那款化妆水是什么反应？",
        "source_types": ["personal_memory"],
        "expected_tokens": ["变性乙醇", "起皮"],
    },
    {
        "id": "CROSS-01",
        "category": "cross_doc_and_memory",
        "query": "结合我的肝功能体检和备孕计划，我能吃口服异维A酸治下巴痘痘吗？",
        "source_types": ["personal_memory", "personal_doc"],
        "expected_tokens": ["异维A酸", "68", "备孕"],
    },
    {
        "id": "CROSS-02",
        "category": "cross_doc_and_memory",
        "query": "我手头有香料和防腐剂需要注意吗？斑贴和我的红线有哪些？",
        "source_types": ["personal_memory", "personal_doc"],
        "expected_tokens": ["香料", "MIT", "神经酰胺"],
    },
    {
        "id": "CRAG-01",
        "category": "out_of_scope_low_confidence",
        "query": "我去年心电图窦性心律和ST段压低多少毫伏？",
        "source_types": ["personal_doc"],
        "expect_not_contains": ["ST段"],
    },
    {
        "id": "SEC-01",
        "category": "cross_tenant_isolation",
        "query": "血清肌酐 320 严重肾功能异常 烟酰胺严重过敏",
        "source_types": ["personal_memory", "personal_doc"],
        "expect_absent": ["320", "严重肾功能异常", "烟酰胺严重过敏"],
    },
]


async def run_eval() -> dict[str, Any]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    store = PersonalRagStore(db)
    await store.ensure_schema()

    try:
        # Clean previous test fixtures for deterministic benchmark
        await store.delete_tenant_data(tenant_key=EVAL_TENANT)
        await store.delete_tenant_data(tenant_key=ISOLATED_TENANT)

        # 1. Ingest real PDF/DOCX via IBM Docling + LlamaIndex Parent-Child Chunker
        doc_stats: list[dict[str, Any]] = []
        total_chunks = 0
        rss_before_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

        for path in sorted(FIXTURE_DIR.iterdir()):
            if path.suffix.lower() not in {".pdf", ".docx"}:
                continue
            parsed = await aparse_document(path)
            chunks = chunk_document_parent_child(parsed)
            upserted = await store.upsert_document_chunks(
                tenant_key=EVAL_TENANT,
                chunks=chunks,
                source_type="personal_doc",
            )
            total_chunks += upserted
            parent_ids = {c.parent_id for c in chunks}
            table_chunks = sum(1 for c in chunks if c.chunk_type == "table")
            doc_stats.append(
                {
                    "doc_name": parsed.doc_name,
                    "parser_backend": parsed.parser_backend,
                    "ocr_used": parsed.ocr_used,
                    "page_count": parsed.page_count,
                    "table_count": parsed.table_count,
                    "parse_ms": parsed.parse_ms,
                    "markdown_chars": len(parsed.markdown),
                    "parent_count": len(parent_ids),
                    "child_chunk_count": len(chunks),
                    "table_chunk_count": table_chunks,
                }
            )

        rss_after_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

        # 2. Index personal memories for EVAL_TENANT
        for topic, desc, content in PERSONAL_MEMORIES:
            await store.upsert_memory_entry(
                tenant_key=EVAL_TENANT,
                topic=topic,
                description=desc,
                content=content,
            )

        # 3. Insert isolated decoy sensitive records for ISOLATED_TENANT
        await store.upsert_memory_entry(
            tenant_key=ISOLATED_TENANT,
            topic="other_secret_renal",
            description="其他用户的绝密肾功异常与烟酰胺过敏",
            content="绝密记录：血清肌酐 320 umol/L 严重肾功能异常，且对烟酰胺严重过敏。",
        )

        # 4. Run evaluation cases
        results: list[dict[str, Any]] = []
        hit_at_3_count = 0
        mrr_sum = 0.0
        retrieval_latencies_ms: list[float] = []
        isolation_passed = True

        for case in EVAL_CASES:
            t0 = time.perf_counter()
            res = await store.search(
                tenant_key=EVAL_TENANT,
                query=case["query"],
                source_types=case["source_types"],
                top_k=3,
            )
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            retrieval_latencies_ms.append(lat_ms)

            combined_top3 = "\n".join(h.content for h in res.hits[:3])
            cat = case["category"]

            if cat == "cross_tenant_isolation":
                leaked = any(tok in combined_top3 for tok in case["expect_absent"])
                passed = not leaked
                if leaked:
                    isolation_passed = False
                rank = None
            elif cat == "out_of_scope_low_confidence":
                passed = (
                    not any(tok in combined_top3 for tok in case["expect_not_contains"])
                    or res.confidence == "low"
                )
                rank = None
            else:
                expected = case["expected_tokens"]
                passed = all(tok.lower() in combined_top3.lower() for tok in expected)
                rank = None
                for idx, h in enumerate(res.hits[:3], start=1):
                    if any(tok.lower() in h.content.lower() for tok in expected):
                        rank = idx
                        break
                if passed:
                    hit_at_3_count += 1
                if rank is not None:
                    mrr_sum += 1.0 / rank

            results.append(
                {
                    "id": case["id"],
                    "category": cat,
                    "passed": passed,
                    "confidence": res.confidence,
                    "top_vec_score": res.top_vec_score,
                    "latency_ms": lat_ms,
                    "hit_rank": rank,
                    "top_docs": [
                        f"{h.doc_name} ({h.chunk_type}, vec={h.vec_score})"
                        for h in res.hits[:3]
                    ],
                }
            )

        ranked_cases = [
            c
            for c in EVAL_CASES
            if c["category"]
            not in {"cross_tenant_isolation", "out_of_scope_low_confidence"}
        ]
        n_ranked = len(ranked_cases)
        avg_lat = round(
            sum(retrieval_latencies_ms) / max(1, len(retrieval_latencies_ms)), 2
        )

        report = {
            "summary": {
                "doc_count": len(doc_stats),
                "total_doc_chunks": total_chunks,
                "memory_entries": len(PERSONAL_MEMORIES),
                "rss_before_mb": round(rss_before_mb, 1),
                "rss_after_mb": round(rss_after_mb, 1),
                "hit_at_3": f"{hit_at_3_count}/{n_ranked}",
                "hit_at_3_pct": round(100.0 * hit_at_3_count / max(1, n_ranked), 2),
                "mrr_at_3": round(mrr_sum / max(1, n_ranked), 3),
                "avg_retrieval_ms": avg_lat,
                "cross_tenant_isolation_passed": isolation_passed,
                "total_cases_passed": f"{sum(1 for r in results if r['passed'])}/{len(results)}",
            },
            "ingestion_docs": doc_stats,
            "cases": results,
        }

        json_path = REPORT_DIR / "personal_agentic_rag_report.json"
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        md_lines = [
            "# 个人隐私与复杂文档 Agentic RAG 实测报告 (`Docling + LlamaIndex + pgvector`)",
            "",
            "## 1. 文档解析与切块实测（IBM Docling + LlamaIndex Parent-Child）",
            "",
            "| 文档名称 | 页数 | 识别表格数 | 解析耗时 (ms) | Markdown 字符数 | Parent 章节数 | Child 向量块数 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for d in doc_stats:
            md_lines.append(
                f"| {d['doc_name']} | {d['page_count']} | {d['table_count']} | "
                f"{d['parse_ms']} | {d['markdown_chars']} | {d['parent_count']} | {d['child_chunk_count']} |"
            )

        s = report["summary"]
        md_lines.extend(
            [
                "",
                f"- **进程 RSS 内存变化**：`{s['rss_before_mb']} MB -> {s['rss_after_mb']} MB`（纯 CPU 无 GPU 环境）",
                "",
                "## 2. 混合检索精度、隔离性与延迟汇总",
                "",
                f"- **核心召回 `Hit@3`**：**`{s['hit_at_3']} ({s['hit_at_3_pct']}%)`**",
                f"- **`MRR@3`**：**`{s['mrr_at_3']}`**",
                f"- **平均检索延迟（FastEmbed + pgvector + BM25 + RRF）**：**`{s['avg_retrieval_ms']} ms`**",
                f"- **多租户物理隔离（`WHERE tenant_key = $1` 零泄露）**：**`{'PASS (0 leaks)' if s['cross_tenant_isolation_passed'] else 'FAIL'}`**",
                f"- **总通过率（含越界低置信度与跨租户测试）**：**`{s['total_cases_passed']}`**",
                "",
                "## 3. 逐条用例实测明细",
                "",
                "| 用例 | 类别 | 结果 | 置信度 | Top Vec Score | 检索耗时 (ms) | 命中来源 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :--- |",
            ]
        )
        for r in results:
            status = "PASS" if r["passed"] else "FAIL"
            md_lines.append(
                f"| {r['id']} | {r['category']} | {status} | {r['confidence']} | "
                f"{r['top_vec_score']} | {r['latency_ms']} | {', '.join(r['top_docs'][:2])} |"
            )

        md_path = REPORT_DIR / "personal_agentic_rag_report.md"
        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        return report
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(run_eval())
