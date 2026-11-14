"""Measure live Ark latency for the Simple Knowledge route (Lite model, short prompt, 0 tools).

Test the exact 8 skincare questions in a warm multi-turn session.
Record TTFT, total ms, cached tokens, and text preview.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.messages import AssistantMessage, UserMessage
from simpleclaw.core.timing import mark_turn_start
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import VolcengineLLM

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent / "reports" / "simple_knowledge_latency.json"


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


async def one_call(llm: VolcengineLLM, builder: ContextBuilder, history: list, query: str, max_tokens: int) -> dict:
    mark_turn_start()
    turns = list(history)
    if not turns or not isinstance(turns[-1], UserMessage):
        turns.append(UserMessage(query))
    items = await builder.build_runtime_items(turns, query=query)
    started = time.perf_counter()
    first_text_ms = None
    texts: list[str] = []
    async for chunk in llm.stream(items, tools=None, max_tokens=max_tokens, temperature=0.2):
        now_ms = round((time.perf_counter() - started) * 1000, 1)
        if isinstance(chunk, TextChunk) and chunk.token:
            if first_text_ms is None:
                first_text_ms = now_ms
            texts.append(chunk.token)
    total_ms = round((time.perf_counter() - started) * 1000, 1)
    usage = dict(llm.last_usage)
    preview = "".join(texts).strip().replace("\n", " ")
    return {
        "query": query,
        "first_visible_text_ms": first_text_ms,
        "stream_done_ms": total_ms,
        "input_tokens": usage.get("input_tokens"),
        "cached_tokens": usage.get("cached_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_ratio_pct": round(float(usage.get("ratio") or 0), 1),
        "text_preview": preview[:120],
    }


async def main() -> None:
    load_env(ROOT / ".env")
    short_prompt_path = ROOT / "Mojing" / "workspace" / "device" / "short_knowledge.md"
    short_prompt = short_prompt_path.read_text(encoding="utf-8")

    session = "probe-knowledge-" + uuid.uuid4().hex[:8]
    builder = ContextBuilder(
        stable_sections=[short_prompt],
        tenant_key="probe_knowledge",
        cache_lane="probe_device_knowledge",
        cache_session_key=session,
        prefix_cache_tenant_key="__mojing_shared__",
        prefix_cache_session_key="__shared_knowledge__",
    )
    llm = VolcengineLLM(VolcengineConfig(
        api_key=os.getenv("VOLCENGINE_LITE_API_KEY") or os.environ["VOLCENGINE_MAIN_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_LITE_MODEL", "doubao-seed-2-0-lite-260428"),
        thinking=False,
        prefix_cache=True,
        temperature=0.2,
        max_tokens=128,
        session_affinity_id="probe-knowledge-" + uuid.uuid4().hex,
    ))

    # Pre-warm prefix once
    print("Pre-warming Simple Knowledge route prefix (Lite model)...", flush=True)
    await one_call(llm, builder, [], "在吗", 32)
    print("Pre-warm done.", flush=True)

    questions = [
        "我今天脸上有点干，晚上护肤怎么安排？用两三句说完。",
        "那早上要涂防晒吗？用两三句说完。",
        "洁面用皂基还是氨基酸？用两三句说完。",
        "精华和乳液先涂哪个？用两三句说完。",
        "如果涂完刺痛，要不要停？用两三句说完。",
        "这样护理大概几天能感觉到变化？用两三句说完。",
        "干皮晚上能用烟酰胺吗？用两三句说完。",
        "今晚就按这个顺序做，对吗？用两三句说完。",
    ]

    history: list = []
    rows = []
    for idx, query in enumerate(questions, 1):
        row = await one_call(llm, builder, history, query, 128)
        history.append(UserMessage(query))
        history.append(AssistantMessage(row["text_preview"] or "好的。"))
        rows.append(row)
        print(
            f"Turn {idx}: first={row['first_visible_text_ms']}ms done={row['stream_done_ms']}ms "
            f"cached={row['cached_tokens']}/{row['input_tokens']}",
            flush=True,
        )

    samples = [r["first_visible_text_ms"] for r in rows if r["first_visible_text_ms"] is not None]
    samples_sorted = sorted(samples)
    p50 = samples_sorted[len(samples_sorted) // 2] if samples else None
    report = {
        "model": llm.config.model,
        "thinking": False,
        "prompt_chars": len(short_prompt),
        "tool_count": 0,
        "samples": len(samples),
        "min_ms": min(samples) if samples else None,
        "p50_ms": p50,
        "max_ms": max(samples) if samples else None,
        "turns": rows,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nReport saved to {OUT}")
    print(f"Summary: min={report['min_ms']}ms, p50={report['p50_ms']}ms, max={report['max_ms']}ms")


if __name__ == "__main__":
    asyncio.run(main())
