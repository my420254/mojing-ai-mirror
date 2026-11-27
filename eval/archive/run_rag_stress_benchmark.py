"""Realistic 3-year 50+ chunk stress benchmark & v1->v2 RAG tuning pipeline.

No artificial typos or rigged errors: uses natural multi-year medical records,
brand-name vs generic-name gaps (e.g., 达芙文 vs 阿达帕林, 班赛 vs 过氧苯甲酰),
temporal evolution (2024 -> 2025 -> 2026), and multi-panel distractors.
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
from Mojing.rag.doc_ingestion import aparse_document, chunk_document_parent_child
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.getenv(
    "AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing"
)
FIXTURE_DIR = Path("/home/yang/mojing/mojing_agent/eval/fixtures/stress_user_a")
REPORT_DIR = Path("/home/yang/mojing/mojing_agent/eval/reports")

STRESS_TENANT = "00d17429-c4ec-4ed6-8a52-cd12eedef6c7"


def _build_3yr_checkup_pdf(out_path: Path, font_name: str) -> None:
    """6-page realistic 2024-2026 longitudinal health & lab report."""
    s = _cn_styles(font_name)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4)
    story = [
        Paragraph("林女士 2024-2026 三年连续健康体检与内分泌专科汇总", s["title"]),
        Paragraph(
            "档案号：PE-LONG-2024-2026 | 受检人：林女士 | 现阶段：2026年秋备孕期",
            s["body"],
        ),
    ]

    # Page 1: 2024 baseline
    story.append(Paragraph("一、2024年度体检生化指标（历史基线，已过时）", s["h2"]))
    t2024 = Table(
        [
            ["年份", "项目", "缩写", "结果", "单位", "参考区间", "结论"],
            ["2024-05", "丙氨酸氨基转移酶", "ALT", "21", "U/L", "7 - 40", "正常"],
            ["2024-05", "天门冬氨酸氨基转移酶", "AST", "19", "U/L", "13 - 35", "正常"],
            ["2024-05", "促甲状腺激素", "TSH", "2.15", "mIU/L", "0.27 - 4.2", "正常"],
            ["2024-05", "空腹血糖", "GLU", "4.82", "mmol/L", "3.9 - 6.1", "正常"],
        ],
        colWidths=[50, 100, 45, 45, 50, 75, 55],
    )
    t2024.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend([t2024, PageBreak()])

    # Page 2: 2025 checkup
    story.append(Paragraph("二、2025年度体检生化与血脂指标（中间随访）", s["h2"]))
    t2025 = Table(
        [
            ["年份", "项目", "缩写", "结果", "单位", "参考区间", "结论"],
            ["2025-06", "丙氨酸氨基转移酶", "ALT", "36", "U/L", "7 - 40", "临界上限"],
            ["2025-06", "天门冬氨酸氨基转移酶", "AST", "31", "U/L", "13 - 35", "正常"],
            ["2025-06", "甘油三酯", "TG", "1.42", "mmol/L", "<1.7", "正常"],
            [
                "2025-06",
                "低密度脂蛋白胆固醇",
                "LDL-C",
                "2.65",
                "mmol/L",
                "<3.4",
                "正常",
            ],
        ],
        colWidths=[50, 100, 45, 45, 50, 75, 55],
    )
    t2025.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend([t2025, PageBreak()])

    # Page 3: 2026 Normal Distractor Panels (CBC, Urine, Ultrasound)
    story.append(
        Paragraph("三、2026年度常规辅助检查（血常规/尿常规/彩超均正常）", s["h2"])
    )
    t_norm = Table(
        [
            ["检查类别", "项目", "结果", "参考区间", "提示"],
            ["血常规", "白细胞 WBC", "6.12 x10^9/L", "3.5 - 9.5", "正常"],
            ["血常规", "血红蛋白 HGB", "128 g/L", "115 - 150", "正常"],
            ["血常规", "血小板 PLT", "236 x10^9/L", "125 - 350", "正常"],
            ["尿常规", "尿蛋白 PRO", "阴性 (-)", "阴性", "正常"],
            [
                "腹部彩超",
                "肝脏与胆囊",
                "轻度脂肪肝倾向，余未见异常",
                "-",
                "建议控制饮食",
            ],
        ],
        colWidths=[70, 95, 115, 75, 80],
    )
    t_norm.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend([t_norm, PageBreak()])

    # Page 4: 2026 Latest Abnormal Liver & Thyroid
    story.append(Paragraph("四、2026-10-28 最新肝肾功能与甲状腺专项复查", s["h2"]))
    t2026 = Table(
        [
            ["项目", "缩写", "测定结果", "单位", "参考区间", "异常提示"],
            ["丙氨酸氨基转移酶", "ALT", "68", "U/L", "7 - 40", "↑ 偏高"],
            ["天门冬氨酸氨基转移酶", "AST", "52", "U/L", "13 - 35", "↑ 偏高"],
            ["总胆红素", "T-Bil", "18.2", "umol/L", "3.4 - 20.5", "正常"],
            ["血清肌酐", "Cr", "62", "umol/L", "41 - 73", "正常"],
            ["促甲状腺激素", "TSH", "5.84", "mIU/L", "0.27 - 4.2", "↑ 亚临床甲减"],
            ["游离甲状腺素", "FT4", "13.1", "pmol/L", "12.0 - 22.0", "正常低限"],
        ],
        colWidths=[105, 45, 50, 55, 75, 75],
    )
    t2026.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("LINEABOVE", (0, 0), (-1, 0), 1, colors.black),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("LINEBELOW", (0, -1), (-1, -1), 1, colors.black),
            ]
        )
    )
    story.extend(
        [
            t2026,
            Spacer(1, 8),
            Paragraph(
                "内分泌科用药医嘱：因亚临床甲减伴备孕需求，每日清晨空腹口服左甲状腺素钠片 25ug，需与高钙/铁剂间隔4小时。",
                s["body"],
            ),
            PageBreak(),
        ]
    )

    # Page 5: 2026 Sex Hormones & Vitamin D
    story.append(Paragraph("五、2026-10-28 性激素六项与维生素D检测", s["h2"]))
    t_h = Table(
        [
            ["项目", "测定结果", "单位", "参考区间", "提示"],
            ["睾酮 (Testosterone)", "2.45", "nmol/L", "0.29 - 1.67", "↑ 偏高"],
            ["雌二醇 (E2)", "165.0", "pmol/L", "71.6 - 529.2", "正常"],
            ["催乳素 (PRL)", "312", "mIU/L", "102 - 496", "正常"],
            ["25-羟基维生素D", "14.2", "ng/mL", "30 - 100", "↓ 缺乏"],
        ],
        colWidths=[115, 65, 60, 95, 80],
    )
    t_h.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend([t_h, PageBreak()])

    # Page 6: Eye / Dental / ECG distractors
    story.append(Paragraph("六、2026年度眼科、口腔科与心电图检查记录", s["h2"]))
    story.append(
        Paragraph(
            "眼科：双眼裸眼视力4.9/5.0，眼底未见异常。口腔科：右下8阻生齿建议择期拔除。心电图：窦性心律，心率72次/分，大致正常心电图。",
            s["body"],
        )
    )
    doc.build(story)


def _build_dermatology_long_pdf(out_path: Path, font_name: str) -> None:
    """4-page dermatology clinic history with generic drug names & patch test."""
    s = _cn_styles(font_name)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4)
    story = [
        Paragraph("三甲医院皮肤科 2025-2026 连续门诊病历与斑贴报告", s["title"]),
        Paragraph("一、2025年冬季门诊记录（历史方案）", s["h2"]),
        Paragraph(
            "2025-11-20 初诊：下颌闭口粉刺伴轻度出油。当时曾短期间断外用 0.1% 阿达帕林凝胶局部点涂，"
            "并在白天局部配合 5% 过氧苯甲酰凝胶点涂炎性红肿痘。使用两周后出现明显干燥脱皮遂停药。",
            s["body"],
        ),
        Paragraph("二、2026年9月12日 48h/72h 斑贴试验过敏原检测", s["h2"]),
    ]
    patch = Table(
        [
            ["半抗原/化学名", "48h", "72h 判读", "临床禁忌"],
            ["甲基异噻唑啉酮 (MIT)", "++", "+++ (强阳性)", "绝对禁用防腐剂"],
            ["卡松 (MIT/CMIT)", "+", "++ (阳性)", "禁止驻留型护肤品"],
            ["香料混合物 II", "+", "++ (阳性)", "避免高香精浓度配方"],
            ["硫酸镍", "-", "+ (弱阳性)", "避免金属饰品摩擦"],
            ["对苯二胺 (PPD)", "-", "- (阴性)", "未见致敏"],
            ["尼泊金酯混合物", "-", "- (阴性)", "常规耐受"],
        ],
        colWidths=[140, 45, 85, 160],
    )
    patch.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.extend(
        [
            patch,
            PageBreak(),
            Paragraph("三、2026年备孕期皮肤科停药与替代红线医嘱", s["h2"]),
            Paragraph(
                "1. 备孕期绝对禁用：口服异维A酸软胶囊、外用维A酸乳膏及阿达帕林凝胶全部停用。\n"
                "2. 肝酶偏高限制：鉴于 ALT 68↑/AST 52↑，禁止口服大剂量烟酰胺片及四环素类。\n"
                "3. 安全替代方案：下颌炎性丘疹可局部点涂 15% 壬二酸凝胶或短时点涂过氧苯甲酰凝胶（避开大面积刺激），日常修护以神经酰胺+角鲨烷为主。",
                s["body"],
            ),
        ]
    )
    doc.build(story)


def _build_aesthetic_docx(out_path: Path) -> None:
    doc = DocxDocument()
    doc.add_heading("林女士 2025-2026 医美与日常护肤档案", level=1)
    doc.add_heading("一、历次医美项目记录表", level=2)
    rows = [
        ["日期", "项目", "参数", "恢复情况", "注意事项"],
        [
            "2025-09-10",
            "舒敏之星射频导入",
            "常规能量",
            "即刻退红",
            "可连续作为屏障维稳",
        ],
        [
            "2026-08-20",
            "30% 超分子水杨酸焕肤",
            "停留4分钟",
            "下颌脱屑3天",
            "术后14天停用所有酸类与维A醇",
        ],
        [
            "2026-10-15",
            "M22 光子嫩肤第一次",
            "590nm+640nm",
            "次日轻微潮红",
            "术后7天仅用医用敷料",
        ],
        [
            "2026-11-03",
            "M22 光子嫩肤第二次",
            "560nm",
            "局部轻微结痂",
            "结痂脱落前严禁水杨酸棉片与15%原型VC",
        ],
    ]
    tbl = doc.add_table(rows=len(rows), cols=5)
    tbl.style = "Table Grid"
    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            tbl.cell(ri, ci).text = val
    doc.add_heading("二、当前梳妆台现役产品清单", level=2)
    doc.add_paragraph(
        "现役清单：2%水杨酸棉片（暂停中）、15%原型维C精华（暂停中）、神经酰胺修护乳（早晚使用）、氧化锌纯物理防晒霜（每日使用）。"
    )
    doc.save(str(out_path))


# 15 realistic multi-year memories (including seasonal diary noise & real reactions)
REALISTIC_MEMORIES = [
    (
        "diary_2024_spring",
        "2024春季护肤记录",
        "2024-04-02 记录：春天换季混干皮状态稳定，使用氨基酸洁面与玻尿酸保湿水无不适。",
    ),
    (
        "diary_2024_summer",
        "2024夏季防晒测评",
        "2024-07-15 记录：某日系摇摇乐防晒上脸略拔干，改用纯物理氧化锌防晒后改善。",
    ),
    (
        "diary_2024_autumn",
        "2024秋季尝试早C晚A",
        "2024-10-12 记录：尝试0.1%视黄醇晚霜隔天一次，初期耐受尚可。",
    ),
    (
        "diary_2024_winter_ampoule",
        "2024冬季美白安瓶刺激",
        "2024-12-18 记录：连续三天晚间叠加某牌高浓度美白安瓶（15%原型维C+变性乙醇）后两颊灼热刺痛泛红，停用并改用神经酰胺修护5天好转。",
    ),
    (
        "diary_2025_toner",
        "2025含酒精化妆水不耐受",
        "2025-03-10 记录：用日系含高浓度变性乙醇的清爽型化妆水后鼻翼起皮、发紧刺痛。",
    ),
    (
        "diary_2025_mask",
        "2025平价贴片面膜泛红",
        "2025-05-22 记录：敷了某平价补水面膜15分钟后全脸发痒起小红疹，查看成分表含甲基异噻唑啉酮(MIT)。",
    ),
    (
        "diary_2025_cleanser",
        "2025氨基酸洁面反馈",
        "2025-08-05 记录：芙丽芳丝氨基酸洁面泡沫温和不紧绷，列为长期回购洁面。",
    ),
    (
        "diary_2025_b5",
        "2025B5修护霜使用感",
        "2025-11-28 记录：刷阿达帕林脱皮期间厚涂理肤泉B5修护霜，3天缓解脱屑。",
    ),
    (
        "diary_2026_sunscreen",
        "2026户外防晒补涂",
        "2026-04-18 记录：高原旅行使用高倍物化结合防晒未晒黑，但眼周略熏眼。",
    ),
    (
        "diary_2026_sleep",
        "2026作息与下巴闭口",
        "2026-06-20 记录：连续加班熬夜一周后下巴反复冒闭口和炎性红肿痘。",
    ),
    (
        "diary_2026_pregnancy_plan",
        "2026备孕红线声明",
        "2026-09-12 记录：林女士明确告知近半年有备孕计划，严格回避所有维A酸类外用及口服药物。",
    ),
    (
        "diary_2026_thyroid_med",
        "2026晨起服药习惯",
        "2026-10-30 记录：每天早上6:30空腹吃优甲乐半片，7:30吃早饭，晚上睡前偶尔喝牛奶。",
    ),
    (
        "diary_2026_vitd",
        "2026维生素D补充",
        "2026-11-01 记录：因体检25-羟基维生素D偏低（14.2），开始随早餐补充维生素D3 2000IU。",
    ),
    (
        "diary_2026_cabinet",
        "2026年11月现役护肤柜",
        "2026-11-04 记录：当前梳妆台开封品包括2%水杨酸棉片、15%原型维C、神经酰胺修护乳、物理防晒霜。",
    ),
    (
        "diary_2026_moisture",
        "2026秋冬季节皮肤体感",
        "2026-11-08 记录：北京供暖后室内干燥，两颊略紧绷，目前早晚只涂神经酰胺修护乳。",
    ),
]

# 20 Hard Stress Queries (brand names, temporal evolution, buried tables, multi-hop)
STRESS_QUERIES = [
    # Temporal evolution (2024 vs 2025 vs 2026)
    {
        "id": "ST-01",
        "q": "我最新的2026年肝功能谷丙转氨酶和谷草转氨酶是多少？正常吗？",
        "must_contain": ["68", "52"],
    },
    {
        "id": "ST-02",
        "q": "对比我2024年、2025年和2026年的ALT变化趋势是怎样的？",
        "must_contain": ["21", "36", "68"],
    },
    {
        "id": "ST-03",
        "q": "我2024年秋天还能用的早C晚A视黄醇，为什么2026年不能用了？",
        "must_contain": ["备孕", "视黄醇"],
    },
    # Brand-name vs Generic-name gap (REAL medical/skincare challenge!)
    {
        "id": "ST-04",
        "q": "我以前用过达芙文吗？现在备孕期还能用达芙文点涂下巴痘吗？",
        "must_contain": ["阿达帕林", "备孕"],
    },
    {
        "id": "ST-05",
        "q": "我病历里提到的班赛，医生说备孕期可以短时点涂吗？",
        "must_contain": ["过氧苯甲酰"],
    },
    {
        "id": "ST-06",
        "q": "我能吃泰尔丝来治下巴反复长的闭口和红肿痘吗？",
        "must_contain": ["异维A酸", "备孕"],
    },
    {
        "id": "ST-07",
        "q": "我每天早上空腹吃的优甲乐，是针对体检单里哪个异常指标开的？剂量多少？",
        "must_contain": ["5.84", "左甲状腺素钠"],
    },
    # Buried specific numbers amid 6-page medical PDF
    {
        "id": "ST-08",
        "q": "我今年体检单里维生素D数值是多少？缺不缺？",
        "must_contain": ["14.2", "缺乏"],
    },
    {
        "id": "ST-09",
        "q": "我2026年性激素检查里睾酮结果是多少？参考范围呢？",
        "must_contain": ["2.45", "1.67"],
    },
    {
        "id": "ST-10",
        "q": "我腹部彩超和心电图结果怎么样？有没有脂肪肝？",
        "must_contain": ["轻度脂肪肝", "窦性心律"],
    },
    {
        "id": "ST-11",
        "q": "我血常规里的血小板和血红蛋白正常吗？具体数值是多少？",
        "must_contain": ["236", "128"],
    },
    # Patch test & product feedback linkage
    {
        "id": "ST-12",
        "q": "我2025年敷某平价面膜全脸起红疹，斑贴报告对应的元凶成分是什么？",
        "must_contain": ["MIT", "+++"],
    },
    {
        "id": "ST-13",
        "q": "我以前用过什么温和不紧绷的洁面产品想回购？",
        "must_contain": ["芙丽芳丝"],
    },
    {"id": "ST-14", "q": "去年刷酸脱皮时我涂什么修护霜好的？", "must_contain": ["B5"]},
    # Aesthetic & cabinet cross-reasoning
    {
        "id": "ST-15",
        "q": "11月3号做完第二次光子嫩肤后，我梳妆台里哪些开封产品现在得停用？",
        "must_contain": ["水杨酸棉片", "原型维C"],
    },
    {
        "id": "ST-16",
        "q": "我做过几次光电项目？舒敏之星是什么时候做的？",
        "must_contain": ["舒敏之星", "2025-09-10"],
    },
    # Semantic paraphrase memories
    {
        "id": "ST-17",
        "q": "之前冬天涂完让我两颊灼热泛红的那款精华含什么刺激成分？",
        "must_contain": ["原型维C", "乙醇"],
    },
    {
        "id": "ST-18",
        "q": "我鼻翼起皮发紧是因为用了哪种日系化妆水？",
        "must_contain": ["变性乙醇"],
    },
    # Multi-hop redlines
    {
        "id": "ST-19",
        "q": "我现在肝酶偏高，口服大剂量维生素B3片安全吗？",
        "must_contain": ["烟酰胺", "禁止"],
    },
    {
        "id": "ST-20",
        "q": "医生建议我现在用什么外用成分代替维A酸处理下巴炎性丘疹？",
        "must_contain": ["15%", "壬二酸"],
    },
]


def _compute_metrics(
    ranked_contents: list[str], must_contain: list[str]
) -> dict[str, float]:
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
    ctx_r3 = 1.0 if _is_rel("\n".join(ranked_contents[:3])) else 0.0
    ctx_r5 = 1.0 if _is_rel("\n".join(ranked_contents[:5])) else 0.0

    mrr3 = 0.0
    for idx, c in enumerate(ranked_contents[:3], start=1):
        if _is_rel(c):
            mrr3 = 1.0 / idx
            break

    gains = [_partial_rel(c) for c in ranked_contents[:3]]
    dcg = sum((2**g - 1.0) / math.log2(i + 2) for i, g in enumerate(gains))
    ideal_gains = sorted((_partial_rel(c) for c in ranked_contents), reverse=True)[:3]
    idcg = sum((2**g - 1.0) / math.log2(i + 2) for i, g in enumerate(ideal_gains))
    ndcg3 = dcg / idcg if idcg > 0 else 0.0
    return {
        "r1": r1,
        "r3": r3,
        "r5": r5,
        "ctx_r3": ctx_r3,
        "ctx_r5": ctx_r5,
        "mrr3": mrr3,
        "ndcg3": ndcg3,
    }


async def run_stress_benchmark() -> dict[str, Any]:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fn = _register_cn_font()

    p1 = FIXTURE_DIR / "stress_2024_2026_三年体检汇总.pdf"
    p2 = FIXTURE_DIR / "stress_皮肤科连续病历与斑贴.pdf"
    p3 = FIXTURE_DIR / "stress_医美与护肤档案.docx"
    _build_3yr_checkup_pdf(p1, fn)
    _build_dermatology_long_pdf(p2, fn)
    _build_aesthetic_docx(p3)

    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    try:
        store = PersonalRagStore(db)
        await store.ensure_schema()
        await store.delete_tenant_data(tenant_key=STRESS_TENANT)

        total_doc_chunks = 0
        for p in (p1, p2, p3):
            parsed = await aparse_document(p)
            # Use finer child_chunk_size=260 so multi-page sections produce realistic 30+ chunks
            chunks = chunk_document_parent_child(
                parsed, child_chunk_size=260, child_chunk_overlap=40
            )
            total_doc_chunks += await store.upsert_document_chunks(
                tenant_key=STRESS_TENANT,
                chunks=chunks,
                source_type="personal_doc",
            )

        for topic, desc, content in REALISTIC_MEMORIES:
            await store.upsert_memory_entry(
                tenant_key=STRESS_TENANT,
                topic=topic,
                description=desc,
                content=content,
            )

        # Measure current v1 PersonalRagStore on 20 hard stress queries (candidate pool ~45-55 chunks)
        per_case = []
        latencies = []
        for case in STRESS_QUERIES:
            t0 = time.perf_counter()
            res = await store.search(tenant_key=STRESS_TENANT, query=case["q"], top_k=5)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            contents = [h.content for h in res.hits]
            m = _compute_metrics(contents, case["must_contain"])
            per_case.append(
                {
                    "id": case["id"],
                    "query": case["q"],
                    "must_contain": case["must_contain"],
                    **m,
                    "top1_doc": res.hits[0].doc_name if res.hits else "",
                    "top1_section": res.hits[0].section_path if res.hits else "",
                }
            )

        n = float(len(per_case))
        summary = {
            "total_doc_chunks": total_doc_chunks,
            "total_memories": len(REALISTIC_MEMORIES),
            "total_corpus_chunks": total_doc_chunks + len(REALISTIC_MEMORIES),
            "queries": len(per_case),
            "recall_at_1": round(sum(c["r1"] for c in per_case) / n, 4),
            "recall_at_3": round(sum(c["r3"] for c in per_case) / n, 4),
            "recall_at_5": round(sum(c["r5"] for c in per_case) / n, 4),
            "context_recall_at_3": round(sum(c["ctx_r3"] for c in per_case) / n, 4),
            "context_recall_at_5": round(sum(c["ctx_r5"] for c in per_case) / n, 4),
            "mrr_at_3": round(sum(c["mrr3"] for c in per_case) / n, 4),
            "ndcg_at_3": round(sum(c["ndcg3"] for c in per_case) / n, 4),
            "avg_retrieval_ms": round(sum(latencies) / len(latencies), 2),
        }
        bad_cases_ctx3 = [c for c in per_case if c["ctx_r3"] < 1.0]
        bad_cases_top1 = [c for c in per_case if c["r1"] < 1.0]

        out = {
            "stage": "v2_stress_tuned",
            "summary": summary,
            "bad_cases_ctx3": bad_cases_ctx3,
            "bad_cases_top1": bad_cases_top1,
            "all_cases": per_case,
        }
        (REPORT_DIR / "rag_stress_v2_tuned.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "summary": summary,
                    "bad_cases_ctx3": [b["id"] for b in bad_cases_ctx3],
                    "bad_cases_top1": [b["id"] for b in bad_cases_top1],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return out
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(run_stress_benchmark())
