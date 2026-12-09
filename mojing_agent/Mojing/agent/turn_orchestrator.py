from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.agent.router import (
    RouteDecision,
    RouteLane,
    aclassify_turn_intent_detailed,
)
from Mojing.infra.llm_obs import observe_tool, record_turn_span
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    SystemMessage,
    UserMessage,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.runtime.session_loop import (
    DoneEvent,
    ErrorEvent,
    TextEvent,
    ToolResultEvent,
    build_user_content,
)
from Mojing.tools.weather import (
    reset_turn_authorized_location,
    reset_turn_user_message,
    set_turn_authorized_location,
    set_turn_user_message,
)

_NEGATIVE_OR_CAUTION_RE = re.compile(
    r"(未|没|没有|没能|未能|暂未|尚未|不能|无法|失败|出错|异常|不要说|别说|切勿|严禁|停止|拦截|驳回|不是)"
)
_FUTURE_OR_CONDITIONAL_RE = re.compile(
    r"(?:等.{0,16}(?:完成|结束|出来|好了|同步|出结果|测完).{0,6}(?:后|再|就|会|帮你|为您|为你)"
    r"|(?:完成后|测完后|分析完|稍后|随后|之后|待会|一会儿).{0,10}(?:再|就|会|自动|帮你|为您|为你)"
    r"|如果已答应)"
)
_POSITIVE_CLAIM_PATTERNS = (
    re.compile(
        r"(?:已经|已为你|已帮您|已帮你|已成功|正式|完成|成功|刚刚|这就|已).{0,10}(?:生成|入柜|加入|写入|保存|提交|转接|安排|设好|创建|发送|取消|记住|更新)"
    ),
    re.compile(
        r"(?:生成好了|生成完毕|写好了|加入护肤柜|入柜成功|提交成功|转接成功|安排好了|已记住)"
    ),
)
_META_GUIDANCE_SEGMENT_RE = re.compile(
    r"(?:不要说|别说|严禁|切勿|注意不要|请不要|请勿重复调用|直接根据上一次|工具\s*`[^`]+`\s*已使用相同参数执行过)[^。！？!\n；;]*[。！？!\n；;]?"
)
_TOOL_FALLBACK_COPY: dict[str, str] = {
    "generate_skin_diary": "肌肤日记这次还没有生成或保存成功，请稍后再试。",
    "deep_research": "深度分析报告这次还没有提交成功，请稍后再试。",
    "mutate_skincare_cabinet": "护肤柜这次还没有写入成功，请稍后再试。",
    "manage_reminder": "定时提醒这次还没有设置成功，请稍后再试。",
    "remember": "这条记忆这次还没有写入成功，请稍后再试。",
}
_STATUS_QUERY_TOOLS = frozenset({"check_runtime_status"})


def parse_tool_outcome(tool_name: str, raw_content: Any) -> dict[str, Any]:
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


def _is_unsuccessful_outcome(outcome: Mapping[str, Any]) -> bool:
    if outcome.get("ok") is False:
        return True
    tool_name = str(outcome.get("tool_name") or outcome.get("name") or "").strip()
    if outcome.get("ok") is True and tool_name in _STATUS_QUERY_TOOLS:
        return False
    action = str(outcome.get("action") or "").strip().lower()
    if action in {"blocked", "failed", "error", "no_change"}:
        return True
    status = str(outcome.get("status") or "").strip().lower()
    if status in {"failed", "error"}:
        return True
    reason = str(outcome.get("reason") or outcome.get("error_code") or "").strip().lower()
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
            if (
                failed
                and name in by_tool
                and by_tool[name] is None
                and str(item.get("action") or "").strip().lower() == "deduped"
            ):
                continue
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
        if (
            any(pat.search(part) for pat in _POSITIVE_CLAIM_PATTERNS)
            and not _NEGATIVE_OR_CAUTION_RE.search(part)
            and not _FUTURE_OR_CONDITIONAL_RE.search(part)
        ):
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
    if reason == "missing_brand":
        return "请问你想加入的这款产品具体是哪个品牌和完整名称呢？确认品牌后我再帮你添加到护肤柜。"
    raw_focus = str(outcome.get("message_focus") or "").strip()
    cleaned = _META_GUIDANCE_SEGMENT_RE.sub("", raw_focus).strip(" ，,；;。")
    if cleaned and not _has_positive_completion_claim(cleaned):
        return cleaned if cleaned.endswith(("。", "！", "？")) else f"{cleaned}。"
    return _TOOL_FALLBACK_COPY.get(tool_name, "这次操作还没有执行成功，请稍后再试。")


_DEVICE_CONTROL_CLAIM_RE = re.compile(
    r"(?:已经|已为你|已帮您|已帮你|已成功|马上帮你|这就帮你).{0,10}(?:调整|调亮|调暗|打开|关闭|切换).{0,10}(?:魔镜|镜子|灯光|光亮|亮度|色温|护肤光)"
)


_TOOL_DOMAIN_CLAIM_PATTERNS: dict[str, re.Pattern[str]] = {
    "deep_research": re.compile(
        r"(?:深度报告|深度分析报告|报告).{0,12}(?:已经|已为你|已帮您|已帮你|提交|生成|安排)|(?:已经|已为你|已帮您|已帮你).{0,12}(?:深度报告|深度分析报告|提交生成)"
    ),
    "generate_skin_diary": re.compile(
        r"(?:肌肤日记|护肤日记).{0,12}(?:已经|已为你|已帮您|已帮你|好了|生成)|(?:已经|已为你|已帮您|已帮你).{0,12}(?:肌肤日记|护肤日记)"
    ),
    "analyze_image": re.compile(
        r"(?:测肤|皮肤分析|图片分析).{0,12}(?:已经|已为你|已帮您|已帮你|提交|完成|开始)|(?:已经|已为你|已帮您|已帮你).{0,12}(?:测肤|皮肤分析|图片分析)"
    ),
    "mutate_skincare_cabinet": re.compile(
        r"(?:护肤柜|入柜|录入|加入|移除|删除|替换).{0,12}(?:已经|已为你|已帮您|已帮你|成功|完成)|(?:已经|已为你|已帮您|已帮你).{0,12}(?:加入|录入|入柜|移除|删除|替换)"
    ),
    "manage_reminder": re.compile(
        r"(?:提醒|闹钟|定时).{0,12}(?:已经|已为你|已帮您|已帮你|设好|设置|取消|删掉)|(?:已经|已为你|已帮您|已帮你).{0,12}(?:设好|设置|提醒|闹钟|定时)"
    ),
}


def verify_turn_factuality(
    reply_text: str,
    tool_outcomes: Sequence[Mapping[str, Any]],
) -> tuple[bool, str | None, dict[str, Any] | None]:
    failures = _collect_unresolved_failures(tool_outcomes)
    if failures and _has_positive_completion_claim(reply_text):
        has_other_action_success = any(
            str(o.get("tool_name") or o.get("name") or "").strip() not in _STATUS_QUERY_TOOLS
            and not _is_unsuccessful_outcome(o)
            for o in tool_outcomes
        )
        primary = failures[-1]
        failed_tool = str(primary.get("tool_name") or primary.get("name") or "").strip()
        domain_pat = _TOOL_DOMAIN_CLAIM_PATTERNS.get(failed_tool)
        if has_other_action_success and domain_pat is not None:
            has_failed_domain_claim = any(
                domain_pat.search(part)
                and not _NEGATIVE_OR_CAUTION_RE.search(part)
                and not _FUTURE_OR_CONDITIONAL_RE.search(part)
                for part in (p.strip() for p in re.split(r"[。！？!\n；;，,（）()]+", str(reply_text or "")))
                if part
            )
            if not has_failed_domain_claim:
                failures = []
        if failures:
            return False, _build_safe_failure_copy(primary), primary
    has_device_claim = any(
        _DEVICE_CONTROL_CLAIM_RE.search(part) and not _NEGATIVE_OR_CAUTION_RE.search(part)
        for part in (p.strip() for p in re.split(r"[。！？!\n；;，,]+", str(reply_text or "")))
        if part
    )
    if has_device_claim:
        has_device_ok = any(
            str(o.get("tool_name") or o.get("name") or "") == "device_command"
            and not _is_unsuccessful_outcome(o)
            for o in tool_outcomes
        )
        if not has_device_ok:
            return (
                False,
                "当前还没有成功向魔镜下发调灯指令，请确认魔镜已绑定并在线后再试。",
                {"tool_name": "device_command", "reason": "unverified_device_control_claim"},
            )
    return True, None, None


def _resolve_mini_chat_model(
    container: Any,
    *,
    fallback_chat_model: Any | None = None,
    max_tokens: int = 96,
    temperature: float = 0.5,
) -> Any | None:
    if container is not None and (max_tokens, temperature) == (96, 0.5):
        prebuilt = getattr(container, "chat_mini_llm", None)
        if prebuilt is not None:
            return prebuilt
    pool_map = (
        getattr(container, "_cached_mini_chat_models", None)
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
        if isinstance(fallback_chat_model, VolcengineChatModel):
            from dataclasses import replace as _replace

            isolated_fallback = VolcengineChatModel(
                config=_replace(
                    fallback_chat_model.config,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    prefix_cache_lane="agent_chat_mini",
                )
            )
            if container is not None:
                if not isinstance(pool_map, dict):
                    pool_map = {}
                    container._cached_mini_chat_models = pool_map
                pool_map[key] = isolated_fallback
                container._cached_mini_chat_model = isolated_fallback
            return isolated_fallback
        if fallback_chat_model is not None and container is not None:
            if not isinstance(pool_map, dict):
                pool_map = {}
                container._cached_mini_chat_models = pool_map
            pool_map[key] = fallback_chat_model
            container._cached_mini_chat_model = fallback_chat_model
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
            prefix_cache_lane="agent_chat_mini",
        )
    )
    if container is not None:
        if not isinstance(pool_map, dict):
            pool_map = {}
            container._cached_mini_chat_models = pool_map
        pool_map[key] = model
        container._cached_mini_chat_model = model
    return model


@dataclass(frozen=True, slots=True)
class PreRouteDecision:

    lane: str
    source: str = "router"
    route_detail: RouteDecision | None = None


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
    forced_lane: RouteLane | str | None = None,
) -> PreRouteDecision:
    if card_id or option_id:
        logger.info(
            "🧭 turn.router session={} tenant={} lane=standard source=l0_card_action",
            session_key,
            tenant_key,
        )
        return PreRouteDecision(lane=RouteLane.STANDARD.value, source="l0_card_action")

    if forced_lane is not None:
        lane_str = (
            forced_lane.value
            if isinstance(forced_lane, RouteLane)
            else str(forced_lane).strip().lower()
        )
        if lane_str not in {item.value for item in RouteLane}:
            lane_str = RouteLane.HARD.value
        return PreRouteDecision(lane=lane_str, source="forced")

    last_assistant_reply = ""
    for msg in reversed(getattr(loop, "messages", [])[-6:]):
        if isinstance(msg, AssistantMessage) and msg.content:
            last_assistant_reply = str(msg.content)
            break

    decision = await aclassify_turn_intent_detailed(
        message,
        media=media,
        card_id=card_id,
        option_id=option_id,
        last_assistant_reply=last_assistant_reply,
    )
    lane_str = decision.lane.value
    if (
        lane_str == RouteLane.STANDARD.value
        and getattr(container, "lite_llm", None) is None
    ):
        lane_str = RouteLane.HARD.value

    logger.info(
        "🧭 turn.router session={} tenant={} lane={} source={} top1={}({:.2f}) margin={:.2f} latency_ms={:.2f}",
        session_key,
        tenant_key,
        lane_str,
        decision.source,
        decision.top1_lane,
        decision.top1_prob,
        decision.margin,
        decision.latency_ms,
    )
    return PreRouteDecision(
        lane=lane_str,
        source=decision.source,
        route_detail=decision,
    )


_CHAT_SOUL_CACHE: dict[str, str] = {}


def _load_chat_lane_soul(prompt_surface: str) -> str:
    surface = "device" if str(prompt_surface or "").strip().lower() == "device" else "app"
    cached = _CHAT_SOUL_CACHE.get(surface)
    if cached is not None:
        return cached
    from Mojing.config import load_workspace_section

    if surface == "device":
        from pathlib import Path

        device_soul = Path(__file__).resolve().parents[1] / "workspace" / "device" / "SOUL.md"
        text = device_soul.read_text(encoding="utf-8").strip() if device_soul.exists() else ""
    else:
        text = load_workspace_section("SOUL.md")
    if not text:
        text = "你是`魔镜`，一个温暖贴心、真诚自然的AI朋友。"
    _CHAT_SOUL_CACHE[surface] = text
    return text


async def _run_chat_lane(
    *,
    message: str,
    turn_ctx: dict[str, Any],
    tenant_key: str = "",
) -> None:
    from Mojing.runtime.turn_hooks import (
        AcuteMedicalRedlineHook,
        PiiInputMaskingHook,
        TurnHookContext,
    )

    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_safety_gate = turn_ctx["flush_safety_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    interrupt_event = turn_ctx.get("interrupt_event")
    eff_tenant = str(tenant_key or getattr(loop, "tenant_key", "") or "").strip()

    hook_ctx = TurnHookContext(
        message=message,
        iteration=0,
        max_iterations=1,
        session_key=str(turn_ctx.get("session_key") or ""),
        tenant_key=eff_tenant,
    )
    AcuteMedicalRedlineHook().before_iteration(hook_ctx)
    has_acute_redline = bool(hook_ctx.dynamic_sections)

    mini_llm = _resolve_mini_chat_model(
        c,
        fallback_chat_model=getattr(c, "lite_llm", None) or getattr(c, "llm", None),
        max_tokens=220 if has_acute_redline else 96,
        temperature=0.5,
    )
    if mini_llm is None:
        raise RuntimeError("Mini chat model is unavailable for chat lane")

    soul_text = _load_chat_lane_soul(str(turn_ctx.get("prompt_surface") or "app"))
    system_parts = [
        soul_text,
        "当前为日常轻快问候/闲聊轮次，用 1~2 句自然真诚的话回应即可。",
    ]
    for sec in hook_ctx.dynamic_sections:
        if sec.content:
            system_parts.append(sec.content)

    doc_repo = getattr(c, "document_repo", None)
    if eff_tenant and doc_repo is not None and hasattr(doc_repo, "get"):
        try:
            raw_user_md = await doc_repo.get(eff_tenant, "USER.md") or ""
            if raw_user_md.strip():
                from Mojing.context.providers import filter_expired_user_memory

                cleaned_user_md = filter_expired_user_memory(raw_user_md.strip())
                if cleaned_user_md:
                    system_parts.append(
                        "【用户核心档案（USER.md，仅供自然参考，勿生硬背诵）】\n"
                        + cleaned_user_md[:1200]
                    )
        except Exception as exc:
            logger.debug("chat lane USER.md load skipped tenant={}: {}", eff_tenant, exc)

    recent = [
        m
        for m in getattr(loop, "messages", [])[-4:]
        if isinstance(m, (UserMessage, AssistantMessage))
    ]
    lc_msgs: list[Any] = [
        SystemMessage(content="\n\n".join(system_parts)),
        *recent,
        UserMessage(content=message),
    ]
    lc_msgs = PiiInputMaskingHook().before_model(hook_ctx, lc_msgs)
    async for chunk in mini_llm.astream(lc_msgs):
        if interrupt_event is not None and interrupt_event.is_set():
            raise asyncio.CancelledError
        if isinstance(chunk, AssistantMessageChunk) and chunk.content:
            await on_lane_token(str(chunk.content))
    await flush_safety_gate()
    final_text = "".join(reply_parts) or "我在呀，有什么想聊的或需要我帮忙的吗？"
    if not reply_parts:
        await on_lane_token(final_text)
        await flush_safety_gate()
    loop.messages.append(UserMessage(content=build_user_content(message, media)))
    loop.messages.append(AssistantMessage(content=final_text))
    turn_ctx["mark_simple_done"](final_text)


_CABINET_EXPLICIT_MUTATION_KEYWORDS: tuple[str, ...] = (
    "入柜",
    "出柜",
    "移出护肤柜",
    "加入护肤柜",
    "录入护肤柜",
)
_CABINET_CONTAINER_NOUNS: tuple[str, ...] = (
    "护肤柜",
    "化妆柜",
)
_CABINET_MUTATION_VERBS: tuple[str, ...] = (
    "录入",
    "加到",
    "加入",
    "加进",
    "添加",
    "删",
    "移除",
    "移出",
    "替换",
    "换掉",
)
_REMINDER_KEYWORDS: tuple[str, ...] = (
    "提醒",
    "闹钟",
    "定时",
)
_REMEMBER_KEYWORDS: tuple[str, ...] = (
    "记住",
    "记一下",
    "记下来",
    "别忘了",
    "帮我记",
    "过敏",
    "不耐受",
    "备孕",
    "怀孕",
    "孕期",
    "哺乳期",
    "刚做完",
    "光子",
)


def _has_cabinet_mutation_intent(text: str, card_id: str | None = None) -> bool:
    if str(card_id or "").strip().startswith("skincare_cabinet:"):
        return True
    if any(k in text for k in _CABINET_EXPLICIT_MUTATION_KEYWORDS):
        return True
    if any(n in text for n in _CABINET_CONTAINER_NOUNS) and any(
        v in text for v in _CABINET_MUTATION_VERBS
    ):
        return True
    return False


def _pre_expose_domain_tools_for_turn(
    message: str,
    media: Sequence[str] | None,
    loop: Any,
    *,
    photo_ready_today: bool | None = None,
    deep_report_ready: bool | None = None,
    card_id: str | None = None,
) -> None:
    reg = getattr(loop, "tool_registry", None)
    avail = getattr(reg, "availability_state", None) if reg is not None else None
    diary_allowed = bool(not media and photo_ready_today is not False)
    report_ready_flag = deep_report_ready if deep_report_ready is not None else photo_ready_today
    report_allowed = bool(not media and report_ready_flag is not False)
    if avail is not None:
        to_disable: list[str] = []
        to_enable: list[str] = []
        if diary_allowed:
            to_enable.append("generate_skin_diary")
        else:
            to_disable.append("generate_skin_diary")
        if report_allowed:
            to_enable.append("deep_research")
        else:
            to_disable.append("deep_research")
        if to_disable and hasattr(avail, "disable"):
            avail.disable(*to_disable)
        if to_enable and hasattr(avail, "enable"):
            avail.enable(*to_enable)
    exp = getattr(reg, "exposure_state", None) if reg is not None else None
    if exp is None or not hasattr(exp, "expose"):
        return
    text = str(message or "")
    to_expose: list[str] = []
    if not media:
        if diary_allowed and ("肌肤日记" in text or "护肤日记" in text):
            to_expose.append("generate_skin_diary")
        if report_allowed and ("深度报告" in text or "深度肌肤报告" in text or "深度分析报告" in text):
            to_expose.append("deep_research")
    if any(k in text for k in _REMINDER_KEYWORDS):
        to_expose.append("manage_reminder")
    if any(k in text for k in _REMEMBER_KEYWORDS):
        to_expose.append("remember")
    if media:
        to_expose.extend(["mutate_skincare_cabinet", "analyze_image"])
    elif _has_cabinet_mutation_intent(text, card_id=card_id):
        to_expose.append("mutate_skincare_cabinet")
    if to_expose:
        exp.expose(*to_expose)


async def _run_agent_loop(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
    llm_override: Any | None = None,
) -> None:
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_safety_gate = turn_ctx["flush_safety_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    tool_result_events: list[dict[str, Any]] = turn_ctx["tool_result_events"]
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
        "turn_obs_meta": turn_ctx.get("obs_meta"),
    }

    photo_ready_today: bool | None = None
    deep_report_ready: bool | None = None
    msg_str = str(message or "")
    wants_diary = not media and ("肌肤日记" in msg_str or "护肤日记" in msg_str)
    wants_report = not media and (
        "深度报告" in msg_str or "深度肌肤报告" in msg_str or "深度分析报告" in msg_str
    )
    if wants_diary or wants_report:
        img_readiness = getattr(c, "image_analysis_readiness", None)
        if img_readiness is None and getattr(c, "image_repo", None) is not None:
            from Mojing.harness.readiness import ImageAnalysisReadiness

            img_readiness = ImageAnalysisReadiness(
                image_repo=getattr(c, "image_repo", None),
                document_repo=getattr(c, "document_repo", None),
                runtime_task_repo=getattr(c, "runtime_task_repo", None),
                skin_profile_repo=getattr(c, "skin_profile_repo", None),
            )
        if img_readiness is not None and hasattr(img_readiness, "get_latest_status"):
            try:
                img_status = await img_readiness.get_latest_status(tenant_key)
                photo_ready_today = bool(
                    getattr(img_status, "has_fresh_image_today", False)
                    and str(getattr(img_status, "phase", "") or "") in {"ready", "asset_available"}
                )
            except Exception as exc:
                logger.debug("pre_expose image readiness check skipped: {}", exc)
        if wants_report:
            dr_readiness = getattr(c, "deep_report_readiness", None)
            if dr_readiness is None and img_readiness is not None:
                from Mojing.harness.readiness import DeepReportReadiness

                dr_readiness = DeepReportReadiness(
                    document_repo=getattr(c, "document_repo", None),
                    image_repo=getattr(c, "image_repo", None),
                    skin_profile_repo=getattr(c, "skin_profile_repo", None),
                    image_analysis_readiness=img_readiness,
                    runtime_task_repo=getattr(c, "runtime_task_repo", None),
                )
            if dr_readiness is not None and hasattr(dr_readiness, "check_deep_report_handoff"):
                try:
                    dr_dec = await dr_readiness.check_deep_report_handoff(tenant_key)
                    deep_report_ready = bool(getattr(dr_dec, "allowed", False))
                except Exception as exc:
                    logger.debug("pre_expose deep_report readiness check skipped: {}", exc)

    _pre_expose_domain_tools_for_turn(
        message,
        media,
        loop,
        photo_ready_today=photo_ready_today,
        deep_report_ready=deep_report_ready,
        card_id=turn_ctx.get("card_id"),
    )

    turn_outcomes: list[dict[str, Any]] = []
    buffered_after_failure: list[str] = []
    has_unresolved_failure = False
    t_prev_event_ns = time.time_ns()
    dyn_sections = list(turn_ctx.get("dynamic_context_sections") or ())

    async for ev in loop.run(
        message,
        persist_user_input=True,
        dynamic_context_sections=dyn_sections,
        media=media,
        attention_packets=turn_ctx.get("attention_packets"),
        context_metadata=context_metadata,
        interrupt_event=interrupt_event,
        llm=llm_override,
    ):
        if isinstance(ev, TextEvent) and ev.token:
            t_prev_event_ns = time.time_ns()
            if has_unresolved_failure:
                buffered_after_failure.append(ev.token)
            else:
                await on_lane_token(ev.token)
        elif isinstance(ev, ToolResultEvent):
            t_tool_end_ns = time.time_ns()
            tool_result_events.append(
                {
                    "tool_name": ev.tool_name,
                    "arguments": ev.arguments,
                    "result": ev.result,
                    "source": "session_loop",
                }
            )
            outcome = parse_tool_outcome(ev.tool_name, ev.result)
            from Mojing.infra.pii_redactor import (
                sanitize_outbound_json_str,
                sanitize_outbound_text,
            )

            safe_tool_input: Any = {}
            if ev.arguments is not None:
                try:
                    safe_tool_input = json.loads(
                        sanitize_outbound_json_str(
                            json.dumps(ev.arguments, ensure_ascii=False)
                        )
                    )
                except (TypeError, ValueError, OverflowError):
                    safe_tool_input = sanitize_outbound_text(str(ev.arguments))[:500]
            observe_tool(
                ev.tool_name,
                start_time_ns=t_prev_event_ns,
                end_time_ns=t_tool_end_ns,
                input_data=safe_tool_input,
                output_data=sanitize_outbound_text(str(ev.result))[:1000],
                metadata={
                    "source": "session_loop",
                    "status": outcome.get("status"),
                },
                failure=(outcome.get("ok") is False or outcome.get("status") == "error"),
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
            await flush_safety_gate()
            final_text = "".join(reply_parts)
            turn_ctx["mark_simple_done"](final_text)
            return


def _select_standard_lane_llm(
    *,
    message: str,
    loop: Any,
    container: Any,
) -> Any:
    del message
    lite_llm = getattr(container, "lite_llm", None)
    mini_llm = getattr(container, "mini_llm", None)
    pro_llm = getattr(container, "llm", None)
    if mini_llm is None:
        return lite_llm or pro_llm

    cb = getattr(loop, "context_builder", None)
    active_skills = (
        getattr(cb, "active_skill_names", None)
        or getattr(cb, "loaded_skill_names", None)
        or getattr(cb, "_loaded_skills", None)
    )
    if active_skills:
        return lite_llm or mini_llm or pro_llm

    return mini_llm


async def run_self_hosted_main_turn(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    loc_token = set_turn_authorized_location(turn_ctx.get("authorized_location"))
    msg_token = set_turn_user_message(message)
    try:
        await _execute_self_hosted_main_turn(
            message=message,
            tenant_key=tenant_key,
            session_key=session_key,
            turn_ctx=turn_ctx,
        )
    finally:
        reset_turn_user_message(msg_token)
        reset_turn_authorized_location(loc_token)


async def _execute_self_hosted_main_turn(
    *,
    message: str,
    tenant_key: str,
    session_key: str,
    turn_ctx: dict[str, Any],
) -> None:
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")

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
        forced_lane=turn_ctx.get("forced_lane"),
    )
    t_route_end_ns = time.time_ns()

    obs_meta = turn_ctx.get("obs_meta")
    if isinstance(obs_meta, dict):
        obs_meta["selected_lane"] = decision.lane
        obs_meta["router_source"] = decision.source
    record_turn_span(
        name="intent_router",
        as_type="chain",
        start_time_ns=t_route_start_ns,
        end_time_ns=t_route_end_ns,
        input_data=message[:300],
        output_data={"lane": decision.lane, "source": decision.source},
        metadata={"lane": decision.lane, "source": decision.source},
    )

    if decision.lane == RouteLane.CHAT.value:
        await _run_chat_lane(message=message, turn_ctx=turn_ctx, tenant_key=tenant_key)
        return

    if decision.lane == RouteLane.STANDARD.value:
        selected_standard_llm = _select_standard_lane_llm(
            message=message,
            loop=loop,
            container=c,
        )
        await _run_agent_loop(
            message=message,
            tenant_key=tenant_key,
            session_key=session_key,
            turn_ctx=turn_ctx,
            llm_override=selected_standard_llm,
        )
        return

    await _run_agent_loop(
        message=message,
        tenant_key=tenant_key,
        session_key=session_key,
        turn_ctx=turn_ctx,
        llm_override=getattr(c, "llm", None),
    )


__all__ = [
    "PreRouteDecision",
    "parse_tool_outcome",
    "route_main_turn",
    "run_self_hosted_main_turn",
    "verify_turn_factuality",
]
