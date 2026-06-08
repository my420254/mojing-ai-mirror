#!/usr/bin/env python3
"""交互式查看 Agent 对话追踪日志 (agent.trace.jsonl)。

用法:
  python3 script/view_trace_log.py
  python3 script/view_trace_log.py --date 2026-06-03
  python3 script/view_trace_log.py --file logs/2026-06-03/agent.trace.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]

SEGMENT_LABELS = {
    "opener": "口播 opener",
    "main": "主轮 main",
    "internal_photo": "拍照回图 internal_photo",
    "volcano_forward": "火山 SSE volcano_forward",
    "volcano_forward_error": "火山错误",
}


@dataclass
class Conversation:
    trace_id: str
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def start_ms(self) -> int:
        for ev in self.events:
            if ev.get("event") == "turn_start":
                return int(ev.get("ts_ms") or 0)
        return int(self.events[0].get("ts_ms") or 0) if self.events else 0

    @property
    def device_id(self) -> str:
        for ev in self.events:
            if ev.get("event") == "turn_start":
                return str(ev.get("device_id") or "-")
        return "-"

    @property
    def session_key(self) -> str:
        for ev in self.events:
            if ev.get("event") == "turn_start":
                return str(ev.get("session_key") or "-")
        return "-"

    @property
    def user_preview(self) -> str:
        for ev in self.events:
            if ev.get("event") == "user_message":
                text = str(ev.get("text") or "")
                return text[:80] + ("..." if len(text) > 80 else "")
        return ""

    @property
    def react_rounds(self) -> int:
        return sum(1 for ev in self.events if ev.get("event") == "assistant_turn")

    @property
    def tool_count(self) -> int:
        return sum(1 for ev in self.events if ev.get("event") == "tool_call")

    @property
    def volcano_tts_chars(self) -> int:
        return len(build_volcano_timeline(self.events))


def load_trace_file(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not path.is_file():
        return events
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as exc:
                print(f"[warn] {path}:{line_no} JSON 解析失败: {exc}", file=sys.stderr)
    return events


def group_conversations(events: list[dict[str, Any]]) -> list[Conversation]:
    by_id: dict[str, Conversation] = {}
    order: list[str] = []
    for ev in events:
        event_type = ev.get("event")
        if event_type == "logger_ready":
            continue
        tid = str(ev.get("trace_id") or "").strip()
        if not tid:
            continue
        if tid not in by_id:
            by_id[tid] = Conversation(trace_id=tid)
            order.append(tid)
        by_id[tid].events.append(ev)
    return [by_id[tid] for tid in order]


def format_ts(ms: int, *, with_ms: bool = True) -> str:
    if not ms:
        return "-"
    import datetime

    dt = datetime.datetime.fromtimestamp(ms / 1000)
    if with_ms:
        return dt.strftime("%H:%M:%S.") + f"{int(ms % 1000):03d}"
    return dt.strftime("%H:%M:%S")


def format_delta(base_ms: int, ts_ms: int) -> str:
    if not base_ms or not ts_ms:
        return ""
    delta = (ts_ms - base_ms) / 1000.0
    sign = "+" if delta >= 0 else ""
    return f" ({sign}{delta:.3f}s)"


def _parse_tool_result_json(preview: str) -> dict[str, Any]:
    text = (preview or "").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _build_photo_pipeline(conv: Conversation) -> list[dict[str, Any]]:
    """从 trace 事件还原拍照链路时间线。"""
    rows: list[dict[str, Any]] = []
    start = conv.start_ms

    for ev in conv.events:
        ts = int(ev.get("ts_ms") or 0)
        et = ev.get("event")

        if et == "tool_call" and ev.get("tool_name") == "device_command":
            args = ev.get("arguments") or {}
            if args.get("command") == "capture_photo":
                rows.append({
                    "ts_ms": ts,
                    "step": "tool_call · device_command(capture_photo)",
                    "detail": f"params={args.get('params')}",
                })

        if et == "tool_result" and ev.get("tool_name") == "device_command":
            payload = _parse_tool_result_json(str(ev.get("result_preview") or ""))
            if payload.get("command") == "capture_photo" or payload.get("action") in {
                "dispatched",
                "photo_ready",
                "photo_pending",
            }:
                action = payload.get("action") or "?"
                photo_url = str(payload.get("photoUrl") or "").strip()
                photo_id = payload.get("photoId") or payload.get("photo_id")
                cap_id = payload.get("captureRequestId")
                got_image = bool(photo_url) and action == "photo_ready"
                rows.append({
                    "ts_ms": ts,
                    "step": f"tool_result · capture_photo → {action}",
                    "detail": (
                        f"photo_id={photo_id} captureRequestId={cap_id} "
                        f"has_photoUrl={'是' if photo_url else '否'}"
                    ),
                    "got_image": got_image,
                    "action": action,
                })

        if et == "tool_call" and ev.get("tool_name") == "analyze_image":
            rows.append({
                "ts_ms": ts,
                "step": "tool_call · analyze_image（分析入队）",
                "detail": str(ev.get("arguments") or ""),
            })

        if et == "tool_result" and ev.get("tool_name") == "analyze_image":
            payload = _parse_tool_result_json(str(ev.get("result_preview") or ""))
            rows.append({
                "ts_ms": ts,
                "step": "tool_result · analyze_image",
                "detail": f"action={payload.get('action')} status={payload.get('status')}",
            })

        if et == "internal_photo":
            rows.append({
                "ts_ms": ts,
                "step": "internal_photo_reply 开始（photo_ready 后内轮）",
                "detail": (
                    f"photo_id={ev.get('photo_id')} "
                    f"capture_request_id={ev.get('capture_request_id')}"
                ),
                "got_image": True,
            })

        if et == "turn_end":
            action = str(ev.get("capture_photo_action") or "")
            if action:
                rows.append({
                    "ts_ms": ts,
                    "step": "turn_end · capture_photo_action",
                    "detail": action,
                    "got_image": action == "photo_ready",
                    "action": action,
                })

    rows.sort(key=lambda r: r["ts_ms"])
    for row in rows:
        row["delta"] = format_delta(start, row["ts_ms"])
    return rows


def _print_photo_pipeline(conv: Conversation) -> None:
    rows = _build_photo_pipeline(conv)
    print(f"\n{'-' * 72}")
    print("拍照 / 图片链路时间线（相对对话开始）")
    if not rows:
        print("  （本波未触发 capture_photo / analyze_image / internal_photo）")
        return

    last_action = None
    got_image = False
    analyzed = False
    for row in rows:
        flag = ""
        if row.get("got_image"):
            flag = "  [已拿到图]"
            got_image = True
        if "analyze_image" in row.get("step", ""):
            analyzed = True
        print(f"  [{format_ts(row['ts_ms'])}{row.get('delta', '')}] {row['step']}")
        if row.get("detail"):
            print(f"      {row['detail']}")
        if row.get("action"):
            last_action = row["action"]

    print(f"\n  小结: 工具层拿到 photoUrl={'是' if got_image else '否'}"
          f"  末态 action={last_action or '—'}  是否调用 analyze_image={'是' if analyzed else '否'}")
    if last_action == "dispatched":
        print("  ⚠ dispatched 只表示离线 runner mock 或旧日志里的拍照已下发；真实线上 tool 会先等待回图窗口")
    elif last_action == "photo_pending":
        print("  ⚠ photo_pending：等图超时，未在同一轮拿到 photoUrl（可能晚到或未回图）")
    elif last_action == "photo_ready" and not analyzed:
        print("  ⚠ photo_ready 但未看到 analyze_image，分析可能未触发或发生在后续系统激活轮")


def build_volcano_timeline(events: list[dict[str, Any]]) -> str:
    """按时间顺序拼接 volcano_forward chunk（最接近硬件听到的 TTS）。"""
    parts: list[str] = []
    for ev in events:
        if ev.get("event") != "sse_chunk":
            continue
        if ev.get("segment") != "volcano_forward":
            continue
        token = str(ev.get("token") or "")
        if token:
            parts.append(token)
    return "".join(parts)


def _aggregate_sse_chunks(
    events: list[dict[str, Any]],
    *,
    segment_filter: str | None = None,
) -> list[dict[str, Any]]:
    """按 segment + react_iter 拼接 sse_chunk。"""
    buckets: dict[tuple[str, int], list[str]] = defaultdict(list)
    for ev in events:
        if ev.get("event") != "sse_chunk":
            continue
        segment = str(ev.get("segment") or "main")
        if segment_filter and segment != segment_filter:
            continue
        token = str(ev.get("token") or "")
        if not token:
            continue
        key = (segment, int(ev.get("react_iter") or 0))
        buckets[key].append(token)
    rows: list[dict[str, Any]] = []
    for (segment, react_iter), parts in sorted(buckets.items()):
        text = "".join(parts)
        rows.append({
            "segment": segment,
            "react_iter": react_iter,
            "text": text,
            "chars": len(text),
        })
    return rows


def _assistant_turn_by_iter(events: list[dict[str, Any]]) -> dict[int, str]:
    out: dict[int, str] = {}
    for ev in events:
        if ev.get("event") != "assistant_turn":
            continue
        react_iter = int(ev.get("react_iter") or 0)
        out[react_iter] = str(ev.get("text") or "")
    return out


def _normalize_compare_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").strip()


def _texts_equal(a: str, b: str) -> bool:
    return _normalize_compare_text(a) == _normalize_compare_text(b)


def _print_volcano_summary(conv: Conversation) -> None:
    timeline = build_volcano_timeline(conv.events)
    if not timeline:
        print("\n[火山口播] 本波无 sse_chunk(volcano_forward)，可能为旧日志或非 SSE 入口")
        return

    print(f"\n{'-' * 72}")
    print("火山完整口播（volcano_forward 按时间拼接，应与硬件 TTS/字幕最接近）")
    print(f"  总字数: {len(timeline)}")
    print(f"\n{timeline}")

    by_iter = _aggregate_sse_chunks(conv.events, segment_filter="volcano_forward")
    assistant = _assistant_turn_by_iter(conv.events)
    if by_iter:
        print(f"\n{'-' * 72}")
        print("分段口播（volcano_forward · 按 react_iter）")
        for row in by_iter:
            react_iter = row["react_iter"]
            seg_label = SEGMENT_LABELS.get(row["segment"], row["segment"])
            print(f"\n  [{seg_label} iter={react_iter}] ({row['chars']} chars)")
            print(f"  {row['text']}")
            model_text = assistant.get(react_iter, "")
            if model_text and not _texts_equal(model_text, row["text"]):
                print("  ⚠ ReAct assistant_turn 与 volcano_forward 不一致（可能被截断/打断或仅部分 token 送出）")
                print(f"  · assistant_turn ({len(model_text)} chars): {model_text[:200]}...")
                if len(model_text) > 200:
                    print("    ...")

    other_segments = _aggregate_sse_chunks(conv.events)
    non_volcano = [r for r in other_segments if r["segment"] != "volcano_forward"]
    if non_volcano:
        print(f"\n{'-' * 72}")
        print("其他 segment（Agent 内部流，通常与 volcano_forward 重复，仅供对照）")
        for row in non_volcano:
            seg_label = SEGMENT_LABELS.get(row["segment"], row["segment"])
            label = f"{seg_label} iter={row['react_iter']}"
            print(f"\n  [{label}] ({row['chars']} chars)")
            print(f"  {row['text']}")


def print_conversation(conv: Conversation) -> None:
    sep = "=" * 72
    print(sep)
    print(f"trace_id: {conv.trace_id}")
    print(f"device_id: {conv.device_id}  session: {conv.session_key}")
    volcano_chars = conv.volcano_tts_chars
    print(
        f"开始: {format_ts(conv.start_ms)}  ReAct轮次: {conv.react_rounds}  "
        f"工具调用: {conv.tool_count}  火山口播字数: {volcano_chars}"
    )
    print(sep)

    start_ms = conv.start_ms

    for ev in conv.events:
        et = ev.get("event")
        ts_ms = int(ev.get("ts_ms") or 0)
        ts = format_ts(ts_ms) + format_delta(start_ms, ts_ms)

        if et == "sse_chunk":
            continue

        if et == "user_message":
            print(f"\n[{ts}] 用户")
            print(ev.get("text") or "")
            continue

        if et == "opener_text" or (et == "agent_text" and ev.get("segment") == "opener"):
            print(f"\n[{ts}] Agent · opener")
            print(ev.get("text") or "")
            continue

        if et == "assistant_turn":
            react_iter = ev.get("react_iter")
            tools = ev.get("tool_names") or []
            print(f"\n[{ts}] Agent · ReAct 第 {react_iter} 轮 (assistant_turn 汇总)")
            print(ev.get("text") or "(无口播)")
            if tools:
                print(f"  → 计划调用工具: {', '.join(tools)}")
            vf_rows = _aggregate_sse_chunks(
                conv.events,
                segment_filter="volcano_forward",
            )
            for row in vf_rows:
                if row["react_iter"] == react_iter:
                    if not _texts_equal(row["text"], str(ev.get("text") or "")):
                        print(f"  → 同轮 volcano_forward ({row['chars']} chars):")
                        print(f"    {row['text']}")
                    break
            continue

        if et == "tool_call":
            print(f"\n[{ts}] 工具调用 · {ev.get('tool_name')}")
            args = ev.get("arguments")
            if args:
                print(f"  参数: {json.dumps(args, ensure_ascii=False)}")
            continue

        if et == "tool_result":
            print(f"\n[{ts}] 工具返回 · {ev.get('tool_name')} ({ev.get('source')})")
            if ev.get("action"):
                print(f"  action: {ev.get('action')}")
            print(ev.get("result_preview") or "")
            continue

        if et == "internal_photo":
            print(f"\n[{ts}] 子流程 · 拍照回图 internal_photo_reply")
            print(
                f"  photo_id={ev.get('photo_id')} "
                f"capture_request_id={ev.get('capture_request_id')}"
            )
            continue

        if et == "turn_start":
            print(
                f"\n[{ts}] 对话开始 entrypoint={ev.get('entrypoint')} "
                f"surface={ev.get('prompt_surface')} "
                f"capture_photo={ev.get('capture_photo_enabled')}"
            )
            continue

        if et == "turn_end":
            print(
                f"\n[{ts}] 对话结束 reply_chars={ev.get('reply_chars')} "
                f"opener_chars={ev.get('opener_chars')} "
                f"capture_photo_action={ev.get('capture_photo_action')}"
            )
            if ev.get("error"):
                print(f"  error: {ev.get('error')}")
            continue

        if et == "agent_text":
            print(f"\n[{ts}] Agent · {ev.get('segment')}")
            print(ev.get("text") or "")
            continue

    _print_photo_pipeline(conv)
    _print_volcano_summary(conv)
    print(sep)


def list_trace_files(logs_root: Path, day: str | None) -> list[Path]:
    if day:
        candidate = logs_root / day / "agent.trace.jsonl"
        return [candidate] if candidate.is_file() else []
    files = sorted(logs_root.glob("*/agent.trace.jsonl"), reverse=True)
    return [f for f in files if f.is_file()]


def pick_trace_file(logs_root: Path, day: str | None, explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit)
        return path if path.is_file() else None
    files = list_trace_files(logs_root, day)
    if not files:
        return None
    if len(files) == 1:
        return files[0]
    print("可选日志文件:")
    for idx, path in enumerate(files, 1):
        print(f"  [{idx}] {path}")
    while True:
        raw = input("选择序号 (回车=最新): ").strip()
        if not raw:
            return files[0]
        if raw.isdigit() and 1 <= int(raw) <= len(files):
            return files[int(raw) - 1]
        print("无效序号，请重试。")


def interactive_loop(
    conversations: list[Conversation],
    *,
    trace_path: Path,
) -> str | None:
    """返回 'quit' 退出，'reload' 表示需要重新加载。"""
    if not conversations:
        print("未找到任何对话 (turn_start)。请先复现问题并确认 agent.trace.jsonl 有写入。")
        return None

    while True:
        print("\n" + "=" * 72)
        print(f"共 {len(conversations)} 波对话  文件: {trace_path}\n")
        for idx, conv in enumerate(conversations, 1):
            tts = conv.volcano_tts_chars
            tts_tag = f"tts={tts}" if tts else "tts=—"
            photo_rows = _build_photo_pipeline(conv)
            photo_tag = "—"
            if photo_rows:
                last = photo_rows[-1]
                act = last.get("action") or ""
                if act == "photo_ready":
                    photo_tag = "图✓"
                elif act == "photo_pending":
                    photo_tag = "图超时"
                elif any("analyze_image" in r.get("step", "") for r in photo_rows):
                    photo_tag = "分析"
            print(
                f"  [{idx:>3}] {format_ts(conv.start_ms)}  device={conv.device_id:<6} "
                f"react={conv.react_rounds} tools={conv.tool_count} {tts_tag:<10} "
                f"photo={photo_tag:<6} {conv.user_preview}"
            )
        print("\n输入序号查看详情，q 退出，r 重新加载日志")
        choice = input("> ").strip().lower()
        if choice in {"q", "quit", "exit"}:
            return "quit"
        if choice == "r":
            return "reload"
        if not choice.isdigit():
            print("请输入数字序号。")
            continue
        num = int(choice)
        if num < 1 or num > len(conversations):
            print("序号超出范围。")
            continue
        print_conversation(conversations[num - 1])


def main() -> int:
    parser = argparse.ArgumentParser(description="查看 Agent 对话追踪日志")
    parser.add_argument("--date", help="日志日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--file", help="直接指定 agent.trace.jsonl 路径")
    parser.add_argument("--logs-root", default=str(PROJECT_ROOT / "logs"), help="logs 根目录")
    args = parser.parse_args()

    logs_root = Path(args.logs_root)
    day = args.date or date.today().isoformat()
    trace_path = pick_trace_file(logs_root, None if args.file else day, args.file)

    if trace_path is None:
        print(f"找不到追踪日志。期望路径类似: {logs_root}/<日期>/agent.trace.jsonl", file=sys.stderr)
        return 1

    def reload() -> list[Conversation]:
        print(f"\n重新读取: {trace_path}")
        return group_conversations(load_trace_file(trace_path))

    print(f"读取: {trace_path}")
    conversations = reload()

    while True:
        action = interactive_loop(conversations, trace_path=trace_path)
        if action == "reload":
            conversations = reload()
            continue
        if action == "quit":
            break
        reload_prompt = input("\n是否重新加载日志文件? [y/N] ").strip().lower()
        if reload_prompt == "y":
            conversations = reload()
            continue
        break

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
