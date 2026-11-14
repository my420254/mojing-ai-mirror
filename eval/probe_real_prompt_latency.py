"""Measure live Ark latency with the real device prompt, skill index, and tool schemas.

Cases, each on one model instance so the prefix cache warms inside the process:
  1. first turn, cache cold
  2. second turn, same session
  3. a turn that should call a tool
  4. the follow-up turn after a tool result

Thinking off and thinking on are separate instances. The opener lane is measured
with the real device first-token prompt and no tools.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.core.timing import mark_turn_start
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import VolcengineLLM
from simpleclaw.tools.catalog import ToolDescriptor

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent / "reports" / "real_prompt_latency.json"


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def tool_schemas() -> list[dict]:
    from eval._schemas import load_tools
    from Mojing.tools.runtime_status import (
        _runtime_status_description,
        _runtime_status_parameters,
        _runtime_status_targets,
    )
    from simpleclaw.tools.builtin.skill import LoadSkillTool, UnloadSkillTool

    novice_names = {
        "retrieve_evidence",
        "analyze_image",
        "research_skincare_product",
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
        "confirm_skincare_cabinet_record",
        "query_weather",
        "cron_add_once",
        "cron_add_interval",
        "cron_add_cron",
        "cron_list",
        "cron_remove",
        "device_command",
        "device_status",
        "check_runtime_status",
        "notify_skin_diary_chat",
    }
    schemas = []
    for item in load_tools():
        name = item["function"]["name"]
        if name not in novice_names:
            continue
        if name == "check_runtime_status":
            targets = _runtime_status_targets(include_deep_report=False, include_skin_diary=True)
            item = {
                "type": "function",
                "function": {
                    "name": name,
                    "description": _runtime_status_description(
                        include_deep_report=False, include_skin_diary=True
                    ),
                    "parameters": _runtime_status_parameters(targets),
                },
            }
        schemas.append(item)
    for tool in (LoadSkillTool(), UnloadSkillTool()):
        schemas.append(ToolDescriptor.from_tool(tool).to_schema())
    return schemas


async def one_call(llm: VolcengineLLM, builder: ContextBuilder, history: list, query: str, tools, max_tokens: int) -> dict:
    mark_turn_start()
    turns = list(history)
    if not turns or not isinstance(turns[-1], UserMessage):
        turns.append(UserMessage(query))
    items = await builder.build_runtime_items(turns, query=query)
    stable = ""
    for item in items:
        meta = getattr(item, "metadata", None) or {}
        if meta.get("cache_stable_prefix"):
            stable = meta["cache_stable_prefix"]
            break
    started = time.perf_counter()
    first_text_ms = None
    first_tool_ms = None
    texts: list[str] = []
    calls = []
    async for chunk in llm.stream(items, tools=tools, max_tokens=max_tokens, temperature=0.2):
        now_ms = round((time.perf_counter() - started) * 1000, 1)
        if isinstance(chunk, TextChunk) and chunk.token:
            if first_text_ms is None:
                first_text_ms = now_ms
            texts.append(chunk.token)
        elif isinstance(chunk, ToolCallChunk):
            if first_tool_ms is None:
                first_tool_ms = now_ms
            calls.append({"name": chunk.name, "arguments": chunk.arguments})
    total_ms = round((time.perf_counter() - started) * 1000, 1)
    usage = dict(llm.last_usage)
    preview = "".join(texts).strip().replace("\n", " ")
    return {
        "query": query,
        "stable_chars": len(stable),
        "first_visible_text_ms": first_text_ms,
        "tool_call_ready_ms": first_tool_ms,
        "stream_done_ms": total_ms,
        "input_tokens": usage.get("input_tokens"),
        "cached_tokens": usage.get("cached_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_ratio_pct": round(float(usage.get("ratio") or 0), 1),
        "tool_calls": calls,
        "text_preview": preview[:120],
    }


async def run_main(thinking: bool, tools: list[dict]) -> dict:
    from Mojing.config import load_stable_sections
    from Mojing.skills import get_main_skill_registry

    sections = load_stable_sections("novice", "device")
    session = "probe-" + uuid.uuid4().hex[:8]
    builder = ContextBuilder(
        stable_sections=sections,
        skill_registry=get_main_skill_registry(),
        include_skill_index=True,
        tenant_key="probe_latency",
        cache_lane="probe_device_novice",
        cache_session_key=session,
        prefix_cache_tenant_key="__mojing_shared__",
        prefix_cache_session_key="__shared_prefix__",
    )
    llm = VolcengineLLM(VolcengineConfig(
        api_key=os.environ["VOLCENGINE_MAIN_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=thinking,
        prefix_cache=True,
        temperature=0.2,
        max_tokens=1024,
        session_affinity_id="probe-device-" + uuid.uuid4().hex,
    ))
    cold = await one_call(
        llm, builder, [],
        "我今天脸上有点干，晚上护肤怎么安排？先直接说步骤。",
        tools, 1024,
    )
    hot = await one_call(
        llm, builder,
        [UserMessage(cold["query"]), AssistantMessage(cold["text_preview"] or "晚上先保湿。")],
        "那早上要涂防晒吗？用两三句说完。",
        tools, 1024,
    )
    tool_turn = await one_call(
        llm, builder,
        [
            UserMessage(cold["query"]),
            AssistantMessage(cold["text_preview"] or "晚上先保湿。"),
            UserMessage("那早上要涂防晒吗？用两三句说完。"),
            AssistantMessage(hot["text_preview"] or "早上要防晒。"),
        ],
        "我在广州天河，今天紫外线怎么样？请查天气。",
        tools, 1024,
    )
    follow_history = [
        UserMessage(cold["query"]),
        AssistantMessage(cold["text_preview"] or "晚上先保湿。"),
        UserMessage("我在广州天河，今天紫外线怎么样？请查天气。"),
        AssistantMessage(
            "",
            tool_calls=[ToolCall("call_probe_weather", "query_weather", {"location": "广州天河"})],
        ),
        ToolResultMessage("call_probe_weather", '{"location":"广州天河","weather":"晴","uv_index":9,"temp":28}'),
    ]
    follow = await one_call(
        llm, builder, follow_history,
        "紫外线这么高，我今天出门要怎么防晒？用两三句说完。",
        tools, 1024,
    )
    return {
        "model": llm.config.model,
        "thinking": thinking,
        "surface": "device",
        "stage": "novice",
        "tool_count": len(tools),
        "tool_schema_bytes": len(json.dumps(tools, ensure_ascii=False)),
        "turns": {
            "cold_chat": cold,
            "second_chat": hot,
            "tool_request": tool_turn,
            "after_tool_result": follow,
        },
    }


async def run_opener(thinking: bool) -> dict:
    from Mojing.agent.main.first_token import _load_prompt

    prompt = _load_prompt("main", "device")
    session = "probe-opener-" + uuid.uuid4().hex[:8]
    builder = ContextBuilder(
        stable_sections=[prompt],
        tenant_key="probe_latency",
        cache_lane="probe_first_token_device",
        cache_session_key=session,
        prefix_cache_tenant_key="__first_token__",
        prefix_cache_session_key="__shared__",
    )
    llm = VolcengineLLM(VolcengineConfig(
        api_key=os.getenv("VOLCENGINE_FIRST_TOKEN_API_KEY") or os.environ["VOLCENGINE_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_FIRST_TOKEN_MODEL", "doubao-seed-2-0-mini-260428"),
        thinking=thinking,
        prefix_cache=True,
        temperature=0.6,
        max_tokens=48,
        session_affinity_id="probe-opener-" + uuid.uuid4().hex,
    ))
    cold = await one_call(llm, builder, [], "魔镜魔镜，我脸上有点干。", None, 48)
    hot = await one_call(
        llm, builder,
        [UserMessage("魔镜魔镜，我脸上有点干。"), AssistantMessage(cold["text_preview"] or "我在呢。")],
        "那晚上涂什么？",
        None, 48,
    )
    return {
        "model": llm.config.model,
        "thinking": thinking,
        "prompt": "device/first_token.md",
        "prompt_chars": len(prompt),
        "turns": {"cold": cold, "second": hot},
    }


async def run_warm_dialog(thinking: bool, tools: list[dict]) -> dict:
    """Build the prefix once, then time two user turns the way an open dialog works."""
    from Mojing.config import load_stable_sections
    from Mojing.skills import get_main_skill_registry

    sections = load_stable_sections("novice", "device")
    builder = ContextBuilder(
        stable_sections=sections,
        skill_registry=get_main_skill_registry(),
        include_skill_index=True,
        tenant_key="probe_latency",
        cache_lane="probe_device_warm",
        cache_session_key="probe-warm-" + uuid.uuid4().hex[:8],
        prefix_cache_tenant_key="__mojing_shared__",
        prefix_cache_session_key="__shared_prefix__",
    )
    llm = VolcengineLLM(VolcengineConfig(
        api_key=os.environ["VOLCENGINE_MAIN_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=thinking,
        prefix_cache=True,
        temperature=0.2,
        max_tokens=256,
        session_affinity_id="probe-warm-" + uuid.uuid4().hex,
    ))
    await one_call(llm, builder, [], "在吗", tools, 32)
    first = await one_call(
        llm, builder, [],
        "我今天脸上有点干，晚上护肤怎么安排？先直接说步骤。",
        tools, 256,
    )
    second = await one_call(
        llm, builder,
        [UserMessage(first["query"]), AssistantMessage(first["text_preview"] or "晚上先保湿。")],
        "那早上要涂防晒吗？用两三句说完。",
        tools, 256,
    )
    return {"thinking": thinking, "model": llm.config.model, "first_sentence": first, "second_sentence": second}


async def main() -> None:
    load_env(ROOT / ".env")
    tools = tool_schemas()
    report: dict = {"tools": [item["function"]["name"] for item in tools]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    report["main_thinking_off"] = await run_main(False, tools)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("main thinking off done", flush=True)
    report["main_thinking_on"] = await run_main(True, tools)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("main thinking on done", flush=True)
    report["opener_thinking_off"] = await run_opener(False)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("opener thinking off done", flush=True)
    report["opener_thinking_on"] = await run_opener(True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("all done", flush=True)


def _percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * p
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return round(ordered[low] * (1 - weight) + ordered[high] * weight, 1)


async def run_repeat(tools: list[dict], turns: int) -> dict:
    """Warm the prefix, discard one request, then time a normal multi-turn dialog."""
    from Mojing.config import load_stable_sections
    from Mojing.skills import get_main_skill_registry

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
    sections = load_stable_sections("novice", "device")
    builder = ContextBuilder(
        stable_sections=sections,
        skill_registry=get_main_skill_registry(),
        include_skill_index=True,
        tenant_key="probe_latency",
        cache_lane="probe_device_repeat",
        cache_session_key="probe-repeat-" + uuid.uuid4().hex[:8],
        prefix_cache_tenant_key="__mojing_shared__",
        prefix_cache_session_key="__shared_prefix__",
    )
    llm = VolcengineLLM(VolcengineConfig(
        api_key=os.environ["VOLCENGINE_MAIN_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=False,
        prefix_cache=True,
        temperature=0.2,
        max_tokens=128,
        session_affinity_id="probe-repeat-" + uuid.uuid4().hex,
    ))
    await one_call(llm, builder, [], "在吗", tools, 32)
    history: list = []
    rows = []
    for query in questions[:turns]:
        row = await one_call(llm, builder, history, query, tools, 128)
        history.append(UserMessage(query))
        history.append(AssistantMessage(row["text_preview"] or "好。"))
        first_output = row["first_visible_text_ms"]
        if first_output is None:
            first_output = row["tool_call_ready_ms"]
        rows.append({
            "query": query,
            "first_output_ms": first_output,
            "first_visible_text_ms": row["first_visible_text_ms"],
            "stream_done_ms": row["stream_done_ms"],
            "cached_tokens": row["cached_tokens"],
            "input_tokens": row["input_tokens"],
            "tool_calls": [call["name"] for call in row["tool_calls"]],
            "text_preview": row["text_preview"],
        })
        print(
            f"turn {len(rows)} first={first_output}ms done={row['stream_done_ms']}ms "
            f"cached={row['cached_tokens']}/{row['input_tokens']}",
            flush=True,
        )
    samples = [row["first_output_ms"] for row in rows if row["first_output_ms"] is not None]
    return {
        "model": llm.config.model,
        "thinking": False,
        "discarded_warmup": "在吗",
        "samples": len(samples),
        "min_ms": min(samples) if samples else None,
        "p50_ms": _percentile(samples, 0.50),
        "p95_ms": _percentile(samples, 0.95),
        "max_ms": max(samples) if samples else None,
        "turns": rows,
    }


async def main_warm() -> None:
    load_env(ROOT / ".env")
    tools = tool_schemas()
    report = {
        "thinking_off": await run_warm_dialog(False, tools),
        "thinking_on": await run_warm_dialog(True, tools),
    }
    path = OUT.with_name("real_prompt_latency_warm.json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


async def main_repeat() -> None:
    load_env(ROOT / ".env")
    count = 8
    if "--repeat" in sys.argv:
        index = sys.argv.index("--repeat")
        if index + 1 < len(sys.argv):
            count = int(sys.argv[index + 1])
    report = await run_repeat(tool_schemas(), count)
    path = OUT.with_name("real_prompt_latency_repeat.json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"n={report['samples']} min={report['min_ms']} p50={report['p50_ms']} "
        f"p95={report['p95_ms']} max={report['max_ms']}",
        flush=True,
    )


if __name__ == "__main__":
    if "--repeat" in sys.argv:
        asyncio.run(main_repeat())
    elif "--warm" in sys.argv:
        asyncio.run(main_warm())
    else:
        asyncio.run(main())
