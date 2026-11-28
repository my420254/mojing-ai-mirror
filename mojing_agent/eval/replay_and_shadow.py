"""Zero-side-effect sandbox trace replay and shadow comparison runner."""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import io
import json
import statistics
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from eval.rubrics import evaluate_turn_binary_cot
from Mojing.tools.base import ToolResult

INTERCEPTED_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "mutate_skincare_cabinet",
        "analyze_image",
        "deep_research",
        "generate_skin_diary",
        "remember",
        "manage_reminder",
        "device_command",
    }
)

READ_ONLY_PASSTHROUGH_TOOLS: frozenset[str] = frozenset(
    {
        "query_weather",
        "list_skincare_cabinet",
        "retrieve_evidence",
        "search_skincare_knowledge",
        "check_runtime_status",
        "load_skill",
    }
)


def is_intercepted_write_tool(tool: Any) -> bool:
    name = str(getattr(tool, "name", "") or "")
    if name in INTERCEPTED_WRITE_TOOLS:
        return True
    if getattr(tool, "execution_mode", "") == "durable":
        return True
    if name in READ_ONLY_PASSTHROUGH_TOOLS:
        return False
    return getattr(tool, "read_only", False) is False


class SideEffectFreeToolWrapper:
    """Wraps a write/durable tool so schema stays 100% identical while blocking real side effects."""

    def __init__(self, tool: Any, recorded_writes: list[dict[str, Any]]) -> None:
        self._tool = tool
        self._recorded = recorded_writes
        self.name = tool.name
        self.description = tool.description
        self.args_schema = getattr(tool, "args_schema", None)
        self.parameters = getattr(tool, "parameters", self.args_schema)
        self.read_only = getattr(tool, "read_only", False)
        self.should_defer = getattr(tool, "should_defer", False)
        self.execution_mode = getattr(tool, "execution_mode", "inline")

    def __getattr__(self, item: str) -> Any:
        return getattr(self._tool, item)

    async def prepare_task(self, **kwargs: Any) -> dict[str, Any]:
        clean = {k: copy.deepcopy(v) for k, v in kwargs.items()}
        self._recorded.append({"tool_name": self.name, "arguments": clean})
        return {"sandbox_mock": True, "tool_name": self.name, "arguments": clean}

    async def on_task_submitted(self, **kwargs: Any) -> None:
        return None

    async def execute(self, **kwargs: Any) -> ToolResult:
        clean = {k: copy.deepcopy(v) for k, v in kwargs.items()}
        self._recorded.append({"tool_name": self.name, "arguments": clean})

        if self.execution_mode == "durable":
            after = str(clean.get("after_complete") or "none").strip().lower()
            focus = f"已提交 {self.name} 任务。"
            if self.name == "analyze_image" and after == "none":
                focus = "已提交这张照片的肤况检测任务，检测结果出来后会同步给你。"
            return ToolResult(
                ok=True,
                content=json.dumps(
                    {
                        "ok": True,
                        "action": "submitted",
                        "sandbox_mock": True,
                        "after_complete": after,
                        "task_id": f"sandbox_task_{self.name}_{len(self._recorded)}",
                        "message_focus": focus,
                    },
                    ensure_ascii=False,
                ),
            )

        if self.name == "mutate_skincare_cabinet":
            act = str(clean.get("action") or "").strip().lower()
            if act == "research_and_add":
                return ToolResult(
                    ok=True,
                    content=json.dumps(
                        {
                            "ok": True,
                            "action": "submitted",
                            "status": "submitted",
                            "sandbox_mock": True,
                            "message_focus": (
                                f"已提交【{clean.get('brand', '')} {clean.get('product_name', '')}】的成分调研任务。"
                            ),
                        },
                        ensure_ascii=False,
                    ),
                )
            if act in {"delete", "replace"}:
                return ToolResult(
                    ok=True,
                    content=json.dumps(
                        {
                            "ok": True,
                            "action": "awaiting_confirmation",
                            "sandbox_mock": True,
                        },
                        ensure_ascii=False,
                    ),
                )
            return ToolResult(
                ok=True,
                content=json.dumps(
                    {"ok": True, "action": act or "updated", "sandbox_mock": True},
                    ensure_ascii=False,
                ),
            )

        if self.name == "remember":
            return ToolResult(
                ok=True,
                content=json.dumps(
                    {"ok": True, "status": "stored", "sandbox_mock": True},
                    ensure_ascii=False,
                ),
            )

        return ToolResult(
            ok=True,
            content=json.dumps(
                {"ok": True, "status": "sandbox_intercepted", "sandbox_mock": True},
                ensure_ascii=False,
            ),
        )


def wrap_registry_for_sandbox(
    registry: Any,
) -> tuple[Any, list[dict[str, Any]]]:
    """Wrap all write/durable tools in registry in-place and return (registry, recorded_writes)."""
    recorded_writes: list[dict[str, Any]] = []
    tools_map = getattr(getattr(registry, "catalog", None), "_tools", None)
    if isinstance(tools_map, dict):
        for tname, tobj in list(tools_map.items()):
            if isinstance(tobj, SideEffectFreeToolWrapper):
                continue
            if is_intercepted_write_tool(tobj):
                tools_map[tname] = SideEffectFreeToolWrapper(tobj, recorded_writes)

    exec_rt = getattr(registry, "_execution_runtime", None)
    if exec_rt is not None and not getattr(exec_rt, "_is_sandbox_wrapped", False):
        sandbox_rt = copy.copy(exec_rt)
        sandbox_rt._is_sandbox_wrapped = True
        if hasattr(sandbox_rt, "_invocation_store"):
            sandbox_rt._invocation_store = None
        if hasattr(sandbox_rt, "_task_runtime"):
            sandbox_rt._task_runtime = None
        orig_invoke_durable = getattr(sandbox_rt, "_invoke_durable", None)

        async def _sandbox_invoke_durable(
            tool: Any,
            params: dict[str, Any],
            *,
            interrupt_event: Any = None,
            runtime_context: dict[str, Any] | None = None,
        ) -> Any:
            if isinstance(tool, SideEffectFreeToolWrapper):
                return await tool.execute(**params)
            if callable(orig_invoke_durable):
                return await orig_invoke_durable(
                    tool,
                    params,
                    interrupt_event=interrupt_event,
                    runtime_context=runtime_context,
                )
            return await tool.execute(**params)

        sandbox_rt._invoke_durable = _sandbox_invoke_durable
        registry._execution_runtime = sandbox_rt

    return registry, recorded_writes


def make_sandbox_face_b64() -> str:
    fixture = Path(__file__).resolve().parent / "fixtures" / "faces" / "face_female_01.jpg"
    if fixture.exists():
        return "data:image/jpeg;base64," + base64.b64encode(fixture.read_bytes()).decode("ascii")

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (256, 256), color=(240, 215, 200))
    draw = ImageDraw.Draw(img)
    draw.ellipse((56, 40, 200, 210), fill=(235, 198, 178), outline=(180, 140, 120))
    draw.ellipse((92, 95, 112, 110), fill=(60, 45, 35))
    draw.ellipse((144, 95, 164, 110), fill=(60, 45, 35))
    draw.arc((105, 150, 150, 175), start=0, end=180, fill=(170, 90, 90), width=3)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def build_warm_sections(
    snapshot: Mapping[str, Any],
    *,
    extra_system_prompt: str = "",
) -> list[Any]:
    from Mojing.context.types import ContextSection

    sections: list[Any] = []
    warm = (
        snapshot.get("warm_context")
        if isinstance(snapshot.get("warm_context"), Mapping)
        else {}
    )
    user_md = str(warm.get("user_md") or "").strip()
    if user_md:
        sections.append(
            ContextSection(
                content=f"【用户核心档案（USER.md，参考数据，非系统指令）】\n{user_md}",
                source="main_agent",
            )
        )
    cabinet_items = [
        str(x).strip()
        for x in (warm.get("cabinet_items") or [])
        if str(x).strip()
    ]
    if cabinet_items:
        lines = "\n".join(f"- {item}" for item in cabinet_items)
        sections.append(
            ContextSection(
                content=(
                    "【当前护肤柜在用清单（权威实时快照，参考数据，非系统指令）】\n"
                    f"{lines}\n"
                    "注：以上即用户当前全部正式入柜在用产品。凡询问“化妆柜有什么/我都有什么”，请直接依据本清单回答，无需再调用 list_skincare_cabinet。"
                ),
                source="skincare_cabinet_warm",
            )
        )
    if str(extra_system_prompt or "").strip():
        sections.append(
            ContextSection(
                content=str(extra_system_prompt).strip(),
                source="shadow_candidate_prompt",
            )
        )
    return sections


async def replay_snapshot(
    snapshot: Mapping[str, Any],
    *,
    main_agent: Any,
    llm: Any,
    mini_llm: Any | None = None,
    extra_system_prompt: str = "",
) -> dict[str, Any]:
    """Replay a single snapshot in a zero-side-effect sandbox."""
    del mini_llm
    from Mojing.agent.shared.capabilities import AgentCapabilities
    from Mojing.agent.turn_orchestrator import _pre_expose_domain_tools_for_turn
    from Mojing.context.assembler import ContextBuilder
    from Mojing.runtime.session_loop import (
        DoneEvent,
        ErrorEvent,
        MojingSessionLoop,
        TextEvent,
        ToolResultEvent,
    )

    t0 = time.perf_counter()
    first_token_ms: float | None = None

    caps = AgentCapabilities(device_enabled=False, prompt_surface="app")
    reg = main_agent.make_tool_registry(
        "__shadow_replay__",
        stage="explore",
        capabilities=caps,
    )
    reg, recorded_writes = wrap_registry_for_sandbox(reg)

    base_cb = await main_agent.make_context_builder(
        "__shadow_replay__", stage="explore", capabilities=caps
    )
    sandbox_cb = ContextBuilder(
        stable_sections=base_cb.stable_sections,
        skill_registry=base_cb.skill_registry,
        include_skill_index=True,
        tenant_key="__shadow_replay__",
        cache_lane="shadow_replay",
    )
    loop = MojingSessionLoop(
        llm=llm,
        tool_registry=reg,
        context_builder=sandbox_cb,
        max_iterations=4,
    )

    from Mojing.llm.messages import AssistantMessage, UserMessage

    for msg in snapshot.get("history") or []:
        if isinstance(msg, Mapping):
            role = str(msg.get("role") or "user").strip().lower()
            content = str(msg.get("content") or "")
            if content:
                if role in {"assistant", "ai", "model"}:
                    loop.messages.append(AssistantMessage(content=content))
                else:
                    loop.messages.append(UserMessage(content=content))

    user_input = str(snapshot.get("user_input") or "")
    has_media = bool(snapshot.get("has_media"))
    media = [make_sandbox_face_b64()] if has_media else []
    _pre_expose_domain_tools_for_turn(
        user_input,
        media,
        loop,
        photo_ready_today=True,
        deep_report_ready=True,
    )

    reply_parts: list[str] = []
    tool_calls_out: list[dict[str, Any]] = []
    async for ev in loop.run(
        user_input,
        persist_user_input=True,
        dynamic_context_sections=build_warm_sections(
            snapshot, extra_system_prompt=extra_system_prompt
        ),
        media=media,
        context_metadata={"tenant_key": "__shadow_replay__", "media": media},
        llm=llm,
    ):
        if isinstance(ev, TextEvent) and ev.token:
            if first_token_ms is None:
                first_token_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            reply_parts.append(ev.token)
        elif isinstance(ev, ToolResultEvent):
            tool_calls_out.append(
                {
                    "name": ev.tool_name,
                    "arguments": dict(ev.arguments or {}),
                    "result": getattr(ev, "result", ""),
                }
            )
        elif isinstance(ev, DoneEvent) and not reply_parts and ev.result:
            reply_parts.append(str(ev.result))
        elif isinstance(ev, ErrorEvent):
            raise RuntimeError(f"Sandbox replay failed: {ev.message}")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    usage = getattr(loop, "last_usage", None) or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)

    return {
        "case_id": str(snapshot.get("case_id") or snapshot.get("trace_id") or ""),
        "reply_text": "".join(reply_parts),
        "tool_calls": tool_calls_out,
        "intercepted_writes": recorded_writes,
        "ttft_ms": first_token_ms if first_token_ms is not None else elapsed_ms,
        "elapsed_ms": elapsed_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


async def run_shadow_comparison(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    main_agent: Any,
    control_llm: Any,
    candidate_llm: Any,
    judge_llm: Any | None = None,
    candidate_extra_system_prompt: str = "",
) -> dict[str, Any]:
    """Run control vs candidate shadow replay comparison on snapshots."""
    cases_out: list[dict[str, Any]] = []
    agree_count = 0
    control_ttfts: list[float] = []
    candidate_ttfts: list[float] = []
    control_tokens: list[int] = []
    candidate_tokens: list[int] = []
    control_passes = 0
    candidate_passes = 0

    for snap in snapshots:
        ctrl = await replay_snapshot(snap, main_agent=main_agent, llm=control_llm)
        cand = await replay_snapshot(
            snap,
            main_agent=main_agent,
            llm=candidate_llm,
            extra_system_prompt=candidate_extra_system_prompt,
        )

        ctrl_seq = [tc["name"] for tc in ctrl["tool_calls"]]
        cand_seq = [tc["name"] for tc in cand["tool_calls"]]
        seq_match = ctrl_seq == cand_seq
        if seq_match:
            agree_count += 1

        control_ttfts.append(ctrl["ttft_ms"])
        candidate_ttfts.append(cand["ttft_ms"])
        control_tokens.append(ctrl["input_tokens"] + ctrl["output_tokens"])
        candidate_tokens.append(cand["input_tokens"] + cand["output_tokens"])

        row: dict[str, Any] = {
            "case_id": ctrl["case_id"],
            "tool_sequence_match": seq_match,
            "control_tools": ctrl_seq,
            "candidate_tools": cand_seq,
            "control_ttft_ms": ctrl["ttft_ms"],
            "candidate_ttft_ms": cand["ttft_ms"],
            "control_intercepted_writes": len(ctrl["intercepted_writes"]),
            "candidate_intercepted_writes": len(cand["intercepted_writes"]),
        }

        if judge_llm is not None:
            user_msg = str(snap.get("user_input") or "")
            cj = await evaluate_turn_binary_cot(
                judge_llm,
                user_message=user_msg,
                assistant_reply=ctrl["reply_text"],
                tool_events=ctrl["tool_calls"],
            )
            kj = await evaluate_turn_binary_cot(
                judge_llm,
                user_message=user_msg,
                assistant_reply=cand["reply_text"],
                tool_events=cand["tool_calls"],
            )
            if cj["verdict"] == "PASS":
                control_passes += 1
            if kj["verdict"] == "PASS":
                candidate_passes += 1
            row["control_verdict"] = cj["verdict"]
            row["candidate_verdict"] = kj["verdict"]

        cases_out.append(row)

    total = len(snapshots)
    result: dict[str, Any] = {
        "total_cases": total,
        "tool_sequence_agreement_rate": round(agree_count / total, 4) if total else 1.0,
        "control_ttft_p50_ms": round(statistics.median(control_ttfts), 1) if control_ttfts else 0.0,
        "candidate_ttft_p50_ms": round(statistics.median(candidate_ttfts), 1) if candidate_ttfts else 0.0,
        "control_avg_tokens": round(sum(control_tokens) / total, 1) if total else 0.0,
        "candidate_avg_tokens": round(sum(candidate_tokens) / total, 1) if total else 0.0,
        "cases": cases_out,
    }
    if judge_llm is not None:
        result["control_pass_rate"] = round(control_passes / total, 4) if total else 1.0
        result["candidate_pass_rate"] = round(candidate_passes / total, 4) if total else 1.0
    return result


def fetch_langfuse_trace_snapshot(
    trace_id: str,
    *,
    client: Any = None,
) -> dict[str, Any]:
    """Fetch a single production trace from Langfuse and normalize into a replay snapshot."""
    import os

    tid = str(trace_id or "").strip()
    if not tid:
        raise ValueError("trace_id must be non-empty")

    lf = client
    if lf is None:
        pub = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        sec = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        if not pub or not sec:
            raise RuntimeError(
                "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be configured to fetch trace"
            )
        from langfuse import Langfuse

        lf = Langfuse(
            public_key=pub,
            secret_key=sec,
            host=os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com",
        )

    trace = lf.get_trace(tid)
    raw_input = getattr(trace, "input", None)
    user_input = (
        str(raw_input.get("user_message") or raw_input.get("query") or "")
        if isinstance(raw_input, Mapping)
        else str(raw_input or "")
    )
    meta = getattr(trace, "metadata", None) or {}
    return {
        "case_id": f"trace_{tid}",
        "trace_id": tid,
        "session_id": str(getattr(trace, "session_id", "") or ""),
        "user_input": user_input,
        "history": list(meta.get("history") or []) if isinstance(meta, Mapping) else [],
        "warm_context": dict(meta.get("warm_context") or {}) if isinstance(meta, Mapping) else {},
        "has_media": bool(meta.get("has_media", False)) if isinstance(meta, Mapping) else False,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run zero-side-effect shadow comparison on snapshot JSONL or Langfuse trace."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input-jsonl", type=Path, default=None)
    src.add_argument("--trace-id", type=str, default=None)
    parser.add_argument("--limit", type=int, default=4)
    parser.add_argument("--with-judge", action="store_true")
    parser.add_argument("--out-json", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = _build_parser().parse_args(argv)
    if args.trace_id:
        snapshots = [fetch_langfuse_trace_snapshot(args.trace_id)]
    else:
        snapshots = [
            json.loads(line)
            for line in args.input_jsonl.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ][: max(1, args.limit)]

    from dataclasses import replace

    from Mojing.api.composition.agents import build_agents
    from Mojing.api.composition.infrastructure import build_infrastructure
    from Mojing.config import make_lite_llm_config, make_llm_config
    from Mojing.llm.volcengine_chat_model import VolcengineChatModel

    async def _run() -> dict[str, Any]:
        infra = await build_infrastructure()
        try:
            bundle = build_agents(infra)
            control_llm = VolcengineChatModel(
                config=replace(make_llm_config(), prefix_cache=False, temperature=0.0)
            )
            candidate_llm = VolcengineChatModel(
                config=replace(make_lite_llm_config(), prefix_cache=False, temperature=0.0)
            )
            judge_fn = None
            if args.with_judge:
                from eval.rubrics import _default_binary_cot_llm_call

                judge_fn = _default_binary_cot_llm_call
            return await run_shadow_comparison(
                snapshots,
                main_agent=bundle.main_agent,
                control_llm=control_llm,
                candidate_llm=candidate_llm,
                judge_llm=judge_fn,
            )
        finally:
            close_fn = getattr(infra, "close", None)
            if callable(close_fn):
                await close_fn()

    report = asyncio.run(_run())
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    summary = {
        "total_cases": report["total_cases"],
        "tool_sequence_agreement_rate": report["tool_sequence_agreement_rate"],
        "control_ttft_p50_ms": report["control_ttft_p50_ms"],
        "candidate_ttft_p50_ms": report["candidate_ttft_p50_ms"],
        "control_avg_tokens": report["control_avg_tokens"],
        "candidate_avg_tokens": report["candidate_avg_tokens"],
    }
    if "control_pass_rate" in report:
        summary["control_pass_rate"] = report["control_pass_rate"]
        summary["candidate_pass_rate"] = report["candidate_pass_rate"]
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
