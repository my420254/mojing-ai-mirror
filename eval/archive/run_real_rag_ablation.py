"""Tiered (Easy / Medium / Hard) real-document RAG ingestion & retrieval ablation.

Evaluates 30 authentic public documents across 3 difficulty tiers:
- easy/   (10 docs): clean Markdown, plain PDF, simple DOCX
- medium/ (10 docs): rich/wrapped DOCX tables, East Asian numbering, form & multipage PDFs
- hard/   (10 docs): scanned medical OCR PDF, borderless table PDF, 90-deg rotated PDF,
                     invisible text layer, 1977 Backus paper, embedded images, picture DOCX

Runs 30 tiered queries (10 Easy + 10 Medium + 10 Hard) across 4 strategies:
1. BM25_Only
2. Vector_Only (SiliconFlow BAAI/bge-m3)
3. Hybrid_RRF (BM25 + Vector via RRF)
4. Hybrid_RRF_Rerank (Hybrid_RRF + SiliconFlow BAAI/bge-reranker-v2-m3)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import sys
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from Mojing.product_resolver.bm25 import BM25  # noqa: E402
from Mojing.rag.doc_ingestion import aparse_document, chunk_document_parent_child  # noqa: E402
from Mojing.rag.embedder import aembed_texts, arerank_texts  # noqa: E402

DOCS_DIR = ROOT / "eval" / "datasets" / "real_rag_docs"
CACHE_PATH = DOCS_DIR / "_parsed_cache.json"
LONG_CACHE_PATH = DOCS_DIR / "_long_docs_cache.json"
REPORT_PATH = ROOT / "eval" / "reports" / "real_rag_ablation_report.md"


@dataclass(frozen=True)
class TieredQuery:
    qid: str
    tier: str  # easy | medium | hard
    category: str
    query: str
    expected_chunk_ids: tuple[str, ...]


EVAL_QUERIES: tuple[TieredQuery, ...] = (
    # ==================== EASY (10 queries) ====================
    TieredQuery("E01", "easy", "跨语种护肤", "皮肤表面的酸性保护膜正常 pH 范围是多少，有什么防御作用？", ("f637d066a35309d066930c1b",)),
    TieredQuery("E02", "easy", "跨语种护肤", "哪一种依赖酸性环境的酶负责把鞘磷脂水解成神经酰胺以维持脂质屏障？", ("a73337dd5c62e95c1bad68bc",)),
    TieredQuery("E03", "easy", "跨语种护肤", "绿茶多酚 EGCG 如何减少紫外线照射后皮肤细胞的 DNA 光损伤？", ("62fb1e1d7c9a1414f5590605",)),
    TieredQuery("E04", "easy", "跨语种护肤", "绿茶提取物在配方中适宜的酸碱度 pH 范围以及为什么需要冷配工艺？", ("0d42fb2e1f46e7681801323a",)),
    TieredQuery("E05", "easy", "跨语种护肤", "棕榈酰三肽-5 的分子量上限是多少道尔顿，它通过激活什么生长因子促进胶原生成？", ("b483f9ad5579d73ad0ab47ad", "236519053c026bb235abf36a")),
    TieredQuery("E06", "easy", "跨语种护肤", "为什么普通水剂配方的左旋维C在出厂后容易氧化并产生促氧化悖论？", ("e46c34bd0c213b9ead7561d6", "6bab0cf502bce9ace8c49734")),
    TieredQuery("E07", "easy", "跨语种护肤", "OUMERE 实验室是由哪位细胞生物学家创立的，核心关注什么皮肤科学领域？", ("3f23c2a2e581be3cd449470f", "8469367ceb86a18fb90972d4")),
    TieredQuery("E08", "easy", "纯文本PDF", "Why are large language models becoming a crucial building block in developing agents for reasoning and tool usage?", ("42b9d04fe0867e6cbcced467",)),
    TieredQuery("E09", "easy", "简单表格MD", "What is the price and stock count for Juicy Apples and Bananas?", ("b97c8e9c3d96b6912f67c2e0",)),
    TieredQuery("E10", "easy", "简单DOCX", "What are the favorite things listed above Analysis (Parrots and Hockey)?", ("cc0d1d516af756e2b6f8367a",)),

    # ==================== MEDIUM (10 queries) ====================
    TieredQuery("M01", "medium", "复杂长表格DOCX", "Which ISO/IEC Directives Clause forbids title-case headings in the DOCLANG spec?", ("d9a8c1e4f49568af5fad6534",)),
    TieredQuery("M02", "medium", "复杂长表格DOCX", "What action is needed for Foreword Boilerplate in the ISO/IEC JTC 1 PAS submission?", ("e4f37d4d3388b6592314f5d4",)),
    TieredQuery("M03", "medium", "复杂长表格DOCX", "Where must referenced documents required to implement DOCLANG appear according to Clause 15?", ("4cde6dfb6161636b6f8e03e4",)),
    TieredQuery("M04", "medium", "东亚编号DOCX", "东亚编号测试文档中，chineseLegalSimplified 和 ideographTraditional 分别使用什么编号符号？", ("bf4cfb7b4ec1a7fdeb6f30d9",)),
    TieredQuery("M05", "medium", "东亚编号DOCX", "为什么东亚条款列表编号从第九条开始测试，跨越了哪个中文数字边界？", ("33ef55dd0d9a809dd2105c93",)),
    TieredQuery("M06", "medium", "嵌套表格DOCX", "What is inside the Nested Table in the docx tables example?", ("09230e865cc6da984ed04373",)),
    TieredQuery("M07", "medium", "富单元格DOCX", "In docling_rich_cells, which table sections demonstrate nested tables and pictures inside cells?", ("6930fe6e01dee01b1a72a955", "75d2db2ac8c1626bf4bed3cb")),
    TieredQuery("M08", "medium", "跨表恢复列表DOCX", "In the list interrupted by a table, what are the two items before the table?", ("7df5f5643bf68c32133d3366",)),
    TieredQuery("M09", "medium", "表单/维修单PDF", "What is the phone number and address of ZAVA AUTO REPAIR on Preliminary Estimate EST-1008?", ("391beb3fab3924f799828f55", "5dda5cff834d99e565c8d509", "414d75158b2c3fe3738a8606", "7909e76e28c2413c3375180d")),
    TieredQuery("M10", "medium", "书签大纲PDF", "In the bookmark sample document, what text appears under PART I - DEFINITIONS and 1. Interpretation?", ("4e40f5f0e1c8fa5ef3e1721b", "63b084169ce7674fdb5a9966")),

    # ==================== HARD (10 queries) ====================
    TieredQuery("H01", "hard", "扫描版体检报告", "患者体检扫描报告中血压测量值是多少，是否高于正常参考范围？", ("c71906d6e41cf72b1c58084f",)),
    TieredQuery("H02", "hard", "扫描版体检报告", "这位患者主诉持续性头痛多久了，每周发作几次、疼痛评分是多少？", ("e63768f12e5e5d21f0215dfe",)),
    TieredQuery("H03", "hard", "扫描版体检报告", "What is the Report ID and Primary Physician for Jonathan Michael Harrison?", ("caef55cf4ca059e83884860a", "a29621c179838f82744c5a4e")),
    TieredQuery("H04", "hard", "无边框表格PDF", "Which SKU is the primary variance driver with a -24 unit discrepancy?", ("4a15ac3e4ed91085e3753b85",)),
    TieredQuery("H05", "hard", "无边框表格PDF", "仓库库存核对报告的总差异成本和整体准确率是多少？", ("065ba1e4d4d2824a8e210f90",)),
    TieredQuery("H06", "hard", "小票票据PDF", "TechMart Electronics 小票总金额是多少，使用什么信用卡尾号和授权码支付？", ("aa1c84fb1d6e9112047d018d",)),
    TieredQuery("H07", "hard", "图表混合学术PDF", "What happens to the stainless steel corrosion product layer in 0.5 M H2SO4 with and without ES inhibitor?", ("4d16cd7f205c3e81ee914c07", "185a851f4831f91b8a3ffee0")),
    TieredQuery("H08", "hard", "老旧论文PDF", "In Backus 1977, what controlling operator COMP is needed for sequences and metacomposition?", ("78121a2634f742bbe9f7931b", "5c5fec9e33436eeb3f52dc8d")),
    TieredQuery("H09", "hard", "SDT控件表格DOCX", "In docling_sdt_table_cells, what are the Owner and Status dates inside the content-control table?", ("dc8496faa32acc0b8dcae719",)),
    TieredQuery("H10", "hard", "旋转/隐形文本PDF", "Which fixture contains 'Rotated page fixture' vs 'Invisible OCR text layer'?", ("ae26f861a1a8c78710e94d19", "88bd3aa06e80be58cac45e45")),

    # ==================== LONG DOCS (10 queries across 30 multi-page PDFs) ====================
    TieredQuery("L01", "long_docs", "36页临床皮肤MLLM", "临床皮肤科多模态大模型评估中，连续评分与准确率指标使用了多少置信区间的统计汇总？", ("5ff153d1fbd24d725c841bc7",)),
    TieredQuery("L02", "long_docs", "14页化妆品成分LLM", "Why do sigma and pi bonds matter in calculating molecular structure of cosmetic ingredients?", ("efc5e133fb889b66a957d11d",)),
    TieredQuery("L03", "long_docs", "17页肤色与皱纹追踪", "化妆品疗效追踪中 CLAHE（对比度受限自适应直方图均衡化）与全局直方图均衡有什么区别？", ("338024fcb73e4d84684962a5",)),
    TieredQuery("L04", "long_docs", "19页SkinAgent安全框架", "In SkinAgent AI, how is the CIOS output used as bounded visual evidence for non-diagnostic support?", ("90c1f288a0f42480b4c7b597",)),
    TieredQuery("L05", "long_docs", "14页护肤推荐系统", "AI 辅助护肤推荐系统的 Facial Landmark Detection 子系统主要检测面部的哪些区域？", ("ebe04dc43d0abd227a7af36a",)),
    TieredQuery("L06", "long_docs", "22页表皮稳态与银屑病", "In the epidermis homeostasis table, what is the value and unit for Adhesion factor of CC (σc)?", ("ae65f29d4b0c4a3bbdfd4efd",)),
    TieredQuery("L07", "long_docs", "5页PSO-Net银屑病评分", "PSO-Net 自动化银屑病评估中绝对 PASI 评分的取值范围是多少？", ("784ceef2b2b682f88d1eef83",)),
    TieredQuery("L08", "long_docs", "16页LayoutParser论文", "In Section 3.2 of the LayoutParser paper, what role do Layout Data Structures play?", ("3a63aa90c3ea8947b111823e",)),
    TieredQuery("L09", "long_docs", "23页Derm1M数据集", "Which Nature paper by Andre Esteva et al. is cited as reference [11] for dermatologist-level skin cancer classification?", ("b19393a39a0a3db0f025fda9",)),
    TieredQuery("L10", "long_docs", "6页护肤品功效评估", "Which section in Evaluating the Efficacy of Skincare Product covers Facial Pore Simulation?", ("a54b5ca39ed5ab9115fe419c",)),
)


def _compute_metrics(ranked_ids: list[str], expected_ids: set[str], k: int = 3) -> tuple[float, float, float]:
    top_k = ranked_ids[:k]
    hits = [1.0 if cid in expected_ids else 0.0 for cid in top_k]
    recall = 1.0 if any(hits) else 0.0
    mrr = 0.0
    for idx, h in enumerate(hits):
        if h > 0:
            mrr = 1.0 / (idx + 1)
            break
    dcg = sum(h / math.log2(idx + 2) for idx, h in enumerate(hits))
    ideal_hits = min(len(expected_ids), k)
    idcg = sum(1.0 / math.log2(idx + 2) for idx in range(ideal_hits))
    ndcg = (dcg / idcg) if idcg > 0 else 0.0
    return recall, mrr, ndcg


def _rrf_fuse(bm25_order: list[int], vec_order: list[int], k_rrf: int = 60) -> list[int]:
    scores: dict[int, float] = {}
    for rank, idx in enumerate(bm25_order):
        scores[idx] = scores.get(idx, 0.0) + 1.0 / (k_rrf + rank + 1)
    for rank, idx in enumerate(vec_order):
        scores[idx] = scores.get(idx, 0.0) + 1.0 / (k_rrf + rank + 1)
    return [idx for idx, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True)]


async def _parse_all() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ingestion: list[dict[str, Any]] = []
    chunks_out: list[dict[str, Any]] = []
    for tier in ("easy", "medium", "hard"):
        for p in sorted((DOCS_DIR / tier).iterdir()):
            t0 = time.perf_counter()
            try:
                parsed = await aparse_document(p, doc_id=p.stem)
                chunks = chunk_document_parent_child(
                    parsed, child_chunk_size=360, child_chunk_overlap=48, doc_type="general_doc"
                )
                dt = round((time.perf_counter() - t0) * 1000, 1)
                md = parsed.markdown or ""
                tlines = sum(1 for ln in md.splitlines() if "|" in ln)
                ingestion.append(
                    {"tier": tier, "file": p.name, "doc_id": p.stem, "status": "OK", "ms": dt, "chars": len(md), "table_lines": tlines, "chunks": len(chunks), "error": ""}
                )
                for idx, c in enumerate(chunks):
                    chunks_out.append(
                        {"tier": tier, "doc_id": p.stem, "file": p.name, "chunk_id": c.chunk_id, "chunk_idx": idx, "child_content": c.child_content, "parent_content": c.parent_content}
                    )
            except Exception as exc:
                dt = round((time.perf_counter() - t0) * 1000, 1)
                ingestion.append(
                    {"tier": tier, "file": p.name, "doc_id": p.stem, "status": "ERR", "ms": dt, "chars": 0, "table_lines": 0, "chunks": 0, "error": f"{type(exc).__name__}: {exc}"}
                )
    CACHE_PATH.write_text(json.dumps({"ingestion": ingestion, "chunks": chunks_out}, ensure_ascii=False, indent=2), encoding="utf-8")
    return ingestion, chunks_out


async def main(use_cache: bool) -> None:
    if use_cache and CACHE_PATH.exists():
        cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        ingestion_rows = list(cached["ingestion"])
        all_chunks = list(cached["chunks"])
        if LONG_CACHE_PATH.exists():
            long_cached = json.loads(LONG_CACHE_PATH.read_text(encoding="utf-8"))
            for row in long_cached["ingestion"]:
                row.setdefault("tier", "long_docs")
                ingestion_rows.append(row)
            all_chunks.extend(long_cached["chunks"])
    else:
        ingestion_rows, all_chunks = await _parse_all()

    chunk_ids = [c["chunk_id"] for c in all_chunks]
    chunk_id_set = set(chunk_ids)
    for q in EVAL_QUERIES:
        missing = [cid for cid in q.expected_chunk_ids if cid not in chunk_id_set]
        if missing:
            raise RuntimeError(f"{q.qid} references missing chunk_ids: {missing}")

    corpus_texts = [c["child_content"] for c in all_chunks]
    bm25 = BM25(corpus_texts)

    t_emb0 = time.perf_counter()
    corpus_vecs_list: list[list[float]] = []
    for i in range(0, len(corpus_texts), 24):
        corpus_vecs_list.extend(await aembed_texts(corpus_texts[i : i + 24]))
    corpus_embed_ms = (time.perf_counter() - t_emb0) * 1000
    corpus_mat = np.array(corpus_vecs_list, dtype=np.float32)
    corpus_mat /= np.clip(np.linalg.norm(corpus_mat, axis=1, keepdims=True), 1e-9, None)

    query_vecs = await aembed_texts([q.query for q in EVAL_QUERIES])
    query_mat = np.array(query_vecs, dtype=np.float32)
    query_mat /= np.clip(np.linalg.norm(query_mat, axis=1, keepdims=True), 1e-9, None)

    strategies = ("BM25_Only", "Vector_Only", "Hybrid_RRF", "Hybrid_RRF_Rerank")
    results: dict[str, list[dict[str, Any]]] = {s: [] for s in strategies}

    for qi, q in enumerate(EVAL_QUERIES):
        expected = set(q.expected_chunk_ids)

        t0 = time.perf_counter()
        bm25_scores = bm25.scores(q.query)
        bm25_order = sorted(range(len(corpus_texts)), key=lambda i: bm25_scores[i], reverse=True)
        bm25_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        cos_scores = corpus_mat @ query_mat[qi]
        vec_order = [int(i) for i in np.argsort(-cos_scores)]
        vec_ms = (time.perf_counter() - t1) * 1000

        t2 = time.perf_counter()
        rrf_order = _rrf_fuse(bm25_order[:30], vec_order[:30], k_rrf=60)
        rrf_ms = (time.perf_counter() - t2) * 1000 + bm25_ms + vec_ms

        t3 = time.perf_counter()
        cand_indices = rrf_order[:15]
        cand_docs = [all_chunks[idx]["parent_content"][:1200] for idx in cand_indices]
        rerank_scores = await arerank_texts(q.query, cand_docs)
        rerank_order = [idx for idx, _ in sorted(zip(cand_indices, rerank_scores), key=lambda x: x[1], reverse=True)]
        rerank_ms = (time.perf_counter() - t3) * 1000 + rrf_ms

        for s_name, (order, lat) in {
            "BM25_Only": (bm25_order, bm25_ms),
            "Vector_Only": (vec_order, vec_ms),
            "Hybrid_RRF": (rrf_order, rrf_ms),
            "Hybrid_RRF_Rerank": (rerank_order, rerank_ms),
        }.items():
            ranked_cids = [chunk_ids[i] for i in order]
            r, m, n = _compute_metrics(ranked_cids, expected, k=3)
            top1_doc = all_chunks[order[0]]["doc_id"] if order else "N/A"
            results[s_name].append({"qid": q.qid, "tier": q.tier, "r": r, "m": m, "n": n, "lat": lat, "top1_doc": top1_doc})

    lines = [
        "# 60 份分级真实公开文档 RAG 解析与检索消融报告",
        "",
        f"- 文档集: `eval/datasets/real_rag_docs/{{easy,medium,hard,long_docs}}/`（共 **{len(ingestion_rows)}** 份）",
        f"- 成功入库文档: **{sum(1 for r in ingestion_rows if r['status'] == 'OK')}/{len(ingestion_rows)}** 份，共 **{len(all_chunks)}** 个 Parent-Child 切片",
        f"- 语料向量化总耗时 (`BAAI/bge-m3`, {len(all_chunks)} chunks): **{corpus_embed_ms:.1f} ms**",
        f"- 评测问题数: **{len(EVAL_QUERIES)}**（Easy 10 + Medium 10 + Hard 10 + Long_Docs 10）",
        "",
        "## 1. Docling 分级解析统计",
        "",
        "| 难度 | 文件数 | 成功/失败 | 平均耗时 (ms) | 总字符数 | 总表格行 | 总切片数 | 失败文件 |",
        "|---|---:|---|---:|---:|---:|---:|---|",
    ]
    for tier in ("easy", "medium", "hard", "long_docs"):
        t_rows = [r for r in ingestion_rows if r.get("tier") == tier]
        if not t_rows:
            continue
        ok_rows = [r for r in t_rows if r["status"] == "OK"]
        err_rows = [r for r in t_rows if r["status"] != "OK"]
        avg_ms = sum(r["ms"] for r in ok_rows) / max(len(ok_rows), 1)
        err_str = ", ".join(f"`{r['file']}` ({r['error']})" for r in err_rows) if err_rows else "None"
        lines.append(
            f"| `{tier}` | {len(t_rows)} | {len(ok_rows)}/{len(err_rows)} | {avg_ms:.1f} | {sum(r['chars'] for r in ok_rows)} | {sum(r['table_lines'] for r in ok_rows)} | {sum(r['chunks'] for r in ok_rows)} | {err_str} |"
        )

    lines.extend(["", f"## 2. 总体检索策略消融对比 ({len(EVAL_QUERIES)} Queries, k=3)", "", "| 策略 | Recall@3 | MRR@3 | NDCG@3 | Avg Latency (ms) | 未命中 (Misses) |", "|---|---:|---:|---:|---:|---|"])
    for s in strategies:
        rows = results[s]
        misses = [f"{x['qid']}(top1={x['top1_doc']})" for x in rows if x["r"] == 0.0]
        lines.append(
            f"| `{s}` | {sum(x['r'] for x in rows)/len(rows):.3f} ({int(sum(x['r'] for x in rows))}/{len(rows)}) | {sum(x['m'] for x in rows)/len(rows):.3f} | {sum(x['n'] for x in rows)/len(rows):.3f} | {sum(x['lat'] for x in rows)/len(rows):.1f} | {', '.join(misses) if misses else 'None'} |"
        )

    lines.extend(["", "## 3. 分难度梯度检索表现 (Easy / Medium / Hard / Long_Docs, k=3)", "", "| 难度 | 策略 | Recall@3 | MRR@3 | NDCG@3 |", "|---|---|---:|---:|---:|"])
    for tier in ("easy", "medium", "hard", "long_docs"):
        for s in strategies:
            t_rows = [x for x in results[s] if x["tier"] == tier]
            if not t_rows:
                continue
            lines.append(
                f"| `{tier}` | `{s}` | {sum(x['r'] for x in t_rows)/len(t_rows):.3f} ({int(sum(x['r'] for x in t_rows))}/{len(t_rows)}) | {sum(x['m'] for x in t_rows)/len(t_rows):.3f} | {sum(x['n'] for x in t_rows)/len(t_rows):.3f} |"
            )

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--use-cache", action="store_true", help="Reuse _parsed_cache.json from previous Docling run")
    args = parser.parse_args()
    asyncio.run(main(use_cache=args.use_cache))
