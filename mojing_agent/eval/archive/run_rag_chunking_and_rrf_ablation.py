"""Comprehensive RAG Ablation: Chunking Strategy/Size, Bilingual (ZH/EN), RRF Grid Search & Rerank Target.

Uses the 59 parsed authentic documents (1.64M chars across easy, medium, hard, and 30 multi-page long PDFs).
Evaluates using chunk-ID-independent Evidence-Span matching (`expected_doc` + `evidence_any_of`)
so different chunking granularities (128, 256, 360, 512 tokens; Parent-Child vs Flat) are compared fairly.
"""
from __future__ import annotations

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

from llama_index.core import Document  # noqa: E402
from llama_index.core.node_parser import SentenceSplitter  # noqa: E402

from Mojing.product_resolver.bm25 import BM25  # noqa: E402
from Mojing.rag.doc_ingestion import ParsedDocument, chunk_document_parent_child  # noqa: E402
from Mojing.rag.embedder import aembed_texts, arerank_texts  # noqa: E402

DOCS_DIR = ROOT / "eval" / "datasets" / "real_rag_docs"
REPORT_PATH = ROOT / "eval" / "reports" / "rag_chunking_and_rrf_ablation_report.md"


@dataclass(frozen=True)
class SpanQuery:
    qid: str
    lang: str  # "zh" | "en"
    tier: str  # "easy" | "medium" | "hard" | "long_docs"
    query: str
    expected_docs: tuple[str, ...]
    evidence_all_of: tuple[str, ...]  # case-insensitive substrings that must appear in matched chunk


QUERIES: tuple[SpanQuery, ...] = (
    # ==================== 16 CHINESE QUERIES (Cross-lingual + Native ZH) ====================
    SpanQuery("ZH01", "zh", "easy", "皮肤表面的酸性保护膜正常 pH 范围是多少？", ("oumere_glossary", "oumere_llms"), ("4.5", "acid mantle")),
    SpanQuery("ZH02", "zh", "easy", "哪一种依赖酸性环境的酶负责把鞘磷脂水解成神经酰胺？", ("oumere_glossary",), ("sphingomyelinase", "ceramide")),
    SpanQuery("ZH03", "zh", "easy", "绿茶多酚 EGCG 如何减少紫外线照射后的 DNA 损伤？", ("oumere_green_tea_extract",), ("cyclobutane pyrimidine dimers", "egcg")),
    SpanQuery("ZH04", "zh", "easy", "绿茶提取物在配方中适宜的 pH 范围以及为什么需要冷配？", ("oumere_green_tea_extract",), ("4.5", "cold-process")),
    SpanQuery("ZH05", "zh", "easy", "棕榈酰三肽-5 的分子量上限是多少道尔顿，激活什么通路？", ("oumere_peptides",), ("1000 da", "palmitoyl tripeptide-5")),
    SpanQuery("ZH06", "zh", "easy", "为什么普通水剂配方的左旋维C容易氧化并产生促氧化悖论？", ("oumere_antioxidant_stability_matrix",), ("l-ascorbic acid", "oxidize")),
    SpanQuery("ZH07", "zh", "medium", "东亚编号测试文档中，chineseLegalSimplified 使用什么中文大写编号？", ("docling_east_asian_lists",), ("chineselegalsimplified", "壹")),
    SpanQuery("ZH08", "zh", "medium", "为什么东亚条款列表编号从第九条开始测试？", ("docling_east_asian_lists",), ("第九条", "十")),
    SpanQuery("ZH09", "zh", "hard", "患者体检扫描报告中血压测量值和正常参考范围分别是多少？", ("markitdown_medical_report_scan",), ("142/88", "120/80")),
    SpanQuery("ZH10", "zh", "hard", "扫描版体检报告里患者持续性头痛每周发作几次、评分是多少？", ("markitdown_medical_report_scan",), ("3-4 times per week", "6-7/10")),
    SpanQuery("ZH11", "zh", "hard", "仓库库存核对报告的总差异成本和整体准确率是多少？", ("markitdown_borderless_table",), ("4,287.50", "97.2%")),
    SpanQuery("ZH12", "zh", "hard", "TechMart Electronics 小票总金额和 Visa 卡尾号是多少？", ("markitdown_receipt_purchase",), ("821.14", "4782")),
    SpanQuery("ZH13", "zh", "long_docs", "临床皮肤科多模态大模型评估中，连续评分与准确率指标使用了多少置信区间？", ("arxiv_long_07_2605.04098v1",), ("95% confidence", "continuous rating")),
    SpanQuery("ZH14", "zh", "long_docs", "化妆品疗效追踪中 CLAHE 与全局直方图均衡有什么区别？", ("arxiv_long_17_2008.01483v1",), ("clahe", "global image contrast")),
    SpanQuery("ZH15", "zh", "long_docs", "AI 护肤推荐系统的 Facial Landmark Detection 子系统检测面部哪些区域？", ("arxiv_long_22_2403.13466v1",), ("facial landmark", "forehead")),
    SpanQuery("ZH16", "zh", "long_docs", "PSO-Net 自动化银屑病评估中绝对 PASI 评分的取值范围是多少？", ("arxiv_long_27_2501.18782v1",), ("pasi", "0-72")),

    # ==================== 16 ENGLISH QUERIES ====================
    SpanQuery("EN01", "en", "easy", "Why are large language models becoming a crucial building block in developing agents?", ("markitdown_pdf_cleanup_plain",), ("large language models", "tool usage")),
    SpanQuery("EN02", "en", "easy", "What is the price and stock count for Juicy Apples and Bananas?", ("unstructured_simple_table",), ("juicy apples", "739")),
    SpanQuery("EN03", "en", "easy", "What are the favorite things listed above Analysis (Parrots and Hockey)?", ("unstructured_simple",), ("parrots", "hockey")),
    SpanQuery("EN04", "en", "medium", "Which ISO/IEC Directives Clause forbids title-case headings in DOCLANG?", ("docling_rich_tables_01",), ("title-case headings", "22.2")),
    SpanQuery("EN05", "en", "medium", "What action is needed for Foreword Boilerplate in the ISO/IEC JTC 1 PAS submission?", ("docling_rich_tables_01",), ("foreword boilerplate", "pas foreword")),
    SpanQuery("EN06", "en", "medium", "What is inside the Nested Table in the docx tables example?", ("unstructured_docx_tables",), ("nested table", "lorem ipsum")),
    SpanQuery("EN07", "en", "medium", "In the list interrupted by a table, what are the two items before the table?", ("docling_list_resumed_after_table",), ("first item before", "second item before")),
    SpanQuery("EN08", "en", "medium", "What is the phone number and address of ZAVA AUTO REPAIR on Estimate EST-1008?", ("markitdown_multipage_repair_inv", "markitdown_pdf_cleanup_form"), ("zava auto repair", "123 main street")),
    SpanQuery("EN09", "en", "hard", "What is the Report ID and Primary Physician for Jonathan Michael Harrison?", ("markitdown_medical_report_scan",), ("jonathan michael harrison",)),
    SpanQuery("EN10", "en", "hard", "Which SKU is the primary variance driver with a -24 unit discrepancy?", ("markitdown_borderless_table",), ("sku-4563", "-24")),
    SpanQuery("EN11", "en", "hard", "What happens to the stainless steel corrosion product layer in 0.5 M H2SO4 with ES inhibitor?", ("unstructured_embedded_images_tables",), ("stainless steel", "corrosion")),
    SpanQuery("EN12", "en", "hard", "In docling_sdt_table_cells, what are the Owner and Status dates inside the table?", ("docling_sdt_table_cells",), ("a. reviewer", "2026-09-11")),
    SpanQuery("EN13", "en", "long_docs", "Why do sigma and pi bonds matter in calculating molecular structure of cosmetic ingredients?", ("arxiv_long_14_2608.14631v1",), ("sigma and pi bonds", "molecular structure")),
    SpanQuery("EN14", "en", "long_docs", "In SkinAgent AI, how is the CIOS output used as bounded visual evidence?", ("arxiv_long_20_2609.29341v1",), ("cios", "bounded visual evidence")),
    SpanQuery("EN15", "en", "long_docs", "In the epidermis homeostasis table, what is the value for Adhesion factor of CC?", ("arxiv_long_25_1312.1401v3",), ("adhesion factor", "0.5")),
    SpanQuery("EN16", "en", "long_docs", "In Section 3.2 of LayoutParser, what role do Layout Data Structures play?", ("unstructured_layout_parser_paper",), ("layout data structures", "layoutparser")),
)


def _load_reconstructed_docs() -> list[ParsedDocument]:
    docs: dict[str, list[str]] = {}
    meta: dict[str, str] = {}
    for fname in ("_parsed_cache.json", "_long_docs_cache.json"):
        data = json.loads((DOCS_DIR / fname).read_text(encoding="utf-8"))
        for c in data["chunks"]:
            did = c["doc_id"]
            meta[did] = c["file"]
            arr = docs.setdefault(did, [])
            if c["parent_content"] not in arr:
                arr.append(c["parent_content"])
    return [
        ParsedDocument(
            doc_id=did,
            doc_name=meta[did],
            markdown="\n\n".join(parts),
            page_count=1,
            table_count=0,
            parser_backend="cached",
            parse_ms=0.0,
        )
        for did, parts in sorted(docs.items())
    ]


def _build_flat_chunks(pdocs: list[ParsedDocument], chunk_size: int, overlap: int) -> list[dict[str, str]]:
    splitter = SentenceSplitter(chunk_size=chunk_size, chunk_overlap=overlap)
    out: list[dict[str, str]] = []
    for pd in pdocs:
        nodes = splitter.get_nodes_from_documents([Document(text=pd.markdown)])
        for idx, n in enumerate(nodes):
            txt = (n.get_content() if hasattr(n, "get_content") else n.text).strip()
            if txt:
                out.append({"doc_id": pd.doc_id, "child": txt, "parent": txt, "id": f"{pd.doc_id}#f{idx}"})
    return out


def _build_parent_child_chunks(pdocs: list[ParsedDocument], chunk_size: int, overlap: int) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for pd in pdocs:
        pcs = chunk_document_parent_child(pd, child_chunk_size=chunk_size, child_chunk_overlap=overlap, doc_type="general_doc")
        for c in pcs:
            out.append({"doc_id": c.doc_id, "child": c.child_content, "parent": c.parent_content, "id": c.chunk_id})
    return out


def _is_hit(chunk: dict[str, str], q: SpanQuery) -> bool:
    if chunk["doc_id"] not in q.expected_docs:
        return False
    hay = (chunk["child"] + "\n" + chunk["parent"]).lower()
    return all(pat.lower() in hay for pat in q.evidence_all_of)


def _metrics_at_k(ordered_indices: list[int], chunks: list[dict[str, str]], q: SpanQuery, k: int = 3) -> tuple[float, float, float, float]:
    top_k = ordered_indices[:k]
    span_hits = [1.0 if _is_hit(chunks[i], q) else 0.0 for i in top_k]
    doc_hit = 1.0 if any(chunks[i]["doc_id"] in q.expected_docs for i in top_k) else 0.0
    recall = 1.0 if any(span_hits) else 0.0
    mrr = 0.0
    for idx, h in enumerate(span_hits):
        if h > 0:
            mrr = 1.0 / (idx + 1)
            break
    dcg = sum(h / math.log2(idx + 2) for idx, h in enumerate(span_hits))
    idcg = 1.0  # at least 1 relevant span in top-1 ideal
    ndcg = min(1.0, dcg / idcg)
    return recall, mrr, ndcg, doc_hit


def _weighted_rrf(bm25_order: list[int], vec_order: list[int], *, k_rrf: int, w_bm25: float, w_vec: float) -> list[int]:
    scores: dict[int, float] = {}
    for rank, idx in enumerate(bm25_order):
        scores[idx] = scores.get(idx, 0.0) + w_bm25 / (k_rrf + rank + 1)
    for rank, idx in enumerate(vec_order):
        scores[idx] = scores.get(idx, 0.0) + w_vec / (k_rrf + rank + 1)
    return [idx for idx, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True)]


async def _embed_all(texts: list[str]) -> np.ndarray:
    vecs: list[list[float]] = []
    for i in range(0, len(texts), 32):
        vecs.extend(await aembed_texts(texts[i : i + 32]))
    mat = np.array(vecs, dtype=np.float32)
    mat /= np.clip(np.linalg.norm(mat, axis=1, keepdims=True), 1e-9, None)
    return mat


def _agg(rows: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    n = max(len(rows), 1)
    return (
        sum(r[0] for r in rows) / n,
        sum(r[1] for r in rows) / n,
        sum(r[2] for r in rows) / n,
        sum(r[3] for r in rows) / n,
    )


async def main() -> None:
    pdocs = _load_reconstructed_docs()
    # Sanity-check every query's evidence span exists in its expected doc(s)
    doc_map = {d.doc_id: d.markdown.lower() for d in pdocs}
    for q in QUERIES:
        ok = any(all(p.lower() in doc_map[did] for p in q.evidence_all_of) for did in q.expected_docs)
        if not ok:
            raise RuntimeError(f"Query {q.qid} evidence_all_of {q.evidence_all_of} not found in {q.expected_docs}")

    q_mat = await _embed_all([q.query for q in QUERIES])

    lines = [
        "# RAG 切块策略、RRF 参数搜索、中英文区分与重排策略消融报告",
        "",
        f"- 语料规模: **{len(pdocs)}** 份真实公开文档（共 **{sum(len(d.markdown) for d in pdocs):,}** 字符）",
        f"- 评测集: **{len(QUERIES)}** 条 Evidence-Span 标注问题（中文跨语种/原生 `zh=16` + 英文 `en=16`，覆盖 `easy/medium/hard/long_docs`）",
        "- 公平评测指标: `Recall@3` / `MRR@3` / `NDCG@3`（基于事实片段命中，不受切块 ID 变化影响）+ `DocRecall@3`（文档级命中率）",
        "",
        "## 1. 切块策略与块大小消融 (Suite A)",
        "",
        "| 切块方案 | 切片总数 | 平均子块字符 | 编码耗时(ms) | Vec Recall@3 | Vec MRR@3 | Hyb(0.3/1.0) Recall@3 | Hyb MRR@3 | ZH Recall@3 | EN Recall@3 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    chunk_configs = [
        ("ParentChild_128_24", lambda: _build_parent_child_chunks(pdocs, 128, 24)),
        ("ParentChild_256_32", lambda: _build_parent_child_chunks(pdocs, 256, 32)),
        ("ParentChild_360_48 (现行)", lambda: _build_parent_child_chunks(pdocs, 360, 48)),
        ("ParentChild_512_64", lambda: _build_parent_child_chunks(pdocs, 512, 64)),
        ("Flat_Sentence_256_32", lambda: _build_flat_chunks(pdocs, 256, 32)),
        ("Flat_Sentence_512_64", lambda: _build_flat_chunks(pdocs, 512, 64)),
    ]

    baseline_cache: dict[str, Any] = {}
    for label, builder in chunk_configs:
        chunks = builder()
        texts = [c["child"] for c in chunks]
        bm25 = BM25(texts)
        t0 = time.perf_counter()
        c_mat = await _embed_all(texts)
        emb_ms = (time.perf_counter() - t0) * 1000
        avg_chars = sum(len(t) for t in texts) / max(len(texts), 1)

        vec_rows, hyb_rows, zh_rows, en_rows = [], [], [], []
        bm25_orders, vec_orders = [], []
        for qi, q in enumerate(QUERIES):
            b_scores = bm25.scores(q.query)
            b_ord = sorted(range(len(texts)), key=lambda i: b_scores[i], reverse=True)
            v_scores = c_mat @ q_mat[qi]
            v_ord = [int(i) for i in np.argsort(-v_scores)]
            h_ord = _weighted_rrf(b_ord[:40], v_ord[:40], k_rrf=30, w_bm25=0.3, w_vec=1.0)
            bm25_orders.append(b_ord)
            vec_orders.append(v_ord)
            vec_rows.append(_metrics_at_k(v_ord, chunks, q, 3))
            hm = _metrics_at_k(h_ord, chunks, q, 3)
            hyb_rows.append(hm)
            (zh_rows if q.lang == "zh" else en_rows).append(hm)

        vr, vm, _, _ = _agg(vec_rows)
        hr, hm, _, _ = _agg(hyb_rows)
        zr, _, _, _ = _agg(zh_rows)
        er, _, _, _ = _agg(en_rows)
        lines.append(
            f"| `{label}` | {len(chunks)} | {avg_chars:.0f} | {emb_ms:.0f} | {vr:.3f} | {vm:.3f} | {hr:.3f} | {hm:.3f} | {zr:.3f} | {er:.3f} |"
        )
        if "360_48" in label:
            baseline_cache = {"chunks": chunks, "bm25_orders": bm25_orders, "vec_orders": vec_orders}

    # ==================== SUITE B: RRF GRID SEARCH ====================
    lines.extend([
        "",
        "## 2. RRF 参数网格搜索 (Suite B, 基于 `ParentChild_360_48`)",
        "",
        "| `k_rrf` | `(w_bm25, w_vec)` | Overall Recall@3 | Overall MRR@3 | Overall NDCG@3 | ZH Recall@3 | ZH MRR@3 | EN Recall@3 | EN MRR@3 |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    b_chunks = baseline_cache["chunks"]
    b_ords = baseline_cache["bm25_orders"]
    v_ords = baseline_cache["vec_orders"]
    best_cfg = (60, 1.0, 1.0)
    best_score = -1.0
    for k_rrf in (10, 30, 60, 100):
        for w_bm25, w_vec in ((1.0, 1.0), (0.5, 1.0), (0.3, 1.0), (0.15, 1.0)):
            all_r, zh_r, en_r = [], [], []
            for qi, q in enumerate(QUERIES):
                ord_idx = _weighted_rrf(b_ords[qi][:40], v_ords[qi][:40], k_rrf=k_rrf, w_bm25=w_bm25, w_vec=w_vec)
                m = _metrics_at_k(ord_idx, b_chunks, q, 3)
                all_r.append(m)
                (zh_r if q.lang == "zh" else en_r).append(m)
            or_rec, or_mrr, or_ndcg, _ = _agg(all_r)
            z_rec, z_mrr, _, _ = _agg(zh_r)
            e_rec, e_mrr, _, _ = _agg(en_r)
            if (or_rec, or_mrr) > (best_score, 0.0):
                best_score = or_rec
                best_cfg = (k_rrf, w_bm25, w_vec)
            lines.append(
                f"| {k_rrf} | `({w_bm25:.2f}, {w_vec:.1f})` | {or_rec:.3f} | {or_mrr:.3f} | {or_ndcg:.3f} | {z_rec:.3f} | {z_mrr:.3f} | {e_rec:.3f} | {e_mrr:.3f} |"
            )

    # ==================== SUITE C: RERANK TARGET ABLATION ====================
    lines.extend([
        "",
        f"## 3. 重排策略与中英文/长文档对比 (Suite C, 基于最优 RRF `k={best_cfg[0]}, w=({best_cfg[1]}, {best_cfg[2]})`)",
        "",
        "| 策略 | Overall Recall@3 | Overall MRR@3 | Overall NDCG@3 | DocRecall@3 | ZH Recall@3 | EN Recall@3 | Long_Docs Recall@3 | Avg Latency(ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    rerank_modes = [
        ("BM25_Only", "bm25", 0, ""),
        ("Vector_Only", "vec", 0, ""),
        (f"Weighted_RRF (k={best_cfg[0]}, w={best_cfg[1]})", "rrf", 0, ""),
        ("Rerank_Parent_1200 (旧方案, top15)", "rerank", 15, "parent"),
        ("Rerank_Child_Focused (新方案, top15)", "rerank", 15, "child"),
        ("Rerank_Child_Focused (新方案, top25)", "rerank", 25, "child"),
    ]
    for name, mode, topn, target in rerank_modes:
        all_m, zh_m, en_m, long_m, lats = [], [], [], [], []
        for qi, q in enumerate(QUERIES):
            t0 = time.perf_counter()
            if mode == "bm25":
                ord_idx = b_ords[qi]
            elif mode == "vec":
                ord_idx = v_ords[qi]
            elif mode == "rrf":
                ord_idx = _weighted_rrf(b_ords[qi][:40], v_ords[qi][:40], k_rrf=best_cfg[0], w_bm25=best_cfg[1], w_vec=best_cfg[2])
            else:
                base_ord = _weighted_rrf(b_ords[qi][:40], v_ords[qi][:40], k_rrf=best_cfg[0], w_bm25=best_cfg[1], w_vec=best_cfg[2])
                cands = base_ord[:topn]
                texts_to_rank = [
                    b_chunks[i]["parent"][:1200] if target == "parent" else b_chunks[i]["child"]
                    for i in cands
                ]
                r_scores = await arerank_texts(q.query, texts_to_rank)
                ord_idx = [i for i, _ in sorted(zip(cands, r_scores), key=lambda x: x[1], reverse=True)]
            lats.append((time.perf_counter() - t0) * 1000)
            m = _metrics_at_k(ord_idx, b_chunks, q, 3)
            all_m.append(m)
            (zh_m if q.lang == "zh" else en_m).append(m)
            if q.tier == "long_docs":
                long_m.append(m)

        rec, mrr, ndcg, doc_rec = _agg(all_m)
        z_rec, _, _, _ = _agg(zh_m)
        e_rec, _, _, _ = _agg(en_m)
        l_rec, _, _, _ = _agg(long_m)
        lines.append(
            f"| `{name}` | {rec:.3f} | {mrr:.3f} | {ndcg:.3f} | {doc_rec:.3f} | {z_rec:.3f} | {e_rec:.3f} | {l_rec:.3f} | {sum(lats)/len(lats):.1f} |"
        )

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(main())
