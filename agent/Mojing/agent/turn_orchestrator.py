"""Mojing 自研主对话前置分流路由器与 MojingSessionLoop 单轮编排中枢。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from loguru import logger

from Mojing.agent.router import (
    RouteLane,
    aclassify_turn_intent_detailed,
    classify_turn_intent_with_context,
)
from Mojing.infra.llm_obs import observe_tool, record_turn_span
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    UserMessage,
    SystemMessage,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.memory.product_recall import resolve_past_product_reply
from Mojing.runtime.session_loop import (
    DoneEvent,
    ErrorEvent,
    TextEvent,
    ToolResultEvent,
    build_user_content,
)
from Mojing.tools.weather import (
    reset_turn_authorized_location,
    set_turn_authorized_location,
)

_NEGATIVE_OR_CAUTION_RE = re.compile(
    r"(未|没|没有|没能|未能|暂未|尚未|不能|无法|失败|出错|异常|不要说|别说|切勿|严禁|停止|拦截|驳回|不是)"
)
_POSITIVE_CLAIM_PATTERNS = (
    re.compile(
        r"(?:已经|已为你|已帮您|已帮你|已成功|正式|完成|成功|刚刚|这就|已).{0,10}(?:生成|入柜|加入|写入|保存|提交|转接|安排|设好|创建|发送|取消)"
    ),
    re.compile(
        r"(?:生成好了|生成完毕|写好了|加入护肤柜|入柜成功|提交成功|转接成功|安排好了)"
    ),
)
_META_GUIDANCE_SEGMENT_RE = re.compile(
    r"(?:不要说|别说|严禁|切勿|注意不要|请不要|请勿重复调用|直接根据上一次|工具\s*`[^`]+`\s*已使用相同参数执行过)[^。！？!\n；;]*[。！？!\n；;]?"
)
_TOOL_FALLBACK_COPY: dict[str, str] = {
    "notify_skin_diary_chat": "肌肤日记这次还没有提交或生成成功，请稍后再试。",
    "generate_skin_diary": "肌肤日记这次还没有生成或保存成功，请稍后再试。",
    "deep_report_chat": "深度分析报告这次还没有提交成功，请稍后再试。",
    "deep_research": "深度分析报告这次还没有提交成功，请稍后再试。",
    "confirm_skincare_cabinet_record": "护肤柜这次还没有写入成功，请稍后再试。",
    "research_skincare_product": "产品调研这次还没有提交成功，请稍后再试。",
    "cron_schedule": "定时提醒这次还没有设置成功，请稍后再试。",
    "cron_add_once": "定时提醒这次还没有设置成功，请稍后再试。",
    "cron_add_interval": "定时提醒这次还没有设置成功，请稍后再试。",
    "cron_add_cron": "定时提醒这次还没有设置成功，请稍后再试。",
    "cron_remove": "定时提醒这次还没有取消成功，请确认任务编号后再试。",
}


def parse_tool_outcome(tool_name: str, raw_content: Any) -> dict[str, Any]:
    """从工具返回的原始文本或字典中解析标准化结构化结果字段，供终态事实性校验使用。"""
    name = str(tool_name or "").strip()
    if isinstance(raw_content, Mapping):
        parsed = dict(raw_content)
    else:
        text = str(raw_content or "").strip()
        parsed = None
        if text.startswith("{"):
            try:
                obj, _ = json.JSONDecoder().raw_decode(text)
                if isinstance(obj, Mapping):
                    parsed = dict(obj)
            except (TypeError, json.JSONDecodeError):
                parsed = None
        if parsed is None:
            try:
                obj = json.loads(text) if text else {}
                parsed = dict(obj) if isinstance(obj, Mapping) else {"raw": text}
            except (TypeError, json.JSONDecodeError):
                ok_val = not text.startswith("Error:")
                parsed = {"ok": ok_val, "raw": text}
                if not ok_val:
                    parsed["error"] = text
    if name and not parsed.get("tool_name"):
        parsed["tool_name"] = name
    return parsed


_STATUS_QUERY_TOOLS = frozenset({"check_runtime_status"})


def _is_unsuccessful_outcome(outcome: Mapping[str, Any]) -> bool:
    if outcome.get("ok") is False:
        return True
    tool_name = str(outcome.get("tool_name") or outcome.get("name") or "").strip()
    # 状态查询只读工具（如 check_runtime_status）自身执行成功（ok=True）时，
    # 其返回体里可能携带历史旧任务的 terminal status（例如 "failed"），绝不能把查出的历史失败混同为本轮工具调用出错。
    if outcome.get("ok") is True and tool_name in _STATUS_QUERY_TOOLS:
        return False
    action = str(outcome.get("action") or "").strip().lower()
    if action in {"blocked", "deferred", "failed", "error", "no_change"}:
        return True
    status = str(outcome.get("status") or "").strip().lower()
    if status in {"failed", "error"}:
        return True
    reason = (
        str(outcome.get("reason") or outcome.get("error_code") or "").strip().lower()
    )
    return reason.endswith(("_failed", "_error"))


def _collect_unresolved_failures(
    tool_outcomes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    unresolved: list[dict[str, Any]] = []
    by_tool: dict[str, dict[str, Any] | None] = {}
    unnamed: list[dict[str, Any]] = []
    for raw in tool_outcomes:
        item = dict(raw)
        name = str(item.get("tool_name") or item.get("name") or "").strip()
        failed = _is_unsuccessful_outcome(item)
        if name:
            by_tool[name] = item if failed else None
        elif failed:
            unnamed.append(item)
    for item in by_tool.values():
        if item is not None:
            unresolved.append(item)
    unresolved.extend(unnamed)
    return unresolved


def _has_positive_completion_claim(text: str) -> bool:
    for clause in re.split(r"[。！？!\n；;，,（）()]+", str(text or "")):
        part = clause.strip()
        if not part:
            continue
        if any(
            pat.search(part) for pat in _POSITIVE_CLAIM_PATTERNS
        ) and not _NEGATIVE_OR_CAUTION_RE.search(part):
            return True
    return False


def _build_safe_failure_copy(outcome: Mapping[str, Any]) -> str:
    tool_name = str(outcome.get("tool_name") or outcome.get("name") or "").strip()
    reason = str(outcome.get("reason") or "").strip()
    if reason in {
        "duplicate_tool_invocation_in_turn",
        "turn_max_tool_calls_exceeded",
        "ping_pong_tool_oscillation",
    }:
        return _TOOL_FALLBACK_COPY.get(tool_name, "这次操作还没有执行成功，请稍后再试。")
    raw_focus = str(outcome.get("message_focus") or "").strip()
    cleaned = _META_GUIDANCE_SEGMENT_RE.sub("", raw_focus).strip(" ，,；;。")
    if cleaned and not _has_positive_completion_claim(cleaned):
        return cleaned if cleaned.endswith(("。", "！", "？")) else f"{cleaned}。"
    return _TOOL_FALLBACK_COPY.get(tool_name, "这次操作还没有执行成功，请稍后再试。")


def verify_turn_factuality(
    reply_text: str,
    tool_outcomes: Sequence[Mapping[str, Any]],
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """对照本轮各工具最终结构化执行状态校验大模型回复，拦截“未调用成功却口头宣称已完成”的幻觉回复。"""
    failures = _collect_unresolved_failures(tool_outcomes)
    if not failures or not _has_positive_completion_claim(reply_text):
        return True, None, None
    primary = failures[-1]
    return False, _build_safe_failure_copy(primary), primary


_WEATHER_QUERY_WORDS = ("天气", "气温", "几度", "紫外线", "下雨", "温度")
_WEATHER_FOLLOWUP_TIME_WORDS = (
    "后天",
    "大后天",
    "明天",
    "今天",
    "周末",
    "下周",
    "未来几天",
    "这几天",
    "这两天",
    "接下来",
)
_WEATHER_HISTORY_HINTS = (
    "天气",
    "气温",
    "紫外线",
    "下雨",
    "小雪",
    "中雨",
    "大雨",
    "多云",
    "阴",
    "晴",
    "℃",
    "°C",
)
_WEATHER_NEXT_DAYS_WORDS = (
    "后天",
    "大后天",
    "未来",
    "这几天",
    "这两天",
    "周末",
    "下周",
    "接下来",
)
_WEATHER_EXCLUDE_WORDS = (
    "护肤",
    "化妆柜",
    "护肤柜",
    "产品",
    "日记",
    "报告",
    "建议",
    "用什么",
    "涂什么",
    "步骤",
)
_CITY_PAT = re.compile(
    r"([\u4e00-\u9fa5]{2,8}?)(?:今天|明天|后天|现在|当前|最近|的)?(?:天气|气温|几度|紫外线|下雨)"
)
_NON_CITY_PREFIXES = {
    "今天",
    "明天",
    "后天",
    "现在",
    "当前",
    "最近",
    "这里",
    "那边",
    "当地",
    "本地",
    "请问",
    "帮我",
    "查一下",
    "查询",
}
_PROFILE_CITY_PAT = re.compile(
    r"(?:所在城市|常住城市|当前城市|居住地|所在地|定位城市|location|city)[：:\s]*([\u4e00-\u9fa5]{2,8}?)(?:市|区|县|\s|，|,|。|\n|$)",
    re.IGNORECASE,
)


def _is_pure_weather_query(message: str) -> bool:
    text = str(message or "").strip()
    if not text or len(text) > 40:
        return False
    if not any(w in text for w in _WEATHER_QUERY_WORDS):
        return False
    if any(w in text for w in _WEATHER_EXCLUDE_WORDS):
        return False
    return True


def _is_weather_followup_query(
    message: str, recent_messages: Sequence[Any]
) -> bool:
    """识别上轮刚聊完天气时，本轮类似“后天呢”“大后天呢”的短省略追问。"""
    text = str(message or "").strip()
    if not text or len(text) > 16:
        return False
    if any(w in text for w in _WEATHER_EXCLUDE_WORDS):
        return False
    if not any(w in text for w in _WEATHER_FOLLOWUP_TIME_WORDS):
        return False
    for msg in list(recent_messages or ())[-4:]:
        content = str(getattr(msg, "content", "") or "")
        if any(h in content for h in _WEATHER_HISTORY_HINTS):
            return True
    return False


def _infer_weather_time_scope(message: str) -> str:
    text = str(message or "")
    if any(w in text for w in _WEATHER_NEXT_DAYS_WORDS):
        return "next_days"
    if "明天" in text:
        return "tomorrow"
    return "today"


_CABINET_LIST_INCLUDE_WORDS = (
    "有什么化妆品",
    "有哪些化妆品",
    "有什么护肤品",
    "有哪些护肤品",
    "护肤柜里有什么",
    "护肤柜有什么",
    "化妆柜里有什么",
    "化妆柜有什么",
    "柜子里有什么",
    "柜里有什么",
    "看看我的护肤柜",
    "看看护肤柜",
    "看看我的化妆柜",
    "看看化妆柜",
    "查看护肤柜",
    "查看化妆柜",
    "列出护肤柜",
    "列出化妆柜",
    "列出我有什么",
)
_CABINET_LIST_PAT = re.compile(
    r"(?:(?:护肤柜|化妆柜|化妆贵|护肤贵|梳妆台|化妆台|柜子里|柜里).{0,6}(?:有什么|有哪些|有啥|东西|清单|列表)"
    r"|(?:看看|查看|列出).{0,4}(?:护肤柜|化妆柜|化妆贵|护肤贵|梳妆台|化妆台))"
)
_CABINET_LIST_EXCLUDE_WORDS = (
    "过期",
    "成分",
    "冲突",
    "搭配",
    "叠加",
    "加入",
    "放进",
    "入柜",
    "删",
    "移除",
    "退",
    "防晒",
    "孕妇",
    "孕期",
    "敏感",
    "推荐",
    "能不能",
    "适合",
    "怎么",
    "为什么",
    "多少",
)


def _resolve_registered_tool(tool_registry: Any, name: str) -> Any | None:
    if tool_registry is None:
        return None
    catalog = getattr(tool_registry, "catalog", None) or getattr(tool_registry, "_catalog", None)
    if catalog is not None and hasattr(catalog, "get"):
        found = catalog.get(name)
        if found is not None:
            return found
    tool_map = getattr(tool_registry, "_tools", None)
    if isinstance(tool_map, dict):
        return tool_map.get(name)
    return None


def _is_pure_cabinet_list_query(message: str) -> bool:
    text = str(message or "").strip()
    if not text or len(text) > 30:
        return False
    if not any(w in text for w in _CABINET_LIST_INCLUDE_WORDS) and not _CABINET_LIST_PAT.search(text):
        return False
    if any(w in text for w in _CABINET_LIST_EXCLUDE_WORDS):
        return False
    return True


def _extract_city_from_text(text: str) -> str:
    m = _CITY_PAT.search(str(text or "").strip())
    if not m:
        return ""
    candidate = m.group(1).strip()
    for prefix in (
        "请问",
        "帮我查",
        "帮我",
        "查一下",
        "查询",
        "看看",
        "今天",
        "明天",
        "现在",
        "的",
    ):
        if candidate.startswith(prefix) and len(candidate) > len(prefix) + 1:
            candidate = candidate[len(prefix) :]
    if candidate and candidate not in _NON_CITY_PREFIXES and len(candidate) >= 2:
        return candidate
    return ""


def _extract_weather_location(
    message: str,
    authorized_location: dict[str, Any] | None,
    fallback_text: str = "",
    *,
    allow_followup: bool = False,
) -> str:
    if not allow_followup and not _is_pure_weather_query(message):
        return ""
    explicit_city = _extract_city_from_text(message)
    if explicit_city:
        return explicit_city
    if isinstance(authorized_location, dict):
        for k in ("city", "district", "province"):
            val = str(authorized_location.get(k) or "").strip()
            if val:
                return val
        lat = authorized_location.get("latitude")
        lon = authorized_location.get("longitude")
        if lat is not None and lon is not None:
            return f"{lat},{lon}"
    if fallback_text:
        pm = _PROFILE_CITY_PAT.search(fallback_text)
        if pm:
            city = pm.group(1).strip()
            if city and city not in _NON_CITY_PREFIXES and len(city) >= 2:
                return city
        recent_city = _extract_city_from_text(fallback_text)
        if recent_city:
            return recent_city
    return ""


def _resolve_mini_chat_model(
    container: Any,
    *,
    fallback_chat_model: Any | None = None,
    max_tokens: int = 120,
    temperature: float = 0.3,
) -> Any | None:
    pool_map = (
        getattr(container, "_langgraph_mini_chat_models", None)
        if container is not None
        else None
    )
    key = (max_tokens, temperature)
    if isinstance(pool_map, dict) and key in pool_map:
        return pool_map[key]
    api_key = (
        os.getenv("VOLCENGINE_FIRST_TOKEN_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_API_KEY", "").strip()
    )
    if not api_key:
        if fallback_chat_model is not None and container is not None:
            container._langgraph_mini_chat_model = fallback_chat_model
        return fallback_chat_model
    mini_model = os.getenv(
        "VOLCENGINE_MINI_MODEL",
        os.getenv("VOLCENGINE_FIRST_TOKEN_MODEL", "doubao-seed-2-0-mini-260428"),
    ).strip()
    model = VolcengineChatModel(
        config=VolcengineConfig(
            model=mini_model,
            api_key=api_key,
            api_base=os.getenv(
                "VOLCENGINE_API_BASE", "https://ark.cn-beijing.volces.com/api/v3"
            ),
            max_tokens=max_tokens,
            temperature=temperature,
            thinking=False,
            prefix_cache=False,
        )
    )
    if container is not None:
        if not isinstance(pool_map, dict):
            pool_map = {}
            container._langgraph_mini_chat_models = pool_map
        pool_map[key] = model
        container._langgraph_mini_chat_model = model
    return model


@dataclass(frozen=True, slots=True)
class PreRouteDecision:
    lane: str
    recalled_reply: str | None = None
    weather_location: str | None = None
    pre_cached_knowledge_reply: str | None = None


async def route_main_turn(
    *,
    message: str,
    loop: Any,
    container: Any,
    tenant_key: str,
    session_key: str,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    authorized_location: dict[str, Any] | None = None,
    forced_lane: RouteLane | str | None = None,
) -> PreRouteDecision:
    """纯代码主路径前置路由器：产品追问召回 -> 纯天气查表(满足4条件) -> 纯护肤柜查表 -> 四路专家 RouteLane。"""
    recalled = await resolve_past_product_reply(
        question=message,
        messages=getattr(loop, "messages", []),
        db=getattr(container, "db", None),
        tenant_key=tenant_key,
    )
    if recalled is not None:
        return PreRouteDecision(lane="recall", recalled_reply=recalled)

    recent_history = getattr(loop, "messages", [])
    if (
        not card_id
        and not option_id
        and not media
        and getattr(container, "weather_service", None) is not None
        and (
            _is_pure_weather_query(message)
            or _is_weather_followup_query(message, recent_history)
        )
    ):
        fallback_parts: list[str] = []
        for msg in recent_history[-6:]:
            txt = str(getattr(msg, "content", "") or "")
            if txt:
                fallback_parts.append(txt)
        cb = getattr(loop, "context_builder", None)
        if cb is not None and hasattr(cb, "build_system_prompt"):
            try:
                fallback_parts.append(str(cb.build_system_prompt() or ""))
            except Exception as exc:
                logger.warning("weather lane fallback system prompt build failed: {}", exc)
        weather_loc = _extract_weather_location(
            message,
            authorized_location,
            fallback_text="\n".join(fallback_parts),
            allow_followup=True,
        )
        if weather_loc:
            logger.info(
                "🧭 turn.router session={} tenant={} lane=weather loc={}",
                session_key,
                tenant_key,
                weather_loc,
            )
            return PreRouteDecision(lane="weather", weather_location=weather_loc)

    tool_registry = getattr(loop, "tool_registry", None)
    if (
        forced_lane is None
        and not card_id
        and not option_id
        and not media
        and _resolve_registered_tool(tool_registry, "list_skincare_cabinet_products") is not None
        and _is_pure_cabinet_list_query(message)
    ):
        logger.info(
            "🧭 turn.router session={} tenant={} lane=cabinet_list",
            session_key,
            tenant_key,
        )
        return PreRouteDecision(lane="cabinet_list")

    lane = forced_lane
    if lane is None:
        recent_history: list[tuple[str, str]] = []
        for msg in getattr(loop, "messages", [])[-6:]:
            if isinstance(msg, UserMessage) and msg.content:
                recent_history.append(("user", str(msg.content)))
            elif isinstance(msg, AssistantMessage) and msg.content:
                recent_history.append(("assistant", str(msg.content)))

        knowledge_runner = getattr(container, "simple_knowledge_runner", None)
        if not card_id and not option_id and not media and knowledge_runner is not None:
            last_ai = next(
                (
                    t
                    for r, t in reversed(recent_history)
                    if r in ("assistant", "ai") and t
                ),
                "",
            )
            if (
                (
                    await aclassify_turn_intent_detailed(
                        message, media=media, last_assistant_reply=last_ai
                    )
                ).lane
                == RouteLane.KNOWLEDGE
            ):
                lookup_fn = getattr(knowledge_runner, "lookup_cache", None)
                if callable(lookup_fn):
                    cached_ans, sim, mode = await lookup_fn(
                        message, has_history=bool(recent_history)
                    )
                    if cached_ans:
                        logger.info(
                            "⚡ turn.router L1_REDIS_HIT session={} mode={} sim={} (0 LLM calls)",
                            session_key,
                            mode,
                            sim,
                        )
                        return PreRouteDecision(
                            lane=RouteLane.KNOWLEDGE.value,
                            pre_cached_knowledge_reply=cached_ans,
                        )

        router_mini = _resolve_mini_chat_model(
            container, max_tokens=16, temperature=0.0
        )
        lane = await classify_turn_intent_with_context(
            message,
            media=media,
            recent_history=recent_history,
            mini_llm=router_mini,
        )

    if card_id or option_id:
        lane = RouteLane.HARD

    lane_str = lane.value if isinstance(lane, RouteLane) else str(lane)
    if (
        lane_str == RouteLane.KNOWLEDGE.value
        and getattr(container, "simple_knowledge_runner", None) is None
        or lane_str == RouteLane.ACTION.value
        and getattr(container, "simple_action_runner", None) is None
    ):
        lane_str = RouteLane.HARD.value

    logger.info(
        "🧭 turn.router session={} tenant={} lane={}", session_key, tenant_key, lane_str
    )
    return PreRouteDecision(lane=lane_str)


def _format_weather_fast_reply(
    *,
    message: str,
    summary: str,
    weather_loc: str,
) -> str:
    """将结构化天气摘要直接确定性排版为简洁自然回复（0 LLM 调用、0ms 推理延迟）。"""
    clean_lines = [line.strip() for line in str(summary or "").splitlines() if line.strip()]
    offset: int | None = None
    day_label = ""
    if "大后天" in message:
        offset, day_label = 3, "大后天"
    elif "后天" in message:
        offset, day_label = 2, "后天"

    if offset is not None:
        target_date = (
            datetime.now(timezone(timedelta(hours=8))) + timedelta(days=offset)
        ).strftime("%Y-%m-%d")
        filtered: list[str] = []
        matched_forecast = ""
        for line in clean_lines:
            if "预报：" in line and target_date in line:
                for seg in line.split("：", 1)[1].split("；"):
                    seg_clean = seg.strip()
                    if target_date in seg_clean:
                        detail = seg_clean.replace(target_date, "").strip(" ，,：")
                        matched_forecast = f"{day_label}（{target_date}）预报：{detail}。"
                        break
            elif line.startswith(("指数：", "建议：", "预警：")):
                filtered.append(line)
        if matched_forecast:
            clean_lines = [matched_forecast, *filtered]

    body = "\n".join(clean_lines)
    if "," in weather_loc:
        return f"按你提供的定位查询：\n{body}\n（也可直接说城市名，如“北京天气”）"
    return body


async def _run_weather_lane(
    *,
    message: str,
    tenant_key: str,
    weather_loc: str,
    turn_ctx: dict[str, Any],
) -> None:
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_product_gate = turn_ctx["flush_product_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    time_scope = _infer_weather_time_scope(message)
    weather_redis = (
        getattr(c, "redis_client", None)
        or getattr(getattr(c, "simple_knowledge_runner", None), "_redis", None)
    )
    scope_tag = (
        f"{time_scope}:{message.strip()[:16]}"
        if time_scope == "next_days"
        else time_scope
    )
    cache_query = f"weather:{weather_loc}:{scope_tag}"

    def _emit_weather_trace(
        *,
        result_payload: dict[str, Any] | None,
        duration_ms: float,
        cache_hit: str,
    ) -> None:
        observe_tool("query_weather")
        telemetry = turn_ctx.get("telemetry")
        langfuse_trace = turn_ctx.get("langfuse_trace")
        if telemetry is not None and langfuse_trace is not None and hasattr(telemetry, "trace_tool_call"):
            try:
                telemetry.trace_tool_call(
                    langfuse_trace,
                    tool_name="query_weather",
                    arguments={
                        "location": "[local_gps]" if "," in weather_loc else weather_loc,
                        "time_scope": time_scope,
                        "fast_path": True,
                        "cache": cache_hit,
                    },
                    result=(result_payload or {}).get("user_visible_summary")
                    or (result_payload or {}).get("error")
                    or "",
                    duration_ms=round(duration_ms, 2),
                )
            except Exception as exc:
                logger.debug("Weather fast-path telemetry trace skipped: {}", exc)

    t0 = time.perf_counter()
    if weather_redis is not None:
        try:
            from Mojing.infra.semantic_cache import TimeScopedSemanticCache

            cached_ans, _sim, _mode = await TimeScopedSemanticCache(
                weather_redis
            ).lookup(cache_query, entity_override=weather_loc)
            if cached_ans:
                logger.info(
                    "Weather Redis cache HIT: key={} mode={}", cache_query, _mode
                )
                _emit_weather_trace(
                    result_payload={"user_visible_summary": cached_ans},
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    cache_hit="semantic_cache",
                )
                await on_lane_token(cached_ans)
                await flush_product_gate()
                reply_text = "".join(reply_parts)
                loop.messages.append(
                    UserMessage(content=build_user_content(message, media))
                )
                loop.messages.append(AssistantMessage(content=reply_text))
                turn_ctx["mark_simple_done"](reply_text)
                return
        except Exception as exc:
            logger.debug("Weather TimeScopedSemanticCache lookup skipped: {}", exc)

    weather_svc = getattr(c, "weather_service", None)
    tool_cache = getattr(c, "tool_cache", None)
    if tool_cache is None and weather_redis is not None:
        from Mojing.infra.tool_cache import ToolResultCache

        tool_cache = ToolResultCache(redis_client=weather_redis)

    result: dict[str, Any] | None = None
    weather_args = {"location": weather_loc, "time_scope": time_scope}
    tool_cache_hit = "miss"
    if tool_cache is not None and hasattr(tool_cache, "get"):
        for scope_tenant in (None, tenant_key or None):
            try:
                cached_raw = await tool_cache.get(
                    "query_weather", weather_args, tenant_key=scope_tenant
                )
                if cached_raw:
                    parsed = (
                        json.loads(cached_raw)
                        if isinstance(cached_raw, str)
                        else cached_raw
                    )
                    if isinstance(parsed, dict) and parsed.get("ok"):
                        result = parsed
                        tool_cache_hit = "tool_cache"
                        break
            except Exception as exc:
                logger.debug("Weather ToolResultCache lookup skipped: {}", exc)

    if result is None:
        result = await weather_svc.query(
            location=weather_loc, focus="skincare", time_scope=time_scope
        )
        if (
            isinstance(result, dict)
            and result.get("ok")
            and tool_cache is not None
            and hasattr(tool_cache, "put")
        ):
            try:
                await tool_cache.put(
                    "query_weather",
                    weather_args,
                    json.dumps(result, ensure_ascii=False),
                    ttl_s=300,
                )
            except Exception as exc:
                logger.debug("Weather ToolResultCache store skipped: {}", exc)

    _emit_weather_trace(
        result_payload=result if isinstance(result, dict) else None,
        duration_ms=(time.perf_counter() - t0) * 1000.0,
        cache_hit=tool_cache_hit,
    )

    summary = str(
        (result or {}).get("user_visible_summary") or (result or {}).get("error") or ""
    ).strip()
    if (result or {}).get("ok") and summary:
        formatted = _format_weather_fast_reply(
            message=message,
            summary=summary,
            weather_loc=weather_loc,
        )
        await on_lane_token(formatted)
    else:
        await on_lane_token(summary or "暂时没能连上实时天气服务，请稍后再试。")

    await flush_product_gate()
    reply_text = "".join(reply_parts)
    if (result or {}).get("ok") and reply_text and weather_redis is not None:
        try:
            from Mojing.infra.semantic_cache import TimeScopedSemanticCache

            await TimeScopedSemanticCache(weather_redis).store(
                cache_query, reply_text, entity_override=weather_loc
            )
        except Exception as exc:
            logger.warning("weather semantic cache store skipped: loc={} err={}", weather_loc, exc)
    loop.messages.append(UserMessage(content=build_user_content(message, media)))
    loop.messages.append(AssistantMessage(content=reply_text))
    turn_ctx["mark_simple_done"](reply_text)


async def _run_cabinet_list_lane(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    """通过只读查柜工具直接格式化输出当前护肤柜产品列表的零 LLM 极速快捷通道。"""
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_product_gate = turn_ctx["flush_product_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    tool_result_events: list[dict[str, Any]] = turn_ctx["tool_result_events"]

    tool_registry = getattr(loop, "tool_registry", None)
    tool_obj = _resolve_registered_tool(tool_registry, "list_skincare_cabinet_products")
    if tool_obj is None:
        await _run_hard_lane(message=message, tenant_key=tenant_key, session_key=session_key, turn_ctx=turn_ctx)
        return

    from Mojing.context.types import ToolCall
    from Mojing.tools.execution_runtime import ToolExecutionRuntime

    raw_rt = getattr(c, "runtime", None)
    runtime = raw_rt if hasattr(raw_rt, "invoke") else ToolExecutionRuntime()
    call = ToolCall(
        id=f"cabinet_fast_{uuid.uuid4().hex[:8]}",
        name="list_skincare_cabinet_products",
        arguments={"scope": "in_cabinet"},
    )
    t_cab_start_ns = time.time_ns()
    tool_res = await runtime.invoke(
        call,
        tool_obj,
        ["list_skincare_cabinet_products"],
        interrupt_event=turn_ctx.get("interrupt_event"),
        runtime_context={"tenant_key": tenant_key, "session_key": session_key},
    )
    t_cab_end_ns = time.time_ns()
    raw_content = str(getattr(tool_res, "content", "") or "")
    observe_tool(
        "list_skincare_cabinet_products",
        start_time_ns=t_cab_start_ns,
        end_time_ns=t_cab_end_ns,
        input_data={"scope": "in_cabinet"},
        output_data=raw_content[:300],
        metadata={"fast_path": True},
        failure=(getattr(tool_res, "ok", True) is False),
    )
    tool_result_events.append(
        {"tool_name": "list_skincare_cabinet_products", "content": raw_content}
    )

    product_gate = turn_ctx.get("product_gate")
    try:
        parsed = json.loads(raw_content) if raw_content else {}
    except Exception:
        parsed = {}
    items = parsed.get("items") or parsed.get("products") or []
    if product_gate is not None and hasattr(product_gate, "add_source") and items:
        product_gate.add_source(raw_content)

    if getattr(tool_res, "ok", False) is False:
        await on_lane_token("抱歉，刚才查询你的护肤柜时遇到了一点问题，请稍后再试。")
    elif not items:
        await on_lane_token("你目前的护肤柜里还没有记录任何产品哦，如果有在用的护肤品可以发给我帮你加入。")
    else:
        names = [
            f"{str(it.get('brand') or '').strip()} {str(it.get('product_name') or it.get('name') or '').strip()}".strip()
            for it in items
            if isinstance(it, dict)
        ]
        valid_names = [n for n in names if n]
        summary_lines = "\n".join(f"- {n}" for n in valid_names)
        if valid_names:
            await on_lane_token(
                f"你目前的护肤柜里共有 {len(valid_names)} 款产品：\n{summary_lines}"
            )
        else:
            await on_lane_token("你目前的护肤柜里还没有记录任何产品哦，如果有在用的护肤品可以发给我帮你加入。")

    await flush_product_gate()
    reply_text = "".join(reply_parts)
    loop.messages.append(UserMessage(content=build_user_content(message, media)))
    loop.messages.append(AssistantMessage(content=reply_text))
    turn_ctx["mark_simple_done"](reply_text)


async def _run_hard_lane(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_product_gate = turn_ctx["flush_product_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    tool_result_events: list[dict[str, Any]] = turn_ctx["tool_result_events"]
    product_gate = turn_ctx["product_gate"]
    queue = turn_ctx.get("queue")
    on_card = turn_ctx.get("on_card")
    extract_card = turn_ctx.get("extract_card")
    interrupt_event = turn_ctx.get("interrupt_event")

    if getattr(loop, "llm", None) is None:
        chat_model = (
            turn_ctx.get("chat_model")
            or getattr(c, "llm", None)
            or getattr(c, "chat_model", None)
        )
        if chat_model is not None:
            loop.llm = chat_model

    context_metadata = {
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": turn_ctx.get("origin_session_key") or session_key,
        "message_id": turn_ctx.get("message_id"),
        "prompt_surface": turn_ctx.get("prompt_surface") or "app",
        "device_id": turn_ctx.get("device_id"),
        "device_code": turn_ctx.get("device_code"),
        "media": list(media or []),
        "authorized_location": turn_ctx.get("authorized_location"),
        "card_id": turn_ctx.get("card_id"),
        "option_id": turn_ctx.get("option_id"),
        "side_effect_buffer": turn_ctx.get("side_effect_buffer"),
    }

    turn_outcomes: list[dict[str, Any]] = []
    buffered_after_failure: list[str] = []
    has_unresolved_failure = False
    t_prev_event_ns = time.time_ns()

    async for ev in loop.run(
        message,
        persist_user_input=True,
        dynamic_context_sections=turn_ctx.get("dynamic_context_sections"),
        media=media,
        attention_packets=turn_ctx.get("attention_packets"),
        context_metadata=context_metadata,
        interrupt_event=interrupt_event,
    ):
        if isinstance(ev, TextEvent) and ev.token:
            t_prev_event_ns = time.time_ns()
            if has_unresolved_failure:
                buffered_after_failure.append(ev.token)
            else:
                await on_lane_token(ev.token)
        elif isinstance(ev, ToolResultEvent):
            t_tool_end_ns = time.time_ns()
            product_gate.add_source(ev.result)
            tool_result_events.append(
                {
                    "tool_name": ev.tool_name,
                    "result": ev.result,
                    "source": "session_loop",
                }
            )
            outcome = parse_tool_outcome(ev.tool_name, ev.result)
            observe_tool(
                ev.tool_name,
                start_time_ns=t_prev_event_ns,
                end_time_ns=t_tool_end_ns,
                output_data=str(ev.result)[:400],
                metadata={
                    "source": "session_loop",
                    "status": outcome.get("status"),
                },
                failure=(outcome.get("status") == "error"),
            )
            t_prev_event_ns = t_tool_end_ns
            if ev.tool_name in {"search_personal_docs", "search_skincare_knowledge"}:
                obs_meta = turn_ctx.get("obs_meta")
                if isinstance(obs_meta, dict) and outcome.get("status") != "error":
                    obs_meta["rag_tool_hits"] = int(obs_meta.get("rag_tool_hits") or 0) + 1
            turn_outcomes.append(outcome)
            has_unresolved_failure = bool(_collect_unresolved_failures(turn_outcomes))
            buffered_after_failure.clear()
            if callable(extract_card) and on_card is not None and queue is not None:
                card_payload = extract_card(ev.result)
                if card_payload is not None:
                    await queue.put(on_card(card_payload))
        elif isinstance(ev, ErrorEvent):
            obs_meta = turn_ctx.get("obs_meta")
            if isinstance(obs_meta, dict):
                obs_meta["factuality_guardrail_passed"] = False
            err_msg = str(ev.message or "Unknown error")
            set_err = turn_ctx.get("set_terminal_error_sent")
            if callable(set_err):
                set_err(True)
            log_failed = turn_ctx.get("log_turn_failed")
            if callable(log_failed):
                log_failed("TURN_ERROR")
            on_error = turn_ctx.get("on_error")
            fmt_err = turn_ctx.get("format_error")
            if queue is not None and callable(on_error):
                await queue.put(
                    on_error(fmt_err(err_msg) if callable(fmt_err) else err_msg)
                )
            return
        elif isinstance(ev, DoneEvent):
            candidate_text = (
                "".join(buffered_after_failure)
                if has_unresolved_failure
                else ("".join(reply_parts) or str(ev.result or ""))
            )
            fact_ok, safe_replacement, failed_outcome = verify_turn_factuality(
                candidate_text, turn_outcomes
            )
            obs_meta = turn_ctx.get("obs_meta")
            if isinstance(obs_meta, dict):
                obs_meta["factuality_guardrail_passed"] = bool(fact_ok)
            if not fact_ok and safe_replacement is not None:
                logger.warning(
                    "verify_turn_factuality replaced unverified claim tool={} reason={}",
                    (failed_outcome or {}).get("tool_name"),
                    (failed_outcome or {}).get("reason")
                    or (failed_outcome or {}).get("error_code"),
                )
                await on_lane_token(safe_replacement)
                if loop.messages and isinstance(loop.messages[-1], AssistantMessage):
                    loop.messages[-1] = AssistantMessage(content=safe_replacement)
            elif has_unresolved_failure and buffered_after_failure:
                for piece in buffered_after_failure:
                    await on_lane_token(piece)
            await flush_product_gate()
            final_text = "".join(reply_parts)
            turn_ctx["mark_simple_done"](final_text)
            return


async def run_self_hosted_main_turn(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    """绑定本轮实时授权位置上下文并串联执行一轮完整的自研主对话回合。"""
    loc_token = set_turn_authorized_location(turn_ctx.get("authorized_location"))
    try:
        await _execute_self_hosted_main_turn(
            message=message,
            tenant_key=tenant_key,
            session_key=session_key,
            turn_ctx=turn_ctx,
        )
    finally:
        reset_turn_authorized_location(loc_token)


async def _execute_self_hosted_main_turn(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    """串联执行一轮完整的自研主对话回合：前置分流 -> 对应通道流式生成 -> 事后事实性兜底校对。"""
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_product_gate = turn_ctx["flush_product_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]

    t_route_start_ns = time.time_ns()
    decision = await route_main_turn(
        message=message,
        loop=loop,
        container=c,
        tenant_key=tenant_key,
        session_key=session_key,
        media=media,
        card_id=turn_ctx.get("card_id"),
        option_id=turn_ctx.get("option_id"),
        authorized_location=turn_ctx.get("authorized_location"),
        forced_lane=turn_ctx.get("forced_lane"),
    )
    t_route_end_ns = time.time_ns()
    obs_meta = turn_ctx.get("obs_meta")
    if isinstance(obs_meta, dict):
        obs_meta["selected_lane"] = decision.lane
    record_turn_span(
        name="intent_router",
        as_type="chain",
        start_time_ns=t_route_start_ns,
        end_time_ns=t_route_end_ns,
        input_data=message[:300],
        output_data={
            "lane": decision.lane,
            "has_pre_cache": bool(decision.pre_cached_knowledge_reply),
        },
        metadata={"lane": decision.lane},
    )

    if decision.lane == "recall":
        await on_lane_token(str(decision.recalled_reply or ""))
        await flush_product_gate()
        reply_text = "".join(reply_parts)
        loop.messages.append(UserMessage(content=build_user_content(message, media)))
        loop.messages.append(AssistantMessage(content=reply_text))
        turn_ctx["mark_simple_done"](reply_text)
        return

    if decision.lane == "weather" and decision.weather_location:
        await _run_weather_lane(
            message=message,
            tenant_key=tenant_key,
            weather_loc=decision.weather_location,
            turn_ctx=turn_ctx,
        )
        return

    if decision.lane == "cabinet_list":
        await _run_cabinet_list_lane(
            message=message,
            tenant_key=tenant_key,
            session_key=session_key,
            turn_ctx=turn_ctx,
        )
        return

    if decision.lane == RouteLane.CHAT.value:
        mini_llm = _resolve_mini_chat_model(c, max_tokens=64, temperature=0.5)
        if mini_llm is not None:
            recent = [
                m
                for m in getattr(loop, "messages", [])[-4:]
                if isinstance(m, (UserMessage, AssistantMessage))
            ]
            lc_msgs = [
                SystemMessage(
                    content="你是`魔镜`，一个温柔贴心的AI闺蜜。用1句自然简短的话回应用户的问候或闲聊。"
                ),
                *recent,
                UserMessage(content=message),
            ]
            async for chunk in mini_llm.astream(lc_msgs):
                if (
                    turn_ctx.get("interrupt_event") is not None
                    and turn_ctx["interrupt_event"].is_set()
                ):
                    raise asyncio.CancelledError
                if isinstance(chunk, AssistantMessageChunk) and chunk.content:
                    await on_lane_token(str(chunk.content))
            await flush_product_gate()
            final_text = "".join(reply_parts) or "我在，请问有什么可以帮您？"
            if not reply_parts:
                await on_lane_token(final_text)
                await flush_product_gate()
            loop.messages.append(
                UserMessage(content=build_user_content(message, media))
            )
            loop.messages.append(AssistantMessage(content=final_text))
            turn_ctx["mark_simple_done"](final_text)
            return

    if decision.lane == RouteLane.KNOWLEDGE.value:
        if decision.pre_cached_knowledge_reply:
            pre = decision.pre_cached_knowledge_reply
            for i in range(0, len(pre), 4):
                if (
                    turn_ctx.get("interrupt_event") is not None
                    and turn_ctx["interrupt_event"].is_set()
                ):
                    raise asyncio.CancelledError
                await on_lane_token(pre[i : i + 4])
            await flush_product_gate()
            final_text = "".join(reply_parts) or pre
            loop.messages.append(
                UserMessage(content=build_user_content(message, media))
            )
            loop.messages.append(AssistantMessage(content=final_text))
            turn_ctx["mark_simple_done"](final_text)
            return
        knowledge_reply, needs_esc = await c.simple_knowledge_runner.run(
            message,
            history=loop.messages,
            tenant_key=tenant_key,
            session_key=session_key,
            on_token=on_lane_token,
            interrupt_event=turn_ctx.get("interrupt_event"),
        )
        if not needs_esc:
            await flush_product_gate()
            final_text = "".join(reply_parts)
            if not final_text and knowledge_reply:
                await on_lane_token(knowledge_reply)
                await flush_product_gate()
                final_text = "".join(reply_parts)
            loop.messages.append(
                UserMessage(content=build_user_content(message, media))
            )
            loop.messages.append(AssistantMessage(content=final_text))
            turn_ctx["mark_simple_done"](final_text)
            return
        obs_meta = turn_ctx.get("obs_meta")
        if isinstance(obs_meta, dict):
            obs_meta["router_escalated"] = True
        reply_parts.clear()

    if decision.lane == RouteLane.ACTION.value:
        action_reply, needs_esc = await c.simple_action_runner.run(
            message,
            source_loop=loop,
            tenant_key=tenant_key,
            session_key=session_key,
            on_text=on_lane_token,
            interrupt_event=turn_ctx.get("interrupt_event"),
        )
        if not needs_esc:
            await flush_product_gate()
            final_text = "".join(reply_parts) or action_reply
            turn_ctx["mark_simple_done"](final_text)
            return
        obs_meta = turn_ctx.get("obs_meta")
        if isinstance(obs_meta, dict):
            obs_meta["router_escalated"] = True
        reply_parts.clear()

    await _run_hard_lane(
        message=message,
        tenant_key=tenant_key,
        session_key=session_key,
        turn_ctx=turn_ctx,
    )
