"""Mojing RAG 复杂文档解析（PDF/DOCX/MD+表格）与多策略消融评测脚本（Recall@K / MRR@K / NDCG@K）。

用法:
  PYTHONPATH=. ./.venv/bin/python eval/run_rag_ablation.py
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

_ROOT = Path(__file__).resolve().parents[1]
_DOCS_DIR = _ROOT / "eval" / "datasets" / "rag_docs"
_REPORT_MD = _ROOT / "eval" / "reports" / "rag_ablation_report.md"


def _build_complex_fixtures() -> dict[str, Path]:
    """Generate realistic multi-section + tabular .md / .docx / .pdf skincare fixtures."""
    _DOCS_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Markdown with dense table + sections
    md_path = _DOCS_DIR / "skincare_formulation_matrix.md"
    md_content = """# 魔镜活性成分复配与禁忌矩阵

## 1. 高危孕期禁用与慎用成分边界
在妊娠期与哺乳期，所有维A酸类处方药（如异维A酸、阿达帕林、他扎罗汀）绝对禁用；化妆品级视黄醇（A醇）、视黄醛及高浓度水杨酸（>2%驻留型）建议全面规避。安全抗老可优先采用玻色因、胜肽（乙酰基六肽-8）与神经酰胺。

## 2. 活性成分配伍禁忌表

| 成分A | 成分B | 配伍风险 | 真实机制与规避方案 | 安全替代建议 |
|---|---|---|---|---|
| 烟酰胺 (5%+) | 高浓度果酸/水杨酸 | 潮红刺痛 | 低pH环境促使烟酰胺水解为烟酸，刺激毛细血管扩张 | 错开早晚使用，或选用缓冲型低浓度配方 |
| 视黄醇 (A醇) | 过氧化苯甲酰 (BPO) | 氧化失活 | 强氧化剂直接降解视黄醇分子并加剧脱皮 | 早用抗炎、晚用A醇，严禁同晚叠涂 |
| 高浓度原型VC | 铜肽 (蓝铜胜肽) | 螯合失效 | 铜离子加速抗坏血酸氧化，同时低pH破坏铜肽结构 | 早C晚肽，或改用温和VC衍生物 |
| 壬二酸 (15%-20%) | 磨砂膏/高浓度酒精 | 屏障损伤 | 叠加物理剥脱导致角质层过薄、刺痒加重 | 搭配3:1:1神经酰胺修护霜打底 |

## 3. 容易混淆的相似名称辨析
- **烟酰胺（Vitamin B3）** 主打控油、美白与屏障辅助修护；**烟酸（Nicotinic Acid）** 则是导致皮肤潮红发热的刺激副产物。
- **水杨酸（BHA）** 为脂溶性，擅长疏通黑头闭口；**辛酰水杨酸（LHA）** 分子量更大、渗入更浅、更温和，但妊娠期仍建议谨慎规避。
"""
    md_path.write_text(md_content, encoding="utf-8")

    # 2. DOCX with structured headings + table via python-docx
    from docx import Document

    docx_path = _DOCS_DIR / "barrier_repair_protocol.docx"
    doc = Document()
    doc.add_heading("Skin Barrier Repair Clinical Protocol", level=1)
    doc.add_paragraph(
        "Optimal physiological lipid replacement follows the 3:1:1 molar ratio of Ceramide, Cholesterol, "
        "and Free Fatty Acids. Ratios deviating from 3:1:1 delay stratum corneum recovery in compromised skin."
    )
    doc.add_heading("Lipid & Active Tolerance Table", level=2)
    tbl = doc.add_table(rows=4, cols=3)
    headers = ["Condition", "Recommended Active", "Avoidance Rule"]
    for i, h in enumerate(headers):
        tbl.rows[0].cells[i].text = h
    rows_data = [
        ("Rosacea Flare", "Azelaic Acid 10% + Centella", "Avoid denatured alcohol and high-concentration AHA"),
        ("Pregnancy Anti-Aging", "Pro-Xylane + Peptides", "Strictly avoid Retinol, Tretinoin, and leave-on 2% Salicylic Acid"),
        ("Post-Laser Erythema", "Panthenol B5 + Ceramide 3:1:1", "Avoid physical scrubs and L-Ascorbic Acid below pH 3.5"),
    ]
    for r_idx, row_vals in enumerate(rows_data, start=1):
        for c_idx, val in enumerate(row_vals):
            tbl.rows[r_idx].cells[c_idx].text = val
    doc.save(str(docx_path))

    # 3. PDF with structured text + table via reportlab
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors

    pdf_path = _DOCS_DIR / "sunscreen_uv_guide.pdf"
    pdf_doc = SimpleDocTemplate(str(pdf_path), pagesize=A4)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("UV Protection and Sunscreen Selection Specification", styles["Title"]),
        Spacer(1, 12),
        Paragraph(
            "Broad-spectrum protection requires balancing UVB (SPF 30-50+) and UVA (PA+++/PA++++). "
            "Sensitive or post-procedure skin prefers pure mineral filters (Zinc Oxide and Titanium Dioxide) "
            "to minimize stinging, whereas oily skin benefits from lightweight chemical or hybrid emulsions.",
            styles["BodyText"],
        ),
        Spacer(1, 12),
        Table(
            [
                ["Filter Type", "UV Coverage", "Best Skin Type"],
                ["Zinc Oxide (Mineral)", "UVA1 + UVA2 + UVB", "Sensitive / Rosacea / Post-Procedure"],
                ["Titanium Dioxide", "UVB + Short UVA", "Sensitive / Daily Commute"],
                ["Tinosorb S (Hybrid)", "Broad UVA + UVB", "Oily / Outdoor High Exposure"],
            ],
            style=TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]),
        ),
    ]
    pdf_doc.build(story)

    return {"md": md_path, "docx": docx_path, "pdf": pdf_path}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _ndcg_at_k(relevances: list[int], ideal_relevances: list[int], k: int) -> float:
    def _dcg(vals: list[int]) -> float:
        return sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(vals[:k]))

    idcg = _dcg(sorted(ideal_relevances, reverse=True))
    return _dcg(relevances) / idcg if idcg > 0 else 0.0


async def main() -> int:
    from Mojing.product_resolver.bm25 import BM25
    from Mojing.rag.doc_ingestion import aparse_document, chunk_document_parent_child
    from Mojing.rag.embedder import aembed_texts, arerank_texts

    fixtures = _build_complex_fixtures()

    # 1. Complex Document Parsing + Parent-Child Chunking comparison
    parse_stats: list[dict[str, Any]] = []
    parsed_docs: dict[str, Any] = {}
    for fmt, fpath in fixtures.items():
        t0 = time.perf_counter()
        pdoc = await aparse_document(fpath, doc_id=fpath.name, enable_ocr_fallback=False)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        parsed_docs[fmt] = pdoc
        has_table = "|" in pdoc.markdown and "---" in pdoc.markdown
        chunks_360 = chunk_document_parent_child(pdoc, child_chunk_size=360, child_chunk_overlap=48)
        parse_stats.append({
            "format": fmt.upper(),
            "file": fpath.name,
            "parse_ms": ms,
            "md_chars": len(pdoc.markdown),
            "table_preserved": has_table,
            "chunks_360": len(chunks_360),
        })

    # 2. Chunk-size parameter comparison on the complex markdown fixture
    chunk_param_stats: list[dict[str, Any]] = []
    for csize, coverlap in ((180, 24), (360, 48), (640, 80)):
        c_list = chunk_document_parent_child(
            parsed_docs["md"],
            child_chunk_size=csize,
            child_chunk_overlap=coverlap,
        )
        table_chunks = sum(1 for c in c_list if "|" in c.child_content)
        chunk_param_stats.append({
            "child_chunk_size": csize,
            "overlap": coverlap,
            "total_chunks": len(c_list),
            "table_chunks": table_chunks,
        })

    # 3. Build hard-negative evaluation corpus (real chunks + confusing distractors)
    corpus: list[dict[str, Any]] = []
    for fmt, pdoc in parsed_docs.items():
        for ch in chunk_document_parent_child(pdoc, child_chunk_size=360, child_chunk_overlap=48):
            corpus.append({"id": ch.chunk_id, "text": ch.child_content, "parent": ch.parent_content})

    # Add hard distractors sharing similar skincare terms to create realistic retrieval difficulty
    distractors = [
        ("dist_niacinamide_1", "烟酰胺在洗去型洁面产品中浓度通常低于1%，停留时间短，一般不会产生烟酸潮红问题。"),
        ("dist_niacinamide_2", "烟酸作为口服维生素B3补充剂可能引起面部一过性潮红，但与外用低浓度护肤品无直接等同关系。"),
        ("dist_retinol_1", "普通健康油皮在建立耐受后可以夜间使用0.1%视黄醇精华，初期建议每周2次并做好保湿。"),
        ("dist_salicylic_1", "2%水杨酸棉片常用于油痘肌局部二次清洁，针对黑头闭口疏通效果显著。"),
        ("dist_vc_1", "左旋VC精华在白天搭配防晒霜使用能增强光保护协同抗氧化效果，建议开封后避光冷藏。"),
        ("dist_ceramide_1", "神经酰胺NP是角质层天然存在的脂质成分之一，日常洁面后及时涂抹保湿乳液即可减少经皮失水。"),
        ("dist_sunscreen_1", "户外长时间暴晒建议每2小时补涂一次防晒霜，同时配合遮阳帽与防晒口罩等硬防晒。"),
        ("dist_azelaic_1", "壬二酸可用于改善局部炎性痘印，初次使用部分人群会有轻微短暂发痒感，属于常见耐受反应。"),
    ]
    for did, dtext in distractors:
        corpus.append({"id": did, "text": dtext, "parent": dtext})

    # Precompute cloud embeddings & BM25 index
    bm25 = BM25([c["text"] for c in corpus])
    t_emb = time.perf_counter()
    corpus_vecs = await aembed_texts([c["text"] for c in corpus])
    emb_ms = round((time.perf_counter() - t_emb) * 1000, 2)

    # Evaluation queries with graded relevance (keywords mapped to relevance 2 for exact target, 1 for partial)
    eval_queries = [
        {"q": "烟酰胺和果酸水杨酸叠涂为什么会潮红，怎么规避？", "gold_must": ["低pH", "烟酸", "早晚"], "partial": ["烟酰胺"]},
        {"q": "视黄醇能和过氧化苯甲酰BPO同一天晚上一起涂吗？", "gold_must": ["氧化", "降解", "严禁"], "partial": ["视黄醇"]},
        {"q": "原型VC和蓝铜胜肽为什么不能同时用？", "gold_must": ["螯合", "铜离子", "早C晚肽"], "partial": ["VC"]},
        {"q": "皮肤屏障修复的仿生脂质黄金摩尔比是多少？", "gold_must": ["3:1:1", "Ceramide", "Cholesterol"], "partial": ["Ceramide"]},
        {"q": "玫瑰痤疮爆发期应该用什么，避开什么？", "gold_must": ["Rosacea", "Azelaic", "denatured alcohol"], "partial": ["Azelaic"]},
        {"q": "妊娠期抗老为什么禁用A醇和水杨酸，能用什么替代？", "gold_must": ["Pro-Xylane", "Peptides", "Retinol"], "partial": ["视黄醇"]},
        {"q": "敏感肌和术后泛红优先选哪种物理防晒剂？", "gold_must": ["Zinc Oxide", "Titanium Dioxide", "Sensitive"], "partial": ["SPF"]},
        {"q": "LHA辛酰水杨酸和普通水杨酸在穿透力和孕期禁忌上有啥区别？", "gold_must": ["LHA", "分子量更大", "妊娠期"], "partial": ["水杨酸"]},
    ]

    def _grade(doc_text: str, q_item: dict[str, Any]) -> int:
        low = doc_text.lower()
        if any(k.lower() in low for k in q_item["gold_must"]):
            hits = sum(1 for k in q_item["gold_must"] if k.lower() in low)
            return 2 if hits >= 2 else 1
        if any(k.lower() in low for k in q_item["partial"]):
            return 1
        return 0

    strategies = ("BM25_Only", "Vector_Only", "Hybrid_RRF", "Hybrid_RRF_Rerank")
    metrics_by_strategy: dict[str, dict[str, float]] = {}

    for strat in strategies:
        recall_hits = 0
        mrr_sum = 0.0
        ndcg_sum = 0.0
        t_strat = time.perf_counter()
        for q_item in eval_queries:
            q = q_item["q"]
            bm_scores = bm25.scores(q)
            bm_ranked = sorted(range(len(corpus)), key=lambda i: bm_scores[i], reverse=True)

            q_vec = (await aembed_texts([q]))[0]
            vec_scores = [_cosine(q_vec, v) for v in corpus_vecs]
            vec_ranked = sorted(range(len(corpus)), key=lambda i: vec_scores[i], reverse=True)

            if strat == "BM25_Only":
                ranked = bm_ranked[:3]
            elif strat == "Vector_Only":
                ranked = vec_ranked[:3]
            else:
                rrf: dict[int, float] = {}
                for rank, idx in enumerate(bm_ranked[:10], 1):
                    rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (60 + rank)
                for rank, idx in enumerate(vec_ranked[:10], 1):
                    rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (60 + rank)
                cand = [idx for idx, _ in sorted(rrf.items(), key=lambda x: x[1], reverse=True)[:8]]
                if strat == "Hybrid_RRF":
                    ranked = cand[:3]
                else:
                    rr_scores = await arerank_texts(q, [corpus[i]["text"] for i in cand])
                    ranked = [idx for idx, _ in sorted(zip(cand, rr_scores), key=lambda x: x[1], reverse=True)[:3]]

            rels = [_grade(corpus[i]["text"], q_item) for i in ranked]
            ideal = [_grade(c["text"], q_item) for c in corpus]
            if any(r >= 2 for r in rels):
                recall_hits += 1
            first_hit = next((idx for idx, r in enumerate(rels, 1) if r >= 2), 0)
            if first_hit > 0:
                mrr_sum += 1.0 / first_hit
            ndcg_sum += _ndcg_at_k(rels, ideal, 3)

        n = len(eval_queries)
        metrics_by_strategy[strat] = {
            "Recall@3": round(recall_hits / n, 3),
            "MRR@3": round(mrr_sum / n, 3),
            "NDCG@3": round(ndcg_sum / n, 3),
            "Avg_ms": round((time.perf_counter() - t_strat) * 1000 / n, 2),
        }

    # Write detailed report
    lines = [
        "# Mojing RAG 复杂文档解析与检索消融评测报告",
        "",
        f"- **语料规模**：真实解析 `.md / .docx / .pdf` 分块 + 混淆难例共 `{len(corpus)}` 条（Embedding 批量建库耗时 `{emb_ms}ms`，硅基流动云端 `bge-m3`）",
        "",
        "## 1. 复杂文件解析（Docling + Parent-Child 分块）",
        "",
        "| 格式 | 文件 | 解析耗时(ms) | Markdown长度 | 表格完整保留 | 分块数(size=360) |",
        "|---|---|---|---|---|---|",
    ]
    for s in parse_stats:
        lines.append(f"| {s['format']} | `{s['file']}` | {s['parse_ms']} | {s['md_chars']} | {'✅' if s['table_preserved'] else '❌'} | {s['chunks_360']} |")

    lines.extend([
        "",
        "## 2. 分段参数对比（`skincare_formulation_matrix.md`）",
        "",
        "| `child_chunk_size` | `overlap` | 总分块数 | 含完整表格分块数 |",
        "|---|---|---|---|",
    ])
    for cs in chunk_param_stats:
        lines.append(f"| {cs['child_chunk_size']} | {cs['overlap']} | {cs['total_chunks']} | {cs['table_chunks']} |")

    lines.extend([
        "",
        "## 3. 检索策略消融实验（含硬混淆难例，K=3）",
        "",
        "| 策略 | Recall@3 | MRR@3 | NDCG@3 | 单次平均耗时(ms) |",
        "|---|---|---|---|---|",
    ])
    for strat, m in metrics_by_strategy.items():
        lines.append(f"| `{strat}` | {m['Recall@3']:.3f} | {m['MRR@3']:.3f} | {m['NDCG@3']:.3f} | {m['Avg_ms']} |")

    _REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"parse": parse_stats, "chunk_params": chunk_param_stats, "ablation": metrics_by_strategy}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
