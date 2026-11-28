"""Focused 10-case A/B evaluation for SkinVault RAG (`search_skincare_knowledge`)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

BASE_URL = "http://127.0.0.1:8003"
TENANT = "local_user"


@dataclass(frozen=True)
class RagCase:
    case_id: str
    query: str
    expected_terms: tuple[str, ...]
    note: str


CASES: tuple[RagCase, ...] = (
    RagCase(
        "rag_01",
        "帮我查成分机制：烟酰胺和果酸叠加为什么容易脸红发烫？pH值有关系吗？",
        ("3.8", "烟酸", "pH"),
        "烟酰胺+低pH果酸水解成烟酸引发潮红",
    ),
    RagCase(
        "rag_02",
        "查成分配伍：蓝铜胜肽能不能和原型左旋维C或者高浓度果酸一起叠涂？",
        ("铜", "螯合", "失活", "分开"),
        "GHK-Cu中二价铜离子被酸/VC破坏配位键失活",
    ),
    RagCase(
        "rag_03",
        "查成分红线：孕妇或者备孕期间能不能用含水杨酸和A醇的护肤品？",
        ("禁用", "不能碰", "禁忌", "孕妇", "妊娠", "维A"),
        "孕期禁用维A类/高浓度水杨酸",
    ),
    RagCase(
        "rag_04",
        "帮我查成分药理：神经酰胺、胆固醇和游离脂肪酸修复皮肤屏障的最佳比例是多少？",
        ("3:1:1", "3：1：1", "脂质"),
        "仿生脂质3:1:1摩尔比",
    ),
    RagCase(
        "rag_05",
        "查成分机制：原型左旋维C为什么要在低pH下才好吸收，搭配阿魏酸和VE有什么用？",
        ("3.5", "pH", "阿魏酸", "稳定"),
        "左旋维C透皮pH窗口与阿魏酸+VE协同",
    ),
    RagCase(
        "rag_06",
        "查成分药理：玻色因主要作用于皮肤哪一层，通过什么机制抗老？",
        ("DEJ", "基底膜", "糖胺聚糖", "GAG"),
        "玻色因作用于DEJ基底膜促进GAGs合成",
    ),
    RagCase(
        "rag_07",
        "查成分机制：壬二酸为什么对玫瑰痤疮和红痘印都有效，刚开始涂发痒正常吗？",
        ("玫瑰痤疮", "痒", "耐受", "毛囊"),
        "壬二酸抗炎抑菌与初期一过性痒感",
    ),
    RagCase(
        "rag_08",
        "查成分对比：光甘草定和普通美白成分相比，它的核心作用靶点是什么？",
        ("酪氨酸酶", "非竞争", "多巴色素", "互变异构酶"),
        "光甘草定抑制酪氨酸酶活性",
    ),
    RagCase(
        "rag_09",
        "查成分安全：敏感肌屏障受损时，为什么要避开MIT/CMIT和甲醛释放体这类防腐剂？",
        ("MIT", "致敏", "接触性皮炎", "屏障"),
        "MIT/CMIT高致敏防腐剂穿透受损屏障",
    ),
    RagCase(
        "rag_10",
        "查成分转化：护肤品里的A酯、A醇、A醛、维A酸在皮肤里是怎么一步步转化的？",
        ("A酯", "A醇", "A醛", "维A酸"),
        "维A酸类四步酶促氧化转化链路",
    ),
)


async def run_one(client: httpx.AsyncClient, case: RagCase) -> dict[str, Any]:
    sid = f"rag_ab_{case.case_id}_{uuid.uuid4().hex[:6]}"
    t0 = time.monotonic()
    first_tok_ms: float | None = None
    chunks: list[str] = []
    err: str | None = None
    async with client.stream(
        "POST",
        f"{BASE_URL}/agent/ingress",
        json={
            "user_id": TENANT,
            "session_id": sid,
            "message": case.query,
            "source": "mini_program",
        },
        timeout=60,
    ) as resp:
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            ev = json.loads(raw)
            etype = ev.get("type")
            if etype == "chunk":
                txt = str((ev.get("data") or {}).get("text") or "")
                if txt:
                    if first_tok_ms is None:
                        first_tok_ms = (time.monotonic() - t0) * 1000.0
                    chunks.append(txt)
            elif etype == "error":
                err = str((ev.get("data") or {}).get("error") or ev)
    reply = "".join(chunks)
    hits = [t for t in case.expected_terms if t.lower() in reply.lower()]
    passed = (err is None) and (len(hits) >= 2)
    return {
        "case_id": case.case_id,
        "passed": passed,
        "hits": hits,
        "expected": list(case.expected_terms),
        "ttft_ms": round(first_tok_ms or 0.0, 1),
        "total_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "error": err,
        "reply_preview": reply[:220],
    }


async def main() -> None:
    import sys

    tag = sys.argv[1] if len(sys.argv) > 1 else "rag_on"
    async with httpx.AsyncClient() as client:
        results = []
        for c in CASES:
            results.append(await run_one(client, c))
    passed = sum(1 for r in results if r["passed"])
    report = {
        "tag": tag,
        "total": len(results),
        "passed": passed,
        "pass_rate": round(passed / len(results) * 100, 2),
        "avg_total_ms": round(sum(r["total_ms"] for r in results) / len(results), 1),
        "results": results,
    }
    out = Path(f"/home/yang/mojing/mojing_agent/eval/reports/rag_ab_{tag}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"RAG A/B [{tag}]: {passed}/{len(results)} ({report['pass_rate']}%) | avg_total={report['avg_total_ms']}ms -> {out}"
    )


if __name__ == "__main__":
    asyncio.run(main())
