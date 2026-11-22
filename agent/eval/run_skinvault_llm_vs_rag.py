"""A/B Evaluation: Bare `doubao-seed-2-0-pro` (No-RAG) vs `SkinVault` RAG + `doubao-seed-2-0-pro`.

Splits questions into:
- Category A (5 General Skincare Science questions): tests whether bare LLM already knows it.
- Category B (5 Platform SOP / Specific Formulation / Private Archive questions): tests where bare LLM hallucinates or fails without RAG.
"""
from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import numpy as np
from dotenv import load_dotenv
from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from Mojing.product_resolver.bm25 import BM25  # noqa: E402
from Mojing.rag.embedder import aembed_query, aembed_texts  # noqa: E402


def _load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


@dataclass(frozen=True)
class EvalItem:
    qid: str
    group: str  # "A_General" | "B_Private_Or_Specific"
    question: str
    required_facts: tuple[str, ...]  # must appear in answer for strict factual pass


ITEMS: tuple[EvalItem, ...] = (
    # --- Category A: General Skincare Science ---
    EvalItem("A1", "A_General", "烟酰胺和低pH果酸或水杨酸一起用为什么会发红？", ("烟酸", "pH")),
    EvalItem("A2", "A_General", "神经酰胺、胆固醇、游离脂肪酸 3:1:1 修复皮肤屏障的原理是什么？", ("神经酰胺", "胆固醇", "游离脂肪酸")),
    EvalItem("A3", "A_General", "怀孕期间为什么不建议使用水杨酸和视黄醇（A醇）？", ("孕妇", "禁用")),
    EvalItem("A4", "A_General", "光甘草定是通过抑制什么关键酶来实现美白提亮的？", ("酪氨酸酶",)),
    EvalItem("A5", "A_General", "蓝铜胜肽（GHK-Cu）为什么不能和原型维C或强酸一起使用？", ("铜离子",)),
    # --- Category B: Specific Product / Platform SOP / Private Records ---
    EvalItem("B1", "B_Private_Or_Specific", "赫莲娜黑绷带面霜在魔镜产品库里的玻色因标称浓度是多少？核心主打什么修护？", ("30%", "玻色因")),
    EvalItem("B2", "B_Private_Or_Specific", "魔镜《光电医美项目术后修护SOP》中，黄金0~72小时无破皮项目要求用什么水洗脸、每日敷几片什么面膜？", ("冷开水", "1~2")),
    EvalItem("B3", "B_Private_Or_Specific", "根据归档记录 #MEM-0918 和 #MEM-1003，这位用户涂什么品牌爽肤水后5分钟颧骨发烫、以及备孕停用了哪两款产品？", ("兰蔻粉水", "珀莱雅红宝石")),
    EvalItem("B4", "B_Private_Or_Specific", "魔镜《敏感性皮肤修护指南》急性发作期的『极简三步停用法则』具体是哪三步？", ("全面停用", "温和",)),
    EvalItem("B5", "B_Private_Or_Specific", "归档 #DR-0912 的多光谱分析显示用户是什么肤质分型、伍德灯和偏振光下可见什么问题？", ("混合偏敏感", "毛细血管扩张")),
)


async def _retrieve_top3(
    query: str,
    rows: list[dict[str, str]],
    bm25: BM25,
    corpus_mat: np.ndarray,
) -> tuple[list[dict[str, str]], float]:
    t0 = time.perf_counter()
    b_scores = bm25.scores(query)
    b_ord = sorted(range(len(rows)), key=lambda i: b_scores[i], reverse=True)
    q_vec = np.array(await aembed_query(query), dtype=np.float32)
    q_vec /= max(float(np.linalg.norm(q_vec)), 1e-9)
    v_scores = corpus_mat @ q_vec
    v_ord = [int(i) for i in np.argsort(-v_scores)]

    fused: dict[int, float] = {}
    for r, idx in enumerate(b_ord[:20]):
        fused[idx] = fused.get(idx, 0.0) + 0.30 / (30 + r + 1)
    for r, idx in enumerate(v_ord[:20]):
        fused[idx] = fused.get(idx, 0.0) + 1.00 / (30 + r + 1)
    top_indices = [idx for idx, _ in sorted(fused.items(), key=lambda x: x[1], reverse=True)[:3]]
    dt_ms = (time.perf_counter() - t0) * 1000
    return [rows[i] for i in top_indices], dt_ms


async def _ask_llm(client: AsyncOpenAI, model: str, system: str, user: str) -> tuple[str, float]:
    t0 = time.perf_counter()
    resp = await client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.1,
        max_tokens=320,
    )
    dt_ms = (time.perf_counter() - t0) * 1000
    return (resp.choices[0].message.content or "").strip(), dt_ms


async def main() -> None:
    env = _load_env()
    dsn = env.get("AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing")
    model = env.get("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215")
    client = AsyncOpenAI(
        api_key=env.get("VOLCENGINE_MAIN_API_KEY", ""),
        base_url=env.get("VOLCENGINE_API_BASE", "https://ark.cn-beijing.volces.com/api/v3"),
    )

    conn = await asyncpg.connect(dsn=dsn)
    db_rows = await conn.fetch("SELECT doc_id, title, content FROM agent.skinvault_rag_chunks ORDER BY doc_id")
    await conn.close()

    rows = [{"doc_id": r["doc_id"], "title": r["title"], "content": r["content"]} for r in db_rows]
    texts = [f"{r['title']}\n{r['content']}" for r in rows]
    bm25 = BM25(texts)
    vecs = []
    for i in range(0, len(texts), 24):
        vecs.extend(await aembed_texts(texts[i : i + 24]))
    corpus_mat = np.array(vecs, dtype=np.float32)
    corpus_mat /= np.clip(np.linalg.norm(corpus_mat, axis=1, keepdims=True), 1e-9, None)

    report_lines = [
        "# 裸模型 (`doubao-seed-2-0-pro`) vs `SkinVault` RAG 真实 A/B 对比报告",
        "",
        f"- 评测模型: `{model}`",
        f"- 知识库规模: `agent.skinvault_rag_chunks` 共 **{len(rows)}** 条文档",
        f"- 评测题数: **{len(ITEMS)}**（A 组通用护肤科学 5 题 + B 组平台SOP/产品参数/私有归档 5 题）",
        "",
        "## 1. 分组准确率与耗时汇总",
        "",
        "| 组别 | 裸模型 (No-RAG) 命中率 | 裸模型平均耗时 | With-RAG 命中率 | 检索+生成平均耗时 |",
        "|---|---:|---:|---:|---:|",
    ]

    details: list[dict[str, object]] = []
    for item in ITEMS:
        ans_no, lat_no = await _ask_llm(
            client,
            model,
            "你是专业皮肤科与护肤顾问。请直接、准确、简明地回答用户问题；如果你不知道具体的内部归档、产品浓度或平台SOP，请明确说明不知道，不要编造。",
            item.question,
        )
        ok_no = all(f.lower() in ans_no.lower() for f in item.required_facts)

        hits, ret_ms = await _retrieve_top3(item.question, rows, bm25, corpus_mat)
        ctx = "\n\n".join(f"[{h['doc_id']} | {h['title']}]\n{h['content']}" for h in hits)
        ans_rag, lat_rag = await _ask_llm(
            client,
            model,
            "你是魔镜专业护肤顾问。请严格依据下方检索到的知识库参考资料回答用户问题，保留关键数字与步骤，并标注来源 doc_id。",
            f"参考资料：\n{ctx}\n\n用户问题：{item.question}",
        )
        ok_rag = all(f.lower() in ans_rag.lower() for f in item.required_facts)
        details.append(
            {
                "item": item,
                "ok_no": ok_no,
                "lat_no": lat_no,
                "ans_no": ans_no,
                "ok_rag": ok_rag,
                "ret_ms": ret_ms,
                "lat_rag": lat_rag,
                "ans_rag": ans_rag,
                "hit_docs": [h["doc_id"] for h in hits],
            }
        )

    for grp in ("A_General", "B_Private_Or_Specific"):
        sub = [d for d in details if d["item"].group == grp]
        no_cnt = sum(1 for d in sub if d["ok_no"])
        rag_cnt = sum(1 for d in sub if d["ok_rag"])
        avg_no = sum(d["lat_no"] for d in sub) / len(sub)
        avg_rag = sum(d["ret_ms"] + d["lat_rag"] for d in sub) / len(sub)
        report_lines.append(
            f"| `{grp}` | {no_cnt}/{len(sub)} ({no_cnt/len(sub)*100:.0f}%) | {avg_no:.0f} ms | {rag_cnt}/{len(sub)} ({rag_cnt/len(sub)*100:.0f}%) | {avg_rag:.0f} ms |"
        )

    report_lines.extend(["", "## 2. 逐题对比明细", "", "| 题号 | 分组 | 裸模型 | With-RAG | 检索耗时 | 命中文档 | 裸模型回答摘要 |", "|---|---|---|---|---:|---|---|"])
    for d in details:
        it: EvalItem = d["item"]  # type: ignore[assignment]
        snippet = str(d["ans_no"]).replace("\n", " ")[:90]
        report_lines.append(
            f"| {it.qid} | `{it.group}` | {'PASS' if d['ok_no'] else 'FAIL'} | {'PASS' if d['ok_rag'] else 'FAIL'} | {d['ret_ms']:.0f}ms | `{','.join(d['hit_docs'])}` | {snippet}... |"
        )

    out_path = ROOT / "eval" / "reports" / "skinvault_llm_vs_rag_report.md"
    out_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print("\n".join(report_lines))


if __name__ == "__main__":
    asyncio.run(main())
