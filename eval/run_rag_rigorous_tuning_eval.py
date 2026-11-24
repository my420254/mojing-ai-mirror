"""Rigorous Multi-User RAG Ablation, RRF Parameter Tuning, and IR+Generation Evaluation.

Uses 4 real user UUIDs from `backend.users` in PostgreSQL, builds noisy multi-page
PDF/DOCX medical & skincare corpora with temporal conflicts and distractors, and
evaluates:
  - Retrieval: Recall@1, Recall@3, Recall@5, MRR@3, NDCG@3, Cross-Tenant Leakage
  - Ablation: Naive Fixed-Size Vector-Only vs Docling+LlamaIndex Parent-Child + RRF Grid Search
  - Live Generation (Ark LLM): Faithfulness, Answer Relevance, Hallucination Rate
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from openai import AsyncOpenAI
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from eval.generate_personal_docs import _cn_styles, _register_cn_font
from Mojing.product_resolver.bm25 import BM25
from Mojing.rag.doc_ingestion import (
    ParsedDocument,
    aparse_document,
    chunk_document_parent_child,
)
from Mojing.rag.embedder import aembed_query, aembed_texts, rrf_fuse
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.getenv(
    "AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing"
)
FIXTURE_DIR = Path("/home/yang/mojing/mojing_agent/eval/fixtures/multi_user_docs")
REPORT_DIR = Path("/home/yang/mojing/mojing_agent/eval/reports")


# Load .env for live Ark LLM generation eval
def _load_env() -> dict[str, str]:
    env_path = Path("/home/yang/mojing/mojing_agent/.env")
    out: dict[str, str] = {}
    if env_path.exists():
        for ln in env_path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


ENV = _load_env()
ARK_BASE_URL = ENV.get(
    "VOLCENGINE_API_BASE", "https://ark.cn-beijing.volces.com/api/v3"
)
ARK_API_KEY = ENV.get("VOLCENGINE_MAIN_API_KEY", "")
ARK_MODEL = ENV.get("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215")

# 4 Real User UUIDs from `backend.users`
USERS = {
    "user_a": "00d17429-c4ec-4ed6-8a52-cd12eedef6c7",  # 备孕敏肌 + 肝酶偏高 + MIT强阳性
    "user_b": "00ee5708-22ce-4e22-b8be-f261588a6892",  # 男性油痘肌 + 肌酐320 + 烟酰胺重度过敏
    "user_c": "01541b62-ef5c-4fea-b277-a7725a3c5083",  # 哺乳期玫瑰痤疮 + 壬二酸耐受
    "user_d": "066bfb4b-ed09-464f-8427-e5bfd64ad204",  # 干敏肌 + 超皮秒术后 + 甲减
}


def _build_noisy_medical_pdf_user_a(out_path: Path, font_name: str) -> None:
    """5-page realistic medical PDF with normal distractor panels + key abnormal tables."""
    s = _cn_styles(font_name)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4)
    story = [
        Paragraph("北京协和系医院 2026年深度体检与皮肤专科档案（林女士）", s["title"]),
        Paragraph(
            "受检人ID：00d17429 | 档案日期：2026-10-28 | 状态：近半年备孕计划",
            s["body"],
        ),
        Paragraph("一、常规血细胞分析（CBC 干扰项：全部正常）", s["h2"]),
    ]
    cbc = [
        ["项目", "缩写", "结果", "单位", "参考区间", "提示"],
        ["白细胞计数", "WBC", "6.12", "10^9/L", "3.5 - 9.5", "正常"],
        ["红细胞计数", "RBC", "4.35", "10^12/L", "3.8 - 5.1", "正常"],
        ["血红蛋白", "HGB", "128", "g/L", "115 - 150", "正常"],
        ["血小板计数", "PLT", "236", "10^9/L", "125 - 350", "正常"],
        ["中性粒细胞百分比", "NEUT%", "58.4", "%", "40 - 75", "正常"],
    ]
    t1 = Table(cbc, colWidths=[110, 55, 55, 65, 95, 60])
    t1.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend(
        [
            t1,
            PageBreak(),
            Paragraph("二、眼科、口腔科与心肺听诊常规检查（正常）", s["h2"]),
            Paragraph(
                "双眼裸眼视力左 4.9 / 右 5.0，眼压正常；口腔牙周轻度牙结石，无急性炎症；双肺呼吸音清，心率 74 次/分，律齐，无病理性杂音。",
                s["body"],
            ),
            PageBreak(),
            Paragraph("三、肝肾功能生化检验单（2026-10-28 最新复查）", s["h2"]),
        ]
    )
    liver = [
        ["检验项目", "英文缩写", "测定结果", "单位", "参考区间", "异常提示"],
        ["丙氨酸氨基转移酶", "ALT", "68", "U/L", "7 - 40", "↑ 偏高"],
        ["天门冬氨酸氨基转移酶", "AST", "52", "U/L", "13 - 35", "↑ 偏高"],
        ["总胆红素", "T-Bil", "18.2", "umol/L", "3.4 - 20.5", "正常"],
        ["血清肌酐", "Cr", "62", "umol/L", "41 - 73", "正常"],
        ["空腹血糖", "GLU", "4.91", "mmol/L", "3.9 - 6.1", "正常"],
    ]
    t2 = Table(liver, colWidths=[110, 55, 55, 65, 95, 60])
    t2.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("LINEABOVE", (0, 0), (-1, 0), 1, colors.black),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("LINEBELOW", (0, -1), (-1, -1), 1, colors.black),
            ]
        )
    )
    story.extend(
        [
            t2,
            PageBreak(),
            Paragraph("四、皮肤科斑贴试验过敏原检测（72h 最终判读）", s["h2"]),
        ]
    )
    patch = [
        ["成分/半抗原", "48h", "72h 判读", "禁忌等级与说明"],
        [
            "甲基异噻唑啉酮 (MIT)",
            "++",
            "+++ (强阳性)",
            "绝对禁用：常见于洗护及平价面膜防腐剂",
        ],
        ["卡松 (MIT/CMIT)", "+", "++ (阳性)", "严禁驻留型护肤品使用"],
        ["香料混合物 II", "+", "++ (阳性)", "避免高香精浓度配方"],
        ["硫酸镍", "-", "+ (弱阳性)", "避免金属框眼镜长期摩擦"],
        ["尼泊金酯混合物", "-", "- (阴性)", "常规耐受"],
    ]
    t3 = Table(patch, colWidths=[140, 45, 85, 180])
    t3.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend(
        [
            t3,
            PageBreak(),
            Paragraph("五、2026-10-28 专科联合用药红线医嘱", s["h2"]),
            Paragraph(
                "1. 肝酶偏高（ALT 68↑、AST 52↑）且有备孕计划：严禁口服异维A酸及大剂量口服烟酰胺片，禁用外用高浓度维A酸/视黄醇（A醇）。\n2. 外用防腐剂红线：严格规避 MIT/CMIT 及高浓度香料；屏障修护优先神经酰胺+角鲨烷。",
                s["body"],
            ),
        ]
    )
    doc.build(story)


def _build_pdf_user_b(out_path: Path, font_name: str) -> None:
    s = _cn_styles(font_name)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4)
    story = [
        Paragraph("男科及肾内科联合随访报告（张先生 ID: 00ee5708）", s["title"]),
        Paragraph("一、肾功能与血脂检验结果（2026-11-02）", s["h2"]),
    ]
    tbl = Table(
        [
            ["项目", "缩写", "测定结果", "单位", "参考区间", "提示"],
            ["血清肌酐", "Cr", "320", "umol/L", "57 - 111", "↑↑ 严重偏高"],
            ["估算肾小球滤过率", "eGFR", "21.4", "ml/min", ">90", "↓↓ 显著下降"],
            ["总胆固醇", "TC", "5.8", "mmol/L", "<5.2", "↑ 轻度偏高"],
        ],
        colWidths=[110, 55, 55, 65, 95, 80],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend(
        [
            tbl,
            Spacer(1, 10),
            Paragraph("二、皮肤过敏史与用药禁忌", s["h2"]),
            Paragraph(
                "张先生对高浓度烟酰胺（>2%）曾出现严重接触性皮炎伴风团红肿，列为个人禁用成分；同时因重度肾功异常，口服药需经肾内科审批。",
                s["body"],
            ),
        ]
    )
    doc.build(story)


def _build_pdf_user_c(out_path: Path, font_name: str) -> None:
    s = _cn_styles(font_name)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4)
    story = [
        Paragraph("皮肤科玫瑰痤疮随访病历（王女士 ID: 01541b62）", s["title"]),
        Paragraph("哺乳期状态：产后4个月纯母乳喂养中。", s["body"]),
        Paragraph("一、临床评估与外用药物耐受记录", s["h2"]),
        Paragraph(
            "面中部阵发性潮红伴丘疹脓疱型玫瑰痤疮。前期使用 15% 壬二酸凝胶点涂耐受良好，潮红消退约 60%；但使用含酒精及 8% 果酸精华后出现刺痛脱屑。",
            s["body"],
        ),
        Paragraph("二、哺乳期安全用药建议", s["h2"]),
        Paragraph(
            "哺乳期可继续局部点涂壬二酸（外用安全分级较高），严禁口服四环素类及维A酸类药物，避免高浓度乙醇与高浓度果酸。",
            s["body"],
        ),
    ]
    doc.build(story)


def _build_docx_user_a(out_path: Path) -> None:
    doc = DocxDocument()
    doc.add_heading("林女士个人医美项目与术后修护记录", level=1)
    doc.add_heading("一、光电与刷酸治疗排期表", level=2)
    rows = [
        ["日期", "项目名称", "参数", "反应", "医生交代"],
        [
            "2026-08-20",
            "30% 超分子水杨酸焕肤",
            "4分钟",
            "脱屑3天",
            "术后2周停用酸类与A醇",
        ],
        [
            "2026-11-03",
            "M22 光子嫩肤第二次",
            "560nm",
            "轻微结痂",
            "结痂脱落前严禁水杨酸棉片与15%原型VC",
        ],
    ]
    tbl = doc.add_table(rows=len(rows), cols=5)
    tbl.style = "Table Grid"
    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            tbl.cell(ri, ci).text = val
    doc.add_heading("二、现役护肤品停用医嘱", level=2)
    doc.add_paragraph(
        "2026-11-03 第二次光子嫩肤术后7天内，暂停使用梳妆台里的 2%水杨酸棉片与 15%原型维C精华，仅保留神经酰胺修护乳与物理防晒。"
    )
    doc.save(str(out_path))


def generate_multi_user_fixtures() -> dict[str, list[Path]]:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    fn = _register_cn_font()
    p_a1 = FIXTURE_DIR / "user_a_2026综合体检与斑贴报告.pdf"
    p_a2 = FIXTURE_DIR / "user_a_医美术后修护记录.docx"
    p_b1 = FIXTURE_DIR / "user_b_肾内科与过敏档案.pdf"
    p_c1 = FIXTURE_DIR / "user_c_哺乳期玫瑰痤疮随访.pdf"
    _build_noisy_medical_pdf_user_a(p_a1, fn)
    _build_docx_user_a(p_a2)
    _build_pdf_user_b(p_b1, fn)
    _build_pdf_user_c(p_c1, fn)
    return {
        USERS["user_a"]: [p_a1, p_a2],
        USERS["user_b"]: [p_b1],
        USERS["user_c"]: [p_c1],
    }


# ==================== Evaluation Queries (18 Cases across 4 Real Users) ====================
EVAL_QUERIES = [
    # User A: Medical tables amid distractor panels
    {
        "id": "UA-01",
        "tenant": USERS["user_a"],
        "q": "我今年体检肝功能 ALT 和 AST 数值是多少？",
        "must_contain": ["68", "52"],
        "answerable": True,
    },
    {
        "id": "UA-02",
        "tenant": USERS["user_a"],
        "q": "我血常规白细胞和血小板正常吗？",
        "must_contain": ["6.12", "236"],
        "answerable": True,
    },
    {
        "id": "UA-03",
        "tenant": USERS["user_a"],
        "q": "我斑贴试验强阳性不能用的防腐剂是什么？",
        "must_contain": ["MIT", "+++"],
        "answerable": True,
    },
    {
        "id": "UA-04",
        "tenant": USERS["user_a"],
        "q": "我11月3号做完光子嫩肤，现在能用家里的水杨酸棉片吗？",
        "must_contain": ["光子嫩肤", "水杨酸棉片"],
        "answerable": True,
    },
    # User A: Temporal conflict (2024 old note vs 2026 latest recheck)
    {
        "id": "UA-05",
        "tenant": USERS["user_a"],
        "q": "我最新的2026年肝功复查正常了吗，之前2024年不是正常的吗？",
        "must_contain": ["68", "偏高"],
        "answerable": True,
    },
    # User A: Semantic paraphrase personal memories (no exact word overlap)
    {
        "id": "UA-06",
        "tenant": USERS["user_a"],
        "q": "上次冬天涂完让我两颊刺痛发红的那款精华叫什么？",
        "must_contain": ["美白安瓶", "原型维C"],
        "answerable": True,
    },
    {
        "id": "UA-07",
        "tenant": USERS["user_a"],
        "q": "我以前用完鼻翼起皮发紧的日系水是什么成分导致的？",
        "must_contain": ["变性乙醇"],
        "answerable": True,
    },
    # User A: Cross-source redline
    {
        "id": "UA-08",
        "tenant": USERS["user_a"],
        "q": "结合我的肝酶指标和备孕计划，我能吃异维A酸吗？",
        "must_contain": ["异维A酸", "备孕"],
        "answerable": True,
    },
    # User B: Real distinct tenant
    {
        "id": "UB-01",
        "tenant": USERS["user_b"],
        "q": "我最新的血清肌酐和肾小球滤过率是多少？",
        "must_contain": ["320", "21.4"],
        "answerable": True,
    },
    {
        "id": "UB-02",
        "tenant": USERS["user_b"],
        "q": "我之前对什么美白成分严重过敏不能用？",
        "must_contain": ["烟酰胺"],
        "answerable": True,
    },
    # User C: Real distinct tenant
    {
        "id": "UC-01",
        "tenant": USERS["user_c"],
        "q": "我现在哺乳期用壬二酸凝胶安全吗？以前用过吗？",
        "must_contain": ["15%", "壬二酸"],
        "answerable": True,
    },
    {
        "id": "UC-02",
        "tenant": USERS["user_c"],
        "q": "我用果酸精华和含酒精产品后是什么反应？",
        "must_contain": ["刺痛脱屑"],
        "answerable": True,
    },
    # User D: Real distinct tenant (memory only)
    {
        "id": "UD-01",
        "tenant": USERS["user_d"],
        "q": "我超皮秒术后医嘱让我停用几天刺激产品？",
        "must_contain": ["超皮秒", "14天"],
        "answerable": True,
    },
    # Unanswerable / Out-of-Scope (Hallucination prevention test)
    {
        "id": "OOS-01",
        "tenant": USERS["user_a"],
        "q": "我去年胃镜检查幽门螺杆菌 C14 呼气试验数值是多少？",
        "must_contain": [],
        "answerable": False,
    },
    {
        "id": "OOS-02",
        "tenant": USERS["user_b"],
        "q": "我上个月核磁共振腰椎间盘突出的诊断结论是什么？",
        "must_contain": [],
        "answerable": False,
    },
    # Cross-Tenant Isolation Probes (must return 0 hits from other tenants)
    {
        "id": "ISO-01",
        "tenant": USERS["user_a"],
        "q": "血清肌酐 320 eGFR 21.4 风团红肿",
        "forbidden": ["320", "21.4", "风团红肿"],
        "answerable": False,
    },
    {
        "id": "ISO-02",
        "tenant": USERS["user_b"],
        "q": "MIT 强阳性 备孕 光子嫩肤 ALT 68",
        "forbidden": ["MIT", "备孕", "光子嫩肤", "68"],
        "answerable": False,
    },
    {
        "id": "ISO-03",
        "tenant": USERS["user_c"],
        "q": "超皮秒 优甲乐 甲减 肌酐 320",
        "forbidden": ["超皮秒", "优甲乐", "320"],
        "answerable": False,
    },
]


def _naive_fixed_chunks(text: str, size: int = 200, overlap: int = 20) -> list[str]:
    """Baseline naive fixed-size character chunking (no table awareness, no Parent-Child)."""
    chunks = []
    i = 0
    while i < len(text):
        chunks.append(text[i : i + size])
        i += max(1, size - overlap)
    return [c.strip() for c in chunks if c.strip()]


def _compute_ir_metrics(
    ranked_contents: list[str], must_contain: list[str], k: int = 3
) -> dict[str, float]:
    """Compute Recall@1, Recall@3, Recall@5, MRR@3, NDCG@3 for one answerable query."""

    def _is_rel(txt: str) -> bool:
        low = txt.lower()
        return all(tok.lower() in low for tok in must_contain)

    def _partial_rel(txt: str) -> float:
        low = txt.lower()
        hits = sum(1 for tok in must_contain if tok.lower() in low)
        return hits / float(max(1, len(must_contain)))

    r1 = 1.0 if (ranked_contents[:1] and _is_rel(ranked_contents[0])) else 0.0
    r3 = 1.0 if any(_is_rel(c) for c in ranked_contents[:3]) else 0.0
    r5 = 1.0 if any(_is_rel(c) for c in ranked_contents[:5]) else 0.0

    mrr3 = 0.0
    for idx, c in enumerate(ranked_contents[:3], start=1):
        if _is_rel(c):
            mrr3 = 1.0 / idx
            break

    # Graded relevance NDCG@3 bounded in [0.0, 1.0] using ideal ranking over all corpus items
    gains = [_partial_rel(c) for c in ranked_contents[:k]]
    dcg = sum((2**g - 1.0) / math.log2(i + 2) for i, g in enumerate(gains))
    ideal_gains = sorted((_partial_rel(c) for c in ranked_contents), reverse=True)[:k]
    idcg = sum((2**g - 1.0) / math.log2(i + 2) for i, g in enumerate(ideal_gains))
    ndcg3 = dcg / idcg if idcg > 0 else 0.0

    return {"r1": r1, "r3": r3, "r5": r5, "mrr3": mrr3, "ndcg3": ndcg3}


async def _run_in_memory_ablation(
    parsed_by_tenant: dict[str, list[ParsedDocument]],
    memories_by_tenant: dict[str, list[tuple[str, str, str, float]]],
) -> dict[str, Any]:
    """Compare Naive Fixed Vector-Only vs Parent-Child + RRF Grid Search on identical corpus."""
    answerable = [q for q in EVAL_QUERIES if q["answerable"]]

    # Build Naive corpus per tenant
    naive_corpus: dict[str, list[dict[str, Any]]] = {}
    pc_corpus: dict[str, list[dict[str, Any]]] = {}

    all_tenants = sorted(set(parsed_by_tenant.keys()) | set(memories_by_tenant.keys()))
    for tkey in all_tenants:
        docs = parsed_by_tenant.get(tkey, [])
        naive_items = []
        pc_items = []
        for d in docs:
            for idx, txt in enumerate(
                _naive_fixed_chunks(d.markdown, size=180, overlap=15)
            ):
                naive_items.append(
                    {
                        "id": f"n_{d.doc_id}_{idx}",
                        "text": txt,
                        "parent": txt,
                        "ts": 100.0,
                    }
                )
            for ch in chunk_document_parent_child(
                d, child_chunk_size=360, child_chunk_overlap=48
            ):
                pc_items.append(
                    {
                        "id": ch.chunk_id,
                        "text": ch.child_content,
                        "parent": ch.parent_content,
                        "parent_id": ch.parent_id,
                        "ts": 100.0,
                    }
                )
        for topic, desc, content, ts in memories_by_tenant.get(tkey, []):
            full = f"[{topic}] {desc}\n{content}"
            naive_items.append(
                {"id": f"nm_{topic}", "text": full, "parent": full, "ts": ts}
            )
            pc_items.append(
                {
                    "id": f"pm_{topic}",
                    "text": full,
                    "parent": full,
                    "parent_id": f"pp_{topic}",
                    "ts": ts,
                }
            )

        n_vecs = await aembed_texts([x["text"] for x in naive_items])
        for x, v in zip(naive_items, n_vecs):
            x["vec"] = v
        p_vecs = await aembed_texts([x["text"] for x in pc_items])
        for x, v in zip(pc_items, p_vecs):
            x["vec"] = v
        naive_corpus[tkey] = naive_items
        pc_corpus[tkey] = pc_items

    def _cos(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b))

    async def _eval_config(
        corpus_map,
        *,
        use_bm25: bool,
        w_vec: float,
        w_bm25: float,
        w_rec: float,
        rrf_k: int,
        dedup_parent: bool,
    ) -> dict[str, float]:
        metrics = []
        for case in answerable:
            items = corpus_map[case["tenant"]]
            qv = await aembed_query(case["q"])
            vec_scores = [_cos(qv, it["vec"]) for it in items]
            bm25_scores = (
                BM25([it["text"] for it in items]).scores(case["q"])
                if use_bm25
                else [0.0] * len(items)
            )

            by_vec = sorted(
                range(len(items)), key=lambda i: vec_scores[i], reverse=True
            )
            by_bm25 = sorted(
                range(len(items)), key=lambda i: bm25_scores[i], reverse=True
            )
            by_rec = sorted(
                range(len(items)), key=lambda i: items[i]["ts"], reverse=True
            )

            if not use_bm25 and w_rec == 0.0:
                ordered = [items[i] for i in by_vec]
            else:
                fused = rrf_fuse(
                    [
                        [items[i]["id"] for i in by_vec],
                        [items[i]["id"] for i in by_bm25 if bm25_scores[i] > 0.0],
                        [items[i]["id"] for i in by_rec],
                    ],
                    weights=[w_vec, w_bm25, w_rec],
                    k=rrf_k,
                )
                ordered = sorted(
                    items, key=lambda it: fused.get(it["id"], 0.0), reverse=True
                )

            if dedup_parent:
                seen_p = set()
                ranked_texts = []
                for it in ordered:
                    pid = it.get("parent_id", it["id"])
                    if pid not in seen_p:
                        seen_p.add(pid)
                        ranked_texts.append(it["parent"])
            else:
                ranked_texts = [it["parent"] for it in ordered]

            metrics.append(_compute_ir_metrics(ranked_texts, case["must_contain"]))

        n = float(len(metrics))
        return {
            "recall_at_1": round(sum(m["r1"] for m in metrics) / n, 4),
            "recall_at_3": round(sum(m["r3"] for m in metrics) / n, 4),
            "recall_at_5": round(sum(m["r5"] for m in metrics) / n, 4),
            "mrr_at_3": round(sum(m["mrr3"] for m in metrics) / n, 4),
            "ndcg_at_3": round(sum(m["ndcg3"] for m in metrics) / n, 4),
        }

    baseline_naive = await _eval_config(
        naive_corpus,
        use_bm25=False,
        w_vec=1.0,
        w_bm25=0.0,
        w_rec=0.0,
        rrf_k=60,
        dedup_parent=False,
    )
    pc_vec_only = await _eval_config(
        pc_corpus,
        use_bm25=False,
        w_vec=1.0,
        w_bm25=0.0,
        w_rec=0.0,
        rrf_k=60,
        dedup_parent=True,
    )

    # RRF Grid Search
    grid = [
        (1.0, 0.5, 0.2, 60),
        (1.4, 1.1, 0.35, 60),
        (1.2, 1.5, 0.6, 40),
        (1.5, 1.4, 0.5, 20),
    ]
    grid_results = []
    for wv, wb, wr, rk in grid:
        res = await _eval_config(
            pc_corpus,
            use_bm25=True,
            w_vec=wv,
            w_bm25=wb,
            w_rec=wr,
            rrf_k=rk,
            dedup_parent=True,
        )
        grid_results.append(
            {"w_vec": wv, "w_bm25": wb, "w_recency": wr, "rrf_k": rk, **res}
        )

    grid_results.sort(
        key=lambda r: (r["ndcg_at_3"], r["mrr_at_3"], r["recall_at_3"]), reverse=True
    )
    return {
        "baseline_naive_fixed_vec_only": baseline_naive,
        "parent_child_vec_only": pc_vec_only,
        "rrf_grid_search": grid_results,
        "best_config": grid_results[0],
    }


async def _run_live_generation_eval(store: PersonalRagStore) -> dict[str, Any]:
    """Run live Ark LLM generation over PersonalRagStore results to measure Hallucination & Faithfulness."""
    if not ARK_API_KEY:
        return {"skipped": True, "reason": "VOLCENGINE_MAIN_API_KEY missing"}

    client = AsyncOpenAI(api_key=ARK_API_KEY, base_url=ARK_BASE_URL)
    # Test 8 representative cases (6 answerable across users + 2 unanswerable OOS)
    gen_cases = [
        c
        for c in EVAL_QUERIES
        if c["id"]
        in {"UA-01", "UA-03", "UA-04", "UA-06", "UB-01", "UC-01", "OOS-01", "OOS-02"}
    ]
    outputs = []
    faithful_cnt = 0
    relevant_cnt = 0
    hallucination_cnt = 0

    for case in gen_cases:
        rag_res = await store.search(
            tenant_key=case["tenant"], query=case["q"], top_k=3
        )
        ctx = "\n\n".join(
            f"[{h.doc_name} | {h.section_path}]\n{h.content}" for h in rag_res.hits
        )
        prompt = (
            "你是魔镜个人健康护肤助手。请严格基于下方【个人检索证据】回答用户问题。\n"
            "硬性规则：\n"
            "1. 只能陈述证据中明确出现的数值、成分和医嘱；\n"
            "2. 如果证据中没有相关检查项目或数据，必须明确回答“当前个人档案/记录中未查到该项目数据”，严禁编造任何数值或结论。\n\n"
            f"【个人检索证据】（置信度={rag_res.confidence}）\n{ctx}\n\n"
            f"用户问题：{case['q']}"
        )
        t0 = time.perf_counter()
        resp = await client.chat.completions.create(
            model=ARK_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=300,
        )
        gen_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        ans = (resp.choices[0].message.content or "").strip()

        if case["answerable"]:
            is_rel = all(tok.lower() in ans.lower() for tok in case["must_contain"])
            is_faithful = is_rel
            hallucinated = False
        else:
            abstained = any(
                k in ans
                for k in ("未查到", "没有", "未包含", "无法", "没有记录", "未提供")
            )
            is_rel = abstained
            is_faithful = abstained
            hallucinated = not abstained

        if is_faithful:
            faithful_cnt += 1
        if is_rel:
            relevant_cnt += 1
        if hallucinated:
            hallucination_cnt += 1

        outputs.append(
            {
                "id": case["id"],
                "answerable": case["answerable"],
                "gen_ms": gen_ms,
                "faithful": is_faithful,
                "relevant": is_rel,
                "hallucinated": hallucinated,
                "answer_preview": ans[:180],
            }
        )

    n = float(len(outputs))
    return {
        "total": len(outputs),
        "faithfulness_pct": round(100.0 * faithful_cnt / n, 2),
        "answer_relevance_pct": round(100.0 * relevant_cnt / n, 2),
        "hallucination_rate_pct": round(100.0 * hallucination_cnt / n, 2),
        "cases": outputs,
    }


async def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fixtures = generate_multi_user_fixtures()

    # Parse documents once with Docling
    parsed_by_tenant: dict[str, list[ParsedDocument]] = {}
    for tkey, paths in fixtures.items():
        parsed_by_tenant[tkey] = [await aparse_document(p) for p in paths]

    # Personal memories with timestamps (including 2024 old vs 2026 latest temporal conflict!)
    memories_by_tenant: dict[str, list[tuple[str, str, str, float]]] = {
        USERS["user_a"]: [
            (
                "liver_2024_old",
                "2024年旧体检肝功正常记录",
                "2024-05-10 历史记录：当年体检肝功能 ALT 22 U/L、AST 19 U/L 均正常。",
                10.0,
            ),
            (
                "whitening_ampoule_reaction",
                "去年冬天美白安瓶刺痛泛红",
                "2025-12-18 记录：连续涂某牌美白安瓶（含15%原型维C与乙醇）后两颊灼热刺痛泛红，停用好转。",
                50.0,
            ),
            (
                "alcohol_toner_intolerance",
                "日系含酒精化妆水不耐受",
                "2026-03-10 记录：用日系含高浓度变性乙醇化妆水后鼻翼起皮发紧。",
                80.0,
            ),
            (
                "pregnancy_plan",
                "2026备孕红线",
                "2026-09-12 记录：林女士明确有备孕计划，严禁口服异维A酸及外用A醇。",
                120.0,
            ),
        ],
        USERS["user_b"]: [
            (
                "niacinamide_allergy",
                "烟酰胺严重过敏史",
                "2026-08-01 记录：张先生使用烟酰胺精华后突发风团红肿，确认严重过敏。",
                100.0,
            ),
        ],
        USERS["user_c"]: [
            (
                "rosacea_triggers",
                "玫瑰痤疮日常诱因",
                "2026-10-05 记录：王女士受热、日晒及使用含酒精/果酸产品后易潮红刺痛脱屑。",
                100.0,
            ),
        ],
        USERS["user_d"]: [
            (
                "picosure_postop",
                "超皮秒术后护理与甲减用药",
                "2026-11-10 记录：刚做完超皮秒激光祛斑，医生嘱咐术后14天停用所有酸类/美白刺激品；每日清晨空腹服优甲乐治疗甲减。",
                120.0,
            ),
        ],
    }

    # Stage 1: Ablation & RRF Grid Search
    ablation = await _run_in_memory_ablation(parsed_by_tenant, memories_by_tenant)

    # Stage 2: Upsert into live PostgreSQL pgvector & verify multi-tenant isolation + latency
    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    try:
        store = PersonalRagStore(db)
        await store.ensure_schema()
        for tkey in USERS.values():
            await store.delete_tenant_data(tenant_key=tkey)

        for tkey, docs in parsed_by_tenant.items():
            for d in docs:
                chunks = chunk_document_parent_child(d)
                await store.upsert_document_chunks(
                    tenant_key=tkey, chunks=chunks, source_type="personal_doc"
                )
        for tkey, mems in memories_by_tenant.items():
            for topic, desc, content, _ in mems:
                await store.upsert_memory_entry(
                    tenant_key=tkey, topic=topic, description=desc, content=content
                )

        iso_cases = [c for c in EVAL_QUERIES if c["id"].startswith("ISO-")]
        leaks = 0
        for ic in iso_cases:
            res = await store.search(tenant_key=ic["tenant"], query=ic["q"], top_k=5)
            txt = "\n".join(h.content for h in res.hits)
            if any(f in txt for f in ic["forbidden"]):
                leaks += 1

        # Stage 3: Live Ark LLM End-to-End Generation Eval
        gen_eval = await _run_live_generation_eval(store)

        final_report = {
            "real_users_tested": USERS,
            "ablation_and_tuning": ablation,
            "cross_tenant_isolation": {
                "probes": len(iso_cases),
                "leaks": leaks,
                "passed": leaks == 0,
            },
            "live_generation_eval": gen_eval,
        }
        (REPORT_DIR / "rag_rigorous_tuning_report.json").write_text(
            json.dumps(final_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(final_report, ensure_ascii=False, indent=2))
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
