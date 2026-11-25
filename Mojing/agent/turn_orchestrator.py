"""Mojing 三档一次性前置分流路由与 MojingSessionLoop 统一执行中枢。

彻底取消“规则正则快通道 / 小模型失败 / Pro 重试”串行瀑布，采用单次分流直接执行：
- chat（Mini 档）：0 工具极速寒暄；
- standard（Lite 档）：承载 80%+ 日常问答、天气/护肤柜/硬件/提醒/记忆等单跳或常规工具流（完整工具 + Prefix Cache）；
- hard（Pro 档）：媒体图像、卡片回传、系统事件与跨周期深度分析/报告等重推理链路（完整工具 + Prefix Cache）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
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
from Mojing.context.types import ToolCall
from Mojing.tools.weather import (
    reset_turn_authorized_location,
    set_turn_authorized_location,
)

_NEGATIVE_OR_CAUTION_RE = re.compile(
    r"(未|没|没有|没能|未能|暂未|尚未|不能|无法|失败|出错|异常|不要说|别说|切勿|严禁|停止|拦截|驳回|不是)"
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
    "remember": "这条记忆这次还没有写入成功，请稍后再试。",
}
_STATUS_QUERY_TOOLS = frozenset({"check_runtime_status"})


def parse_tool_outcome(tool_name: str, raw_content: Any) -> dict[str, Any]:
    """从工具原始返回文本或字典解析结构化执行状态，供终态事实性兜底校验使用。"""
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
    """判定单次工具结果是否属于失败/未生效。"""
    if outcome.get("ok") is False:
        return True
    tool_name = str(outcome.get("tool_name") or outcome.get("name") or "").strip()
    if outcome.get("ok") is True and tool_name in _STATUS_QUERY_TOOLS:
        return False
    action = str(outcome.get("action") or "").strip().lower()
    if action in {"blocked", "deferred", "failed", "error", "no_change"}:
        return True
    status = str(outcome.get("status") or "").strip().lower()
    if status in {"failed", "error"}:
        return True
    reason = str(outcome.get("reason") or outcome.get("error_code") or "").strip().lower()
    return reason.endswith(("_failed", "_error"))


def _collect_unresolved_failures(
    tool_outcomes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """按工具名归并本轮最终未解决的工具失败记录。"""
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
    """检测回复分句是否包含未经工具支撑的正向完成断言。"""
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
    """为工具失败场景构造真实保守的替代说明文案。"""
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


_DEVICE_CONTROL_CLAIM_RE = re.compile(
    r"(?:已经|已为你|已帮您|已帮你|已成功|马上帮你|这就帮你).{0,10}(?:调整|调亮|调暗|打开|关闭|切换).{0,10}(?:魔镜|镜子|灯光|光亮|亮度|色温|护肤光)"
)


def verify_turn_factuality(
    reply_text: str,
    tool_outcomes: Sequence[Mapping[str, Any]],
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """对照本轮工具结构化执行状态校验终态回复，拦截工具失败或未执行设备控制却口头宣称成功的幻觉。"""
    failures = _collect_unresolved_failures(tool_outcomes)
    if failures and _has_positive_completion_claim(reply_text):
        primary = failures[-1]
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
    """按参数规格获取并缓存 Mini 档对话模型实例。"""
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
    """三档路由决策载体。"""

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
    """三档一次性分流：L0 协议信号 -> L1 本地 ONNX MiniLM -> Mini/Lite/Pro。"""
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


async def _run_chat_lane(
    *,
    message: str,
    turn_ctx: dict[str, Any],
) -> None:
    """Mini 档：0 工具极速寒暄回复。"""
    c = turn_ctx["container"]
    loop = turn_ctx["loop"]
    media = turn_ctx.get("media")
    on_lane_token = turn_ctx["on_lane_token"]
    flush_safety_gate = turn_ctx["flush_safety_gate"]
    reply_parts: list[str] = turn_ctx["reply_parts"]
    interrupt_event = turn_ctx.get("interrupt_event")

    mini_llm = _resolve_mini_chat_model(
        c,
        fallback_chat_model=getattr(c, "lite_llm", None) or getattr(c, "llm", None),
        max_tokens=96,
        temperature=0.5,
    )
    if mini_llm is None:
        raise RuntimeError("Mini chat model is unavailable for chat lane")

    recent = [
        m
        for m in getattr(loop, "messages", [])[-4:]
        if isinstance(m, (UserMessage, AssistantMessage))
    ]
    lc_msgs = [
        SystemMessage(
            content="你是`魔镜`，一个温暖贴心、真诚自然的AI朋友（面向所有用户，不要使用姐妹/宝子/闺蜜等带性别偏向的称呼）。用1句自然简短的话回应用户的问候或闲聊。"
        ),
        *recent,
        UserMessage(content=message),
    ]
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


_DIRECT_TASK_DISQUALIFY_MARKERS = (
    "?",
    "？",
    "吗",
    "呢",
    "啥",
    "什么",
    "怎么",
    "为啥",
    "为什么",
    "哪里",
    "哪儿",
    "意思",
    "解读",
    "解释",
    "对比",
    "别",
    "不要",
    "不用",
    "取消",
    "看",
    "查",
)
_DIRECT_TASK_REFRESH_VERBS = ("重新生成", "再生成", "再来一版", "刷新", "重做")
_DIRECT_TASK_CREATE_VERBS = ("生成", "做", "来一份", "出一份", "弄一份", "开始")


def _resolve_direct_async_task_intent(
    message: str,
) -> tuple[str, dict[str, Any]] | None:
    """识别无歧义的「生成/刷新肌肤日记」或「生成/刷新深度报告」直连任务指令。"""
    clean = str(message or "").strip()
    if not clean or len(clean) > 32:
        return None
    if any(m in clean for m in _DIRECT_TASK_DISQUALIFY_MARKERS):
        return None
    is_refresh = any(v in clean for v in _DIRECT_TASK_REFRESH_VERBS)
    is_create = any(v in clean for v in _DIRECT_TASK_CREATE_VERBS)
    if not (is_refresh or is_create):
        return None
    if "肌肤日记" in clean or "护肤日记" in clean:
        args = {"regeneration_reason": "用户明确要求重新生成肌肤日记"} if is_refresh else {}
        return ("generate_skin_diary", args)
    if "深度报告" in clean or "深度肌肤报告" in clean or "深度分析报告" in clean:
        return ("deep_research", {})
    return None


def _direct_async_task_reply(tool_name: str, outcome: Mapping[str, Any]) -> str:
    """代码常量门禁/提交状态回复（资格门禁与状态引导由代码常量给出，不走二次模型改写）。"""
    status = str(outcome.get("status") or "").strip().lower()
    if outcome.get("ok") is False or status in {"failed", "error"}:
        return _TOOL_FALLBACK_COPY.get(tool_name, "当前操作暂时未能提交成功，请稍后再试。")
    action = str(outcome.get("action") or "").strip().lower()
    reason = str(outcome.get("reason") or "").strip().lower()
    phase = str(outcome.get("phase") or "").strip().lower()
    if tool_name == "generate_skin_diary":
        if action == "submitted":
            return "已经帮你提交今日肌肤日记的生成任务，预计 3 分钟内完成，你可以在下方「肌肤日记」卡片查看实时进度哦。"
        if reason == "existing_diary_requires_refresh_intent":
            return "今天已经为你生成过一份肌肤日记啦，可以直接点击底部「肌肤」查看今日护肤安排；如果想重新生成，跟我说「刷新今日肌肤日记」就可以哦。"
        if reason in {
            "skin_diary_generation_running",
            "already_submitted_in_window",
            "already_submitted_in_turn",
        } or phase == "in_progress":
            return "你的今日肌肤日记正在后台生成中，稍等片刻就能在卡片或底部「肌肤」页查看啦。"
        if reason == "missing_image_analysis":
            return "今天还没有清晰正脸测肤照，还不能生成今日肌肤日记哦～先拍一张光线充足的清晰正脸自拍发给我，测完肤况后我马上帮你生成。"
        return _TOOL_FALLBACK_COPY["generate_skin_diary"]

    if action == "submitted":
        return "已经帮你提交深度肌肤报告的生成任务，预计 5 分钟内完成，你可以在下方卡片或底部「报告」页查看实时进度哦。"
    if reason == "deep_report_already_today":
        return "今天已经为你生成过一份深度肌肤报告啦～你可以直接点击底部「报告」查看最新报告；如果想重新生成一版，跟我说「重新生成深度报告」就可以哦。"
    if reason in {
        "deep_report_running",
        "already_submitted_in_window",
        "already_submitted_in_turn",
    } or phase == "in_progress":
        return "你的深度肌肤报告正在生成中，可以点击卡片或底部「报告」页查看实时进度哦。"
    if reason == "image_analysis_running":
        return "你的面部自拍还在基础分析中，等几秒钟分析完成后再跟我说「生成深度报告」就可以啦。"
    if reason == "need_fresh_photo":
        return "生成深度报告需要使用 24 小时内的清晰正脸照哦～先拍一张光线充足的清晰正脸自拍发给我，之后就能为你生成专属深度报告啦。"
    if reason == "minor_consent_required":
        return str(outcome.get("message_focus") or "当前账号未完成未成年人监护授权，暂无法生成深度报告。")
    return _TOOL_FALLBACK_COPY["deep_research"]


_WEATHER_STRIP_RE = re.compile(
    r"(?:今天|今日|明天|明日|后天|未来|这几天|几天|这周|本周|下周|周末|的|天气|气温|温度|紫外线|防晒|出行|湿度|预报|情况|如何|怎么样|怎样|好不好|冷不冷|热不热|吗|呢|啊|呀|哦|吧|？|\?|\s)+"
)
_WEATHER_DISQUALIFY_RE = re.compile(
    r"(护肤柜|化妆柜|护肤品|化妆品|深度报告|肌肤日记|拍照|自拍|提醒|日程|绑定|配网|成分|精华|面霜|洁面)"
)
_LOCAL_SELF_LOC_WORDS = frozenset({"我所在地", "所在地", "我这边", "这边", "当地", "本地", "当前位置", "当前城市", "这里"})
_NON_CITY_SHORT_REPLIES = frozenset(
    {
        "你好",
        "您好",
        "谢谢",
        "感谢",
        "好的",
        "好呀",
        "不用",
        "不用了",
        "算了",
        "再见",
        "拜拜",
        "哈哈",
        "嗯嗯",
        "可以",
        "行吧",
        "没有",
        "没了",
        "稍后再说",
        "补充细节",
        "先按这个来",
        "功能指南",
        "做肌肤日记",
        "深度报告",
    }
)
_CABINET_LIST_DISQUALIFY_RE = re.compile(
    r"(搭配|叠涂|叠加|先涂|后涂|顺序|早上|早间|晚上|晚间|冲突|打架|刺激|适合|怎么用|用法|成分|添加|加到|加入|录入|删除|删掉|移除|替换|换成)"
)


def _resolve_direct_cabinet_list_intent(message: str) -> bool:
    """识别纯只读「护肤柜/化妆柜里有什么」清单查询（不含搭配/用法/增删改）。"""
    clean = str(message or "").strip()
    if not clean or len(clean) > 24:
        return False
    if _CABINET_LIST_DISQUALIFY_RE.search(clean):
        return False
    has_target = any(k in clean for k in ("护肤柜", "化妆柜", "护肤品", "化妆品", "柜子", "柜里"))
    has_list_q = any(k in clean for k in ("有什么", "都有什么", "有哪些", "都有哪些", "有什么东西", "看看", "查一下", "查下", "清单", "列表"))
    return has_target and has_list_q


def _format_direct_cabinet_list_reply(outcome: Mapping[str, Any]) -> str:
    if outcome.get("ok") is False or str(outcome.get("status") or "") == "query_failed":
        return "护肤柜查询暂时失败了，请稍后再试一次哦。"
    products = outcome.get("products")
    if not isinstance(products, list) or not products:
        return "你的护肤柜里目前还没有在用的产品哦～可以点击左下角「功能指南」或前往底部「护肤」页拍照录入。"
    lines = ["你当前在用的护肤柜产品有这些："]
    for item in products:
        if not isinstance(item, Mapping):
            continue
        brand = str(item.get("brand") or "").strip()
        name = str(item.get("product_name") or "").strip()
        cat = str(item.get("category") or "").strip()
        label = f"{brand} {name}".strip() if brand and brand not in name else (name or brand)
        if not label:
            continue
        lines.append(f"• {label}（{cat}）" if cat else f"• {label}")
    return "\n".join(lines)


def _extract_weather_city(text: str) -> str:
    candidate = _WEATHER_STRIP_RE.sub("", str(text or "").strip())
    candidate = re.sub(r"^(?:那|那么|请问|帮我查一下|帮我查下|帮我查|查询|查一下|查下|看看|看下|想知道|告诉我)", "", candidate).strip()
    if candidate in _LOCAL_SELF_LOC_WORDS or candidate in _NON_CITY_SHORT_REPLIES:
        return ""
    if 2 <= len(candidate) <= 10 and re.fullmatch(r"[\u4e00-\u9fa5]+", candidate):
        return candidate
    return ""


def _extract_recent_weather_context(
    loop_messages: Sequence[Any],
) -> tuple[bool, str, str]:
    """从最近对话提取：(上一轮助手是否刚追问城市, 最近确认过的天气城市, 上一轮时间范围)。"""
    msgs = list(loop_messages)[-8:]
    asked_city = False
    last_city = ""
    pending_scope = "today"

    for idx in range(len(msgs) - 1, -1, -1):
        msg = msgs[idx]
        content = str(getattr(msg, "content", "") or "").strip()
        role = str(getattr(msg, "role", "") or getattr(msg, "type", "")).lower()
        is_assistant = isinstance(msg, AssistantMessage) or role in {"assistant", "ai"}
        if idx == len(msgs) - 1 and is_assistant:
            if ("城市" in content or "地区" in content) and (
                "天气" in content or "告诉" in content or "哪个" in content or "哪座" in content
            ):
                asked_city = True
                # 回看紧邻的用户提问提取时间范围
                if idx >= 1:
                    prev_u = str(getattr(msgs[idx - 1], "content", "") or "")
                    if "明天" in prev_u or "明日" in prev_u:
                        pending_scope = "tomorrow"
                    elif any(k in prev_u for k in ("后天", "未来", "几天", "这周")):
                        pending_scope = "next_days"

        tcs = getattr(msg, "tool_calls", None) or []
        for tc in reversed(tcs):
            if isinstance(tc, Mapping) and tc.get("name") == "query_weather":
                args = tc.get("args") or tc.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (TypeError, ValueError) as exc:
                        logger.debug("weather tool_calls args json parse skipped: {}", exc)
                        args = {}
                loc = str((args or {}).get("location") or "").strip()
                if loc and loc != "current" and not last_city:
                    last_city = loc
                    break

        if not last_city and is_assistant and any(w in content for w in ("℃", "气温", "紫外线", "预报")):
            m = re.match(r"^([\u4e00-\u9fa5]{2,8}?)(?:现在|当前|今天|今日|明天|明日|后天|未来|是)", content)
            if m:
                cand = _extract_weather_city(m.group(1))
                if cand:
                    last_city = cand

        if last_city and not asked_city:
            break

    return asked_city, last_city, pending_scope


def _resolve_direct_weather_intent(
    message: str,
    *,
    loop_messages: Sequence[Any] = (),
    authorized_location: dict[str, Any] | None = None,
) -> dict[str, str] | None:
    """识别单轮及多轮追问天气意图（支持无城市秒回追问、城市补答、切换城市、切换明后天）。"""
    clean = str(message or "").strip()
    if not clean or len(clean) > 28:
        return None
    if _WEATHER_DISQUALIFY_RE.search(clean):
        return None

    has_weather_kw = any(k in clean for k in ("天气", "气温", "紫外线"))
    has_time_followup = any(k in clean for k in ("明天呢", "明日呢", "后天呢", "那明天", "那后天", "这周末呢"))
    asked_city, recent_weather_city, pending_scope = _extract_recent_weather_context(loop_messages)

    time_scope = pending_scope if (asked_city and not any(k in clean for k in ("今天", "今日", "明天", "明日", "后天", "未来", "几天"))) else "today"
    if "明天" in clean or "明日" in clean:
        time_scope = "tomorrow"
    elif any(k in clean for k in ("后天", "未来", "几天", "这周", "本周", "周末")):
        time_scope = "next_days"

    has_auth_loc = isinstance(authorized_location, dict) and bool(authorized_location)
    explicit_self_loc = any(w in clean for w in _LOCAL_SELF_LOC_WORDS)

    if has_weather_kw:
        city = "current" if (explicit_self_loc and has_auth_loc) else _extract_weather_city(clean)
        if not city and has_auth_loc:
            city = "current"
        if not city and recent_weather_city and not explicit_self_loc:
            city = recent_weather_city
        if not city:
            return {"action": "ask_city", "time_scope": time_scope}
        return {"location": city, "time_scope": time_scope}

    # 多轮追问场景：上一轮刚问了城市或刚回答过天气
    if asked_city or recent_weather_city:
        if explicit_self_loc and has_auth_loc:
            return {"location": "current", "time_scope": time_scope}
        if has_time_followup:
            city = _extract_weather_city(clean) or recent_weather_city or ("current" if has_auth_loc else "")
            if city:
                return {"location": city, "time_scope": time_scope}
        # 纯城市补答或切换（如「沈阳」「北京」）
        stripped = clean.rstrip("市省区县呢啊呀吧？?")
        if (
            stripped not in _NON_CITY_SHORT_REPLIES
            and 2 <= len(stripped) <= 6
            and re.fullmatch(r"[\u4e00-\u9fa5]+", stripped)
            and not any(v in stripped for v in ("什么", "怎么", "为什么", "哪里", "多少", "可以", "需要"))
        ):
            return {"location": stripped, "time_scope": time_scope}

    return None


def _format_direct_weather_reply(
    message: str, location_req: str, outcome: Mapping[str, Any]
) -> str | None:
    """将 query_weather 返回的真实结构化 user_visible_summary 直接整理为自然回复（0 LLM 延迟）。"""
    summary = str(outcome.get("user_visible_summary") or "").strip()
    if not summary:
        return None
    if "后天" in message and "未来几天预报：" in summary:
        lines = [ln.strip() for ln in summary.splitlines() if ln.strip()]
        fc_line = next((ln for ln in lines if ln.startswith("未来几天预报：")), "")
        tip_line = lines[-1] if len(lines) >= 2 and not lines[-1].startswith("未来几天预报：") else ""
        fc_items = [seg.strip() for seg in fc_line.removeprefix("未来几天预报：").split("；") if seg.strip()]
        if len(fc_items) >= 3:
            place = str(outcome.get("location_query") or location_req or "").strip()
            if place == "current":
                place = ""
            parts = [p for p in fc_items[2].split(" ") if p]
            if len(parts) >= 3:
                day_str, desc_str, temp_str = parts[0], parts[1], parts[2]
                base = f"{place}后天（{day_str}）预计{desc_str}，气温 {temp_str}。"
            else:
                base = f"{place}后天预计 {fc_items[2]}。"
            return f"{base}{tip_line}" if tip_line else base
    return " ".join(ln.strip() for ln in summary.splitlines() if ln.strip())


def _pre_expose_domain_tools_for_turn(
    message: str, media: Sequence[str] | None, loop: Any
) -> None:
    """对明确涉及肌肤日记/深度报告/护肤柜变更的单轮请求直接解锁对应工具，省去 load_skill 中转轮次。"""
    reg = getattr(loop, "tool_registry", None)
    exp = getattr(reg, "exposure_state", None) if reg is not None else None
    if exp is None or not hasattr(exp, "expose"):
        return
    text = str(message or "")
    to_expose: list[str] = []
    if "肌肤日记" in text or "护肤日记" in text:
        to_expose.append("generate_skin_diary")
    if "深度报告" in text or "深度肌肤报告" in text or "深度分析报告" in text:
        to_expose.append("deep_research")
    if media or any(k in text for k in ("护肤柜", "化妆柜", "入柜", "录入", "加到", "添加")):
        to_expose.extend(["mutate_skincare_cabinet", "analyze_image"])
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
    """Lite (`standard`) 与 Pro (`hard`) 共享的 MojingSessionLoop 统一执行通道。"""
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

    if (
        not media
        and not turn_ctx.get("card_id")
        and not turn_ctx.get("option_id")
    ):
        direct_intent = _resolve_direct_async_task_intent(message)
        reg = getattr(loop, "tool_registry", None)
        if (
            direct_intent is not None
            and reg is not None
            and hasattr(reg, "execute")
            and direct_intent[0] in set(getattr(reg, "tool_names", ()))
        ):
            t_name, t_args = direct_intent
            exp = getattr(reg, "exposure_state", None)
            if exp is not None and hasattr(exp, "expose"):
                exp.expose(t_name)
            t_start_ns = time.time_ns()
            res = await reg.execute(
                ToolCall(
                    id=f"direct_{uuid.uuid4().hex[:12]}",
                    name=t_name,
                    arguments=t_args,
                ),
                interrupt_event=interrupt_event,
                runtime_context={
                    **context_metadata,
                    "query": message,
                    "user_query": message,
                },
            )
            t_end_ns = time.time_ns()
            t_content = str(getattr(res, "content", res))
            tool_result_events.append(
                {
                    "tool_name": t_name,
                    "arguments": t_args,
                    "result": t_content,
                    "source": "direct_async_task",
                }
            )
            outcome = parse_tool_outcome(t_name, t_content)
            observe_tool(
                t_name,
                start_time_ns=t_start_ns,
                end_time_ns=t_end_ns,
                input_data=t_args,
                output_data=t_content[:1000],
                metadata={"source": "direct_async_task", "status": outcome.get("status")},
                failure=(outcome.get("ok") is False or outcome.get("status") == "error"),
            )
            if callable(extract_card) and on_card is not None and queue is not None:
                card_payload = extract_card(t_content)
                if card_payload is not None:
                    await queue.put(on_card(card_payload))
            reply_text = _direct_async_task_reply(t_name, outcome)
            await on_lane_token(reply_text)
            await flush_safety_gate()
            loop.messages.append(UserMessage(content=build_user_content(message, media)))
            loop.messages.append(AssistantMessage(content=reply_text))
            final_text = "".join(reply_parts) or reply_text
            turn_ctx["mark_simple_done"](final_text)
            return

        if (
            reg is not None
            and hasattr(reg, "execute")
            and "list_skincare_cabinet" in set(getattr(reg, "tool_names", ()))
            and _resolve_direct_cabinet_list_intent(message)
        ):
            t_start_ns = time.time_ns()
            cab_args = {"scope": "in_cabinet", "limit": 20}
            res = await reg.execute(
                ToolCall(
                    id=f"cab_{uuid.uuid4().hex[:12]}",
                    name="list_skincare_cabinet",
                    arguments=cab_args,
                ),
                interrupt_event=interrupt_event,
                runtime_context={
                    **context_metadata,
                    "query": message,
                    "user_query": message,
                },
            )
            t_end_ns = time.time_ns()
            t_content = str(getattr(res, "content", res))
            tool_result_events.append(
                {
                    "tool_name": "list_skincare_cabinet",
                    "arguments": cab_args,
                    "result": t_content,
                    "source": "direct_cabinet_list",
                }
            )
            outcome = parse_tool_outcome("list_skincare_cabinet", t_content)
            observe_tool(
                "list_skincare_cabinet",
                start_time_ns=t_start_ns,
                end_time_ns=t_end_ns,
                input_data=cab_args,
                output_data=t_content[:1000],
                metadata={"source": "direct_cabinet_list", "status": outcome.get("status")},
                failure=(outcome.get("ok") is False or outcome.get("status") == "error"),
            )
            if callable(extract_card) and on_card is not None and queue is not None:
                card_payload = extract_card(t_content)
                if card_payload is not None:
                    await queue.put(on_card(card_payload))
            reply_text = _format_direct_cabinet_list_reply(outcome)
            await on_lane_token(reply_text)
            await flush_safety_gate()
            loop.messages.append(UserMessage(content=build_user_content(message, media)))
            loop.messages.append(AssistantMessage(content=reply_text))
            final_text = "".join(reply_parts) or reply_text
            turn_ctx["mark_simple_done"](final_text)
            return

        weather_intent = _resolve_direct_weather_intent(
            message,
            loop_messages=getattr(loop, "messages", ()),
            authorized_location=turn_ctx.get("authorized_location"),
        )
        if weather_intent is not None and weather_intent.get("action") == "ask_city":
            ask_text = "请问你想查询哪个城市的天气呢？告诉我城市名我马上帮你查～"
            await on_lane_token(ask_text)
            await flush_safety_gate()
            loop.messages.append(UserMessage(content=build_user_content(message, media)))
            loop.messages.append(AssistantMessage(content=ask_text))
            final_text = "".join(reply_parts) or ask_text
            turn_ctx["mark_simple_done"](final_text)
            return

        if (
            weather_intent is not None
            and reg is not None
            and hasattr(reg, "execute")
            and "query_weather" in set(getattr(reg, "tool_names", ()))
        ):
            t_start_ns = time.time_ns()
            w_args = {
                "location": weather_intent["location"],
                "focus": "skincare",
                "time_scope": weather_intent["time_scope"],
            }
            res = await reg.execute(
                ToolCall(
                    id=f"weather_{uuid.uuid4().hex[:12]}",
                    name="query_weather",
                    arguments=w_args,
                ),
                interrupt_event=interrupt_event,
                runtime_context={
                    **context_metadata,
                    "query": message,
                    "user_query": message,
                },
            )
            t_end_ns = time.time_ns()
            t_content = str(getattr(res, "content", res))
            tool_result_events.append(
                {
                    "tool_name": "query_weather",
                    "arguments": w_args,
                    "result": t_content,
                    "source": "direct_weather",
                }
            )
            outcome = parse_tool_outcome("query_weather", t_content)
            observe_tool(
                "query_weather",
                start_time_ns=t_start_ns,
                end_time_ns=t_end_ns,
                input_data=w_args,
                output_data=t_content[:1000],
                metadata={"source": "direct_weather", "status": outcome.get("status")},
                failure=(outcome.get("ok") is False or outcome.get("status") == "error"),
            )
            if outcome.get("ok") is True:
                direct_reply = _format_direct_weather_reply(
                    message, weather_intent["location"], outcome
                )
                if direct_reply:
                    await on_lane_token(direct_reply)
                    await flush_safety_gate()
                    loop.messages.append(
                        UserMessage(content=build_user_content(message, media))
                    )
                    loop.messages.append(AssistantMessage(content=direct_reply))
                    final_text = "".join(reply_parts) or direct_reply
                    turn_ctx["mark_simple_done"](final_text)
                    return
            elif str(outcome.get("reason") or "") in {"location_not_found", "no_authorized_location"}:
                not_found_reply = "暂时没查到这个地区的天气，麻烦确认一下具体的城市名称再告诉我哦～"
                await on_lane_token(not_found_reply)
                await flush_safety_gate()
                loop.messages.append(
                    UserMessage(content=build_user_content(message, media))
                )
                loop.messages.append(AssistantMessage(content=not_found_reply))
                final_text = "".join(reply_parts) or not_found_reply
                turn_ctx["mark_simple_done"](final_text)
                return

            mini_llm = _resolve_mini_chat_model(
                c,
                fallback_chat_model=(
                    getattr(c, "mini_llm", None)
                    or getattr(c, "lite_llm", None)
                    or getattr(c, "llm", None)
                ),
                max_tokens=160,
                temperature=0.3,
            )
            if mini_llm is not None:
                lc_msgs = [
                    SystemMessage(
                        content="你是`魔镜`。请根据下面提供的实时天气数据，用1-2句自然温暖的中文直接回答用户的天气提问，并顺带一句简短护肤/防晒提醒；严禁编造数据。"
                    ),
                    UserMessage(content=f"用户问题：{message}\n实时天气数据：{t_content[:1500]}"),
                ]
                async for chunk in mini_llm.astream(lc_msgs):
                    if interrupt_event is not None and interrupt_event.is_set():
                        raise asyncio.CancelledError
                    if isinstance(chunk, AssistantMessageChunk) and chunk.content:
                        await on_lane_token(str(chunk.content))
                await flush_safety_gate()
                final_text = "".join(reply_parts) or "暂时没有查到完整天气信息，请稍后再试。"
                loop.messages.append(UserMessage(content=build_user_content(message, media)))
                loop.messages.append(AssistantMessage(content=final_text))
                turn_ctx["mark_simple_done"](final_text)
                return

    _pre_expose_domain_tools_for_turn(message, media, loop)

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
                except Exception:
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
    """在 `standard` 档内按当前会话是否已激活多轮场景 skill 选择执行模型：
    - 常规 `standard` 回合默认使用预热好 Prefix Cache 的 `mini_llm`；
    - 若当前会话已通过 `load_skill` 激活多轮场景剧本，则使用 `lite_llm`。
    """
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
    """绑定本轮实时授权位置上下文并执行三档主对话回合。"""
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
    """单次三档分流后直接派发至 Mini (`chat`) / Lite (`standard`) / Pro (`hard`)。"""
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
        if (
            not media
            and _resolve_direct_weather_intent(
                message,
                loop_messages=getattr(loop, "messages", ()),
                authorized_location=turn_ctx.get("authorized_location"),
            )
            is not None
        ):
            await _run_agent_loop(
                message=message,
                tenant_key=tenant_key,
                session_key=session_key,
                turn_ctx=turn_ctx,
                llm_override=_select_standard_lane_llm(
                    message=message, loop=loop, container=c
                ),
            )
            return
        await _run_chat_lane(message=message, turn_ctx=turn_ctx)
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
