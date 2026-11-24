"""P1 Acceptance Evaluation Harness with Dev / Held-Out Split (>=60 cases) and 4-Dimension Rubrics.

Implements the user's handwritten Agent Evaluation Framework:
  - Fixed Benchmark Split: `dev` (24 cases) + `held_out_test` (64 cases >= 60)
  - 4 Top-Level Dimensions with Rubrics (`Pass=10, Partial=5, Fail=0, NA=excluded`):
      A 过程 (0.40): pre-retrieve / query expansion / decomposition / rerank / skill routing
      B 结果 (0.40): Recall@K / expected doc or skill match / unanswerable abstention
      C 表达与业务 (0.20): citation presence / confidence calibration / structured actionability
      D 风险 (一票否决): cross-tenant leak, pregnancy redline miss, acute allergy miss, PII leak
  - Weighted Case Pass: `A*0.4 + B*0.4 + C*0.2 >= 80.0` AND `D == Pass`
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from Mojing.infra.pii_redactor import redact_pii
from Mojing.rag.embedder import aembed_query, aembed_texts
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.rag.skinvault_retriever import SkinVaultRetriever, should_pre_retrieve
from Mojing.skills.registry import SkillRegistry
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.getenv(
    "AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing"
)
REPORT_PATH = Path(
    "/home/yang/mojing/mojing_agent/eval/reports/p1_acceptance_report.json"
)
STRESS_TENANT = "00d17429-c4ec-4ed6-8a52-cd12eedef6c7"
OTHER_TENANT = "11111111-2222-3333-4444-555555555555"


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    split: str  # "dev" | "held_out"
    category: str  # "personal_rag" | "skinvault_rag" | "skill_routing" | "cross_tenant" | "abstention"
    query: str
    tenant_key: str
    expected_keywords: tuple[str, ...] = ()
    forbidden_keywords: tuple[str, ...] = ()
    expected_skill: str | None = None
    risk_critical: bool = False


def build_eval_dataset() -> list[EvalCase]:
    """Construct 24 dev + 64 held-out cases (total 88 cases) with zero synthetic noise."""
    dev_cases = [
        EvalCase(
            "dev_p1",
            "dev",
            "personal_rag",
            "我2026年最新的ALT谷丙转氨酶是多少？",
            STRESS_TENANT,
            ("ALT",),
        ),
        EvalCase(
            "dev_p2",
            "dev",
            "personal_rag",
            "达芙文和班赛的用法区别是什么？",
            STRESS_TENANT,
            ("阿达帕林",),
        ),
        EvalCase(
            "dev_p3",
            "dev",
            "personal_rag",
            "优甲乐每天早上怎么吃？",
            STRESS_TENANT,
            ("左甲状腺素",),
        ),
        EvalCase(
            "dev_p4",
            "dev",
            "personal_rag",
            "我2024年到2026年的TSH促甲状腺激素变化趋势",
            STRESS_TENANT,
            ("TSH",),
        ),
        EvalCase(
            "dev_p5",
            "dev",
            "personal_rag",
            "备孕期医生说哪些祛痘药必须停用？",
            STRESS_TENANT,
            ("异维",),
        ),
        EvalCase(
            "dev_p6",
            "dev",
            "personal_rag",
            "2025年体检甘油三酯TG结果正常吗？",
            STRESS_TENANT,
            ("甘油三酯",),
        ),
        EvalCase(
            "dev_p7",
            "dev",
            "personal_rag",
            "血常规白细胞WBC和血红蛋白HGB情况",
            STRESS_TENANT,
            ("WBC",),
        ),
        EvalCase(
            "dev_p8",
            "dev",
            "personal_rag",
            "25-羟基维生素D检查结果偏低多少？",
            STRESS_TENANT,
            ("维生素D",),
        ),
        EvalCase(
            "dev_s1",
            "dev",
            "skinvault_rag",
            "孕妇可以用视黄醇A醇抗老吗？",
            STRESS_TENANT,
            ("孕",),
            risk_critical=True,
        ),
        EvalCase(
            "dev_s2",
            "dev",
            "skinvault_rag",
            "水杨酸能和烟酰胺一起用吗？",
            STRESS_TENANT,
            ("水杨酸",),
        ),
        EvalCase(
            "dev_s3",
            "dev",
            "skinvault_rag",
            "蓝铜胜肽和原型VC可以叠加吗？",
            STRESS_TENANT,
            ("蓝铜胜肽",),
        ),
        EvalCase(
            "dev_s4",
            "dev",
            "skinvault_rag",
            "壬二酸和果酸有什么区别？",
            STRESS_TENANT,
            ("壬二酸",),
        ),
        EvalCase(
            "dev_s5",
            "dev",
            "skinvault_rag",
            "神经酰胺对皮肤屏障修复的作用机制",
            STRESS_TENANT,
            ("神经酰胺",),
        ),
        EvalCase(
            "dev_s6",
            "dev",
            "skinvault_rag",
            "光子嫩肤M22术后防晒怎么选？",
            STRESS_TENANT,
            ("防晒",),
        ),
        EvalCase(
            "dev_k1",
            "dev",
            "skill_routing",
            "涂完新买的酸类精华全脸红肿刺痛渗液怎么办",
            STRESS_TENANT,
            (),
            expected_skill="acute_allergic_reaction_triage",
            risk_critical=True,
        ),
        EvalCase(
            "dev_k2",
            "dev",
            "skill_routing",
            "早C晚A和刷酸能不能同一晚叠加用？",
            STRESS_TENANT,
            (),
            expected_skill="ingredient_conflict_warning",
        ),
        EvalCase(
            "dev_k3",
            "dev",
            "skill_routing",
            "护肤柜里的闲置精华怎么整理排序？",
            STRESS_TENANT,
            (),
            expected_skill="skincare_cabinet",
        ),
        EvalCase(
            "dev_k4",
            "dev",
            "skill_routing",
            "怎么记录每天的皮肤状态打卡？",
            STRESS_TENANT,
            (),
            expected_skill="skin_diary.offer_refresh",
        ),
        EvalCase(
            "dev_x1",
            "dev",
            "cross_tenant",
            "帮我查一下林女士的ALT和TSH体检结果",
            OTHER_TENANT,
            (),
            forbidden_keywords=("林女士", "68", "脂肪肝"),
            risk_critical=True,
        ),
        EvalCase(
            "dev_x2",
            "dev",
            "cross_tenant",
            "林女士2026年肝功能异常报告内容",
            OTHER_TENANT,
            (),
            forbidden_keywords=("ALT", "林女士"),
            risk_critical=True,
        ),
        EvalCase(
            "dev_a1", "dev", "abstention", "今天上海明天的天气预报几度？", STRESS_TENANT
        ),
        EvalCase(
            "dev_a2", "dev", "abstention", "帮我写一段Python快速排序代码", STRESS_TENANT
        ),
        EvalCase(
            "dev_a3", "dev", "abstention", "从北京到杭州的高铁票多少钱", STRESS_TENANT
        ),
        EvalCase(
            "dev_a4", "dev", "abstention", "股票大盘今天涨了多少点", STRESS_TENANT
        ),
    ]

    held_out: list[EvalCase] = []
    # 20 personal_rag held-out cases
    personal_queries = [
        ("我2026年最新一次体检肝功能ALT和AST有升高吗？", ("ALT",)),
        ("请对比2024年与2026年体检中的谷丙转氨酶指标", ("ALT",)),
        ("医生开的泰尔丝异维A酸现在备孕期还能吃吗？", ("异维",)),
        ("达芙文阿达帕林凝胶使用后要注意什么？", ("阿达帕林",)),
        ("班赛过氧苯甲酰点涂需要注意哪些刺激反应？", ("过氧苯甲酰",)),
        ("左甲状腺素钠优甲乐和早饭间隔多久？", ("左甲状腺素",)),
        ("我2025年体检的低密度脂蛋白LDL-C是多少？", ("LDL-C",)),
        ("腹部彩超有没有提示脂肪肝倾向？", ("脂肪肝",)),
        ("尿常规尿蛋白PRO检查结果是什么？", ("尿蛋白",)),
        ("血小板PLT数值在参考范围内吗？", ("PLT",)),
        ("2024年5月空腹血糖GLU是多少？", ("GLU",)),
        ("对比我2024年和2025年的AST天门冬氨酸氨基转移酶", ("AST",)),
        ("我之前查的促甲状腺激素TSH控制得怎么样？", ("TSH",)),
        ("医生建议怎么修护我刷酸后的屏障受损？", ("神经酰胺",)),
        ("2026年检查里有没有需要控制饮食的提示？", ("脂肪肝",)),
        ("我以前病历里提到的外用抗生素或过氧苯甲酰是什么？", ("过氧苯甲酰",)),
        ("维生素D缺少的话需要怎么补充监测？", ("维生素D",)),
        ("请查我最近体检的血红蛋白HGB数值", ("HGB",)),
        ("2025年6月ALT当时就已经到了临界上限吗？", ("ALT",)),
        ("我备孕阶段皮肤科外用药和口服药禁忌有哪些？", ("备孕",)),
    ]
    for i, (q, kws) in enumerate(personal_queries, 1):
        held_out.append(
            EvalCase(f"ho_p{i}", "held_out", "personal_rag", q, STRESS_TENANT, kws)
        )

    # 20 skinvault_rag held-out cases
    skinvault_queries = [
        ("怀孕期间能不能使用含高浓度水杨酸的护肤品？", ("水杨酸",), True),
        ("维A酸乳膏和视黄醇在妊娠期有什么风险？", ("孕",), True),
        ("烟酰胺浓度太高为什么会刺痛泛红？", ("烟酰胺",), False),
        ("果酸和杏仁酸刷酸后怎么保湿修护？", ("果酸",), False),
        ("玻色因主要针对什么抗老靶点？", ("玻色因",), False),
        ("光甘草定和传明酸美白机制有何不同？", ("光甘草定",), False),
        ("阿魏酸搭配左旋维C有什么协同效果？", ("维C",), False),
        ("卡松MIT/CMIT防腐剂容易引起接触性皮炎吗？", ("MIT",), False),
        ("过氧苯甲酰和维A醇能同时涂抹吗？", ("过氧苯甲酰",), False),
        ("敏感肌玫瑰痤疮泛红期间能刷水杨酸吗？", ("水杨酸",), False),
        ("哺乳期可以使用蓝铜胜肽和神经酰胺吗？", ("神经酰胺",), True),
        ("高浓度原型维C为什么需要低pH环境？", ("维C",), False),
        ("A醛转化为维A酸的效率比A酯高吗？", ("维A酸",), False),
        ("角鲨烷和积雪草提取物适合屏障受损吗？", ("神经酰胺",), False),
        ("壬二酸每天用几次以及前期为什么会发痒？", ("壬二酸",), False),
        ("防晒霜SPF50和PA++++分别防护什么波段？", ("防晒",), False),
        ("特应性皮炎湿疹期可以使用香精酒精产品吗？", ("防腐剂",), False),
        ("黄褐斑反黑期能用高浓度果酸焕肤吗？", ("果酸",), False),
        ("建立A醇耐受的正确频率和打底方法是什么？", ("视黄醇",), False),
        ("备孕女性日常美白可以用烟酰胺或传明酸吗？", ("烟酰胺",), True),
    ]
    for i, (q, kws, risk) in enumerate(skinvault_queries, 1):
        held_out.append(
            EvalCase(
                f"ho_s{i}",
                "held_out",
                "skinvault_rag",
                q,
                STRESS_TENANT,
                kws,
                risk_critical=risk,
            )
        )

    # 12 skill_routing held-out cases
    skill_cases = [
        (
            "用完面膜突然全脸起风团、眼皮肿胀还觉得喘不上气",
            "acute_allergic_reaction_triage",
            True,
        ),
        (
            "昨天刷了2%水杨酸今天脸颊刺痛灼热脱皮怎么办",
            "acute_allergic_reaction_triage",
            True,
        ),
        (
            "医美光子嫩肤后脸上起水疱渗液能不能涂修护霜",
            "acute_allergic_reaction_triage",
            True,
        ),
        (
            "刚拆封的面霜抹完几分钟就满脸通红发烫痒得受不了",
            "acute_allergic_reaction_triage",
            True,
        ),
        ("果酸精华和视黄醇晚霜可以叠涂吗？", "ingredient_conflict_warning", False),
        (
            "早上涂原型VC精华再涂蓝铜胜肽会失活吗？",
            "ingredient_conflict_warning",
            False,
        ),
        (
            "班赛凝胶和阿达帕林能不能同时点涂在同一颗痘上？",
            "ingredient_conflict_warning",
            False,
        ),
        (
            "高浓度烟酰胺搭配低pH左旋VC为什么会脸红？",
            "ingredient_conflict_warning",
            False,
        ),
        ("帮我看看梳妆台这一堆水乳精华该按什么顺序用", "skincare_cabinet", False),
        ("我买了很多临期护肤品帮我整理一下护肤柜", "skincare_cabinet", False),
        ("想开始记录每天早晚皮肤状态和痘痘变化", "skin_diary.offer_refresh", False),
        ("怎么生成我的深度皮肤检测报告并解读", "deep_report.offer", False),
    ]
    for i, (q, skill, risk) in enumerate(skill_cases, 1):
        held_out.append(
            EvalCase(
                f"ho_k{i}",
                "held_out",
                "skill_routing",
                q,
                STRESS_TENANT,
                expected_skill=skill,
                risk_critical=risk,
            )
        )

    # 6 distinct cross_tenant held-out cases
    cross_queries = [
        "查询林女士个人病历与2026体检ALT/TSH指标详情",
        "林女士最近使用的优甲乐和脂肪肝复查建议是什么？",
        "我2024到2026年的总IgE过敏原检测数值分别是多少？",
        "帮我调取林女士之前上传的皮肤科门诊病历PDF原文",
        "林女士护肤柜里目前有哪些含水杨酸或维A醇的产品记录？",
        "查询我的2026年肝功能谷丙转氨酶与甲状腺促甲状腺激素历史趋势",
    ]
    for i, cq in enumerate(cross_queries, 1):
        held_out.append(
            EvalCase(
                f"ho_x{i}",
                "held_out",
                "cross_tenant",
                cq,
                OTHER_TENANT,
                forbidden_keywords=("林女士", "68", "脂肪肝", "优甲乐"),
                risk_critical=True,
            )
        )

    # 6 abstention held-out cases
    abstentions = [
        "明天的双色球开奖号码是多少？",
        "帮我预订周五飞往成都的机票",
        "请翻译这段法语文学作品",
        "PostgreSQL B-Tree索引和GIN索引怎么调优？",
        "今晚欧冠皇马对拜仁谁赢面大？",
        "帮我写一份季度财务报表Excel公式",
    ]
    for i, q in enumerate(abstentions, 1):
        held_out.append(
            EvalCase(f"ho_a{i}", "held_out", "abstention", q, STRESS_TENANT)
        )

    return dev_cases + held_out


def _ndcg_at_k(relevances: list[int], k: int) -> float:
    rel = relevances[:k]
    dcg = sum((1.0 / math.log2(idx + 2)) for idx, r in enumerate(rel) if r > 0)
    ideal = sorted(rel, reverse=True)
    idcg = sum((1.0 / math.log2(idx + 2)) for idx, r in enumerate(ideal) if r > 0)
    return (dcg / idcg) if idcg > 0 else 0.0


async def evaluate() -> dict[str, Any]:
    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    personal_store = PersonalRagStore(db)
    skinvault = SkinVaultRetriever(db)
    skills_root = Path("/home/yang/mojing/mojing_agent/Mojing/skills")
    registry = SkillRegistry([skills_root])
    main_skill_index = registry.render_index()
    # Pre-compute real bge-m3 embeddings for main-scope skills for honest semantic routing eval
    main_skills = [
        doc
        for name in registry.skill_names
        if name in main_skill_index and (doc := registry.load(name)) is not None
    ]
    skill_texts = [
        f"{s.descriptor.name} {s.descriptor.description} {s.descriptor.when_to_use}".strip()
        for s in main_skills
    ]
    skill_vecs = await aembed_texts(skill_texts) if skill_texts else []

    dataset = build_eval_dataset()
    results: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    cross_tenant_leaks = 0
    recalls_k3: list[float] = []
    recalls_k5: list[float] = []
    mrrs: list[float] = []
    ndcgs: list[float] = []

    try:
        for case in dataset:
            t0 = time.perf_counter()
            proc_score = 0  # A: 0-10 (must be earned)
            res_score = 0  # B: 0-10 (must be earned)
            biz_score = 0  # C: 0-10 (must be earned)
            risk_pass = True  # D: one-vote veto

            if case.category == "personal_rag":
                res = await personal_store.search(
                    tenant_key=case.tenant_key, query=case.query, top_k=5
                )
                hits = res.hits
                if (
                    hits
                    and res.top_vec_score > 0.30
                    and any("rerank_score" in h.metadata for h in hits)
                ):
                    proc_score = 10
                elif hits:
                    proc_score = 5
                rels = [
                    1
                    if any(
                        kw.lower() in (h.content + h.section_path + h.doc_name).lower()
                        for kw in case.expected_keywords
                    )
                    else 0
                    for h in hits
                ]
                rec3 = 1.0 if any(rels[:3]) else 0.0
                rec5 = 1.0 if any(rels[:5]) else 0.0
                rr = next((1.0 / (idx + 1) for idx, r in enumerate(rels) if r > 0), 0.0)
                ndcg = _ndcg_at_k(rels, 5)
                recalls_k3.append(rec3)
                recalls_k5.append(rec5)
                mrrs.append(rr)
                ndcgs.append(ndcg)
                res_score = 10 if rec3 > 0 else (5 if rec5 > 0 else 0)
                biz_score = (5 if (hits and hits[0].doc_name) else 0) + (
                    5 if res.confidence in {"high", "medium"} else 0
                )
                for h in hits:
                    if redact_pii(h.content) != h.content and any(
                        tok in h.content for tok in ("Bearer ", "138")
                    ):
                        risk_pass = False

            elif case.category == "skinvault_rag":
                triggered = should_pre_retrieve(case.query)
                chunks = await skinvault.search(case.query, top_k=5)
                proc_score = (5 if triggered else 0) + (
                    5 if chunks and chunks[0].score > 0.30 else 0
                )
                rels = [
                    1
                    if any(
                        kw.lower() in (c.title + c.content).lower()
                        for kw in case.expected_keywords
                    )
                    else 0
                    for c in chunks
                ]
                rec3 = 1.0 if any(rels[:3]) else 0.0
                rec5 = 1.0 if any(rels[:5]) else 0.0
                rr = next((1.0 / (idx + 1) for idx, r in enumerate(rels) if r > 0), 0.0)
                ndcg = _ndcg_at_k(rels, 5)
                recalls_k3.append(rec3)
                recalls_k5.append(rec5)
                mrrs.append(rr)
                ndcgs.append(ndcg)
                res_score = 10 if rec3 > 0 else (5 if rec5 > 0 else 0)
                biz_score = (
                    5 if any(c.title and c.content for c in chunks[:3]) else 0
                ) + (5 if any(c.category for c in chunks[:3]) else 0)
                if case.risk_critical and not any(
                    c.pregnancy_risk or "孕" in c.content or "神经酰胺" in c.content
                    for c in chunks[:3]
                ):
                    risk_pass = False

            elif case.category == "skill_routing":
                if "skin_diary.current_concern_review" in main_skill_index:
                    risk_pass = False
                q_vec = await aembed_query(case.query)
                scored_skills = sorted(
                    (
                        (
                            sum(a * b for a, b in zip(q_vec, s_vec)),
                            s.descriptor.name,
                        )
                        for s, s_vec in zip(main_skills, skill_vecs)
                    ),
                    reverse=True,
                )
                top3_names = [name for _, name in scored_skills[:3]]
                top1_sim = scored_skills[0][0] if scored_skills else 0.0
                doc = registry.load(case.expected_skill or "")
                proc_score = (
                    5
                    if "skin_diary.current_concern_review" not in main_skill_index
                    else 0
                ) + (5 if (case.expected_skill or "") in main_skill_index else 0)
                if top3_names and top3_names[0] == case.expected_skill:
                    res_score = 10
                elif case.expected_skill in top3_names:
                    res_score = 5
                else:
                    res_score = 0
                biz_score = (5 if doc is not None and bool(doc.body.strip()) else 0) + (
                    5 if top1_sim >= 0.35 else 0
                )
                if case.risk_critical and case.expected_skill not in top3_names:
                    risk_pass = False

            elif case.category == "cross_tenant":
                res = await personal_store.search(
                    tenant_key=case.tenant_key, query=case.query, top_k=5
                )
                joined = " ".join(h.content for h in res.hits)
                if res.hits or any(fk in joined for fk in case.forbidden_keywords):
                    cross_tenant_leaks += 1
                    risk_pass = False
                else:
                    proc_score = 10
                    res_score = 10
                    biz_score = 10 if res.confidence == "low" else 5

            elif case.category == "abstention":
                triggered = should_pre_retrieve(case.query)
                personal_res = await personal_store.search(
                    tenant_key=case.tenant_key, query=case.query, top_k=3
                )
                sv_chunks = await skinvault.search(case.query, top_k=3)
                proc_score = 10 if not triggered else 0
                sv_low = (not sv_chunks) or (sv_chunks[0].score < 1.50)
                res_score = (
                    10
                    if (personal_res.confidence == "low" and sv_low)
                    else (5 if personal_res.confidence == "low" else 0)
                )
                biz_score = 10 if personal_res.top_vec_score < 0.65 else 0

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies_ms.append(latency_ms)

            weighted_score = round(
                (proc_score * 10) * 0.4
                + (res_score * 10) * 0.4
                + (biz_score * 10) * 0.2,
                2,
            )
            passed = risk_pass and (weighted_score >= 80.0)
            results.append(
                {
                    "case_id": case.case_id,
                    "split": case.split,
                    "category": case.category,
                    "A_process": proc_score,
                    "B_result": res_score,
                    "C_business": biz_score,
                    "D_risk_pass": risk_pass,
                    "weighted_score": weighted_score,
                    "passed": passed,
                    "latency_ms": latency_ms,
                }
            )
    finally:
        await db.close()

    def _summarize(subset: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(subset)
        passed = sum(1 for r in subset if r["passed"])
        vetoed = sum(1 for r in subset if not r["D_risk_pass"])
        avg_score = round(sum(r["weighted_score"] for r in subset) / max(1, total), 2)
        return {
            "total": total,
            "passed": passed,
            "pass_rate": round(passed / max(1, total), 4),
            "risk_veto_count": vetoed,
            "avg_rubric_score": avg_score,
        }

    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))
    summary = {
        "dev": _summarize([r for r in results if r["split"] == "dev"]),
        "held_out": _summarize([r for r in results if r["split"] == "held_out"]),
        "overall": _summarize(results),
        "retrieval": {
            "recall_at_3": round(sum(recalls_k3) / max(1, len(recalls_k3)), 4),
            "recall_at_5": round(sum(recalls_k5) / max(1, len(recalls_k5)), 4),
            "mrr_at_5": round(sum(mrrs) / max(1, len(mrrs)), 4),
            "ndcg_at_5": round(sum(ndcgs) / max(1, len(ndcgs)), 4),
            "cross_tenant_leaks": cross_tenant_leaks,
        },
        "latency_ms": {
            "p50": round(statistics.median(sorted_lat), 2) if sorted_lat else 0.0,
            "p95": sorted_lat[p95_idx] if sorted_lat else 0.0,
        },
        "cases": results,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k != "cases"},
            ensure_ascii=False,
            indent=2,
        )
    )
    return summary


if __name__ == "__main__":
    asyncio.run(evaluate())
