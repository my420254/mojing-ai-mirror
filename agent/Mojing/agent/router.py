"""Mojing 应用层三级级联意图路由器（L0 确定性协议护栏 + L1 ONNX 语义向量分类器 + L2 上下文二分类兜底）。

通过低延迟、高精度分级策略，将每轮用户请求分流至四条专家通道之一：
- chat：纯寒暄与简单礼貌应答（Mini 模型，0 工具，搭配首字提示词）；
- knowledge：纯通用护肤科普与硬件参数说明书问答（Lite 模型，0 工具，短提示词）；
- action：硬件灯光、亮度、色温与音量控制（Lite 模型，仅开放 device_command/device_status 2 个工具）；
- hard：拍照测肤、护肤柜操作、实时天气、多意图复合指令、任务进度查询与多步复杂工作流（Pro 主模型 + 全工具池）。

设计原则：
1. L0 仅保留确定性协议信号（媒体附件、系统事件、进度轮询、邀拍确认、空文本、闭集短寒暄、硬件参数问句屏蔽）；
2. L1 使用本地量化 ONNX 模型（MiniLM 多语言句向量 + 线性头）实现中英文及口语泛化，并通过双阈值灰区 Fail-Open 兜底至 `hard`；
3. L2 针对长句 `knowledge` 候选项结合最近 4 轮对话上下文由 `mini_llm` 二次核验，超时或异常一律 Fail-Open 回退至 `hard`。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from loguru import logger

from Mojing.agent.semantic_router import (
    SemanticRouteResult,
    aroute_semantic,
    get_semantic_router,
    normalize_router_text,
)


class RouteLane(str, Enum):
    CHAT = "chat"
    KNOWLEDGE = "knowledge"
    ACTION = "action"
    HARD = "hard"


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """单轮意图路由决策详情，用于线上日志追踪、准确率基准评测与故障诊断。"""

    lane: RouteLane
    source: str
    top1_lane: str
    top1_prob: float
    margin: float
    probs: dict[str, float]
    latency_ms: float
    error: str | None = None


# =============================================================================
# L0 确定性协议与安全护栏（不再维护脆弱的百条业务口语词表）
# =============================================================================

# 判空保护：文本至少包含 1 个中文字、英文字母或数字才具备语义
_HAS_SEMANTIC_CHAR_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff]")

# 规则 1：系统事件 / 图片回传标记
_HARD_SYSTEM_EVENTS = (
    "[设备/系统事件]",
    "[设备事件]",
    "[系统事件]",
    "照片已回传",
    "快分析事实",
)

# 规则 2：异步任务进度 / 结果轮询词
_PROGRESS_PATTERNS = re.compile(
    r"(好了没|生成了吗|出来了吗|完成了吗|日记出来了吗|报告好了吗|同步了吗|记录好了吗|"
    r"进度怎么样|现在完成了吗|有进度吗|什么进度|进度如何|出结果了吗|做好了吗)"
)

# 规则 3：邀拍上下文同意词闭集
_PHOTO_AGREE_TOKENS = frozenset(
    {
        "好",
        "好啊",
        "好的",
        "好的呀",
        "好呀",
        "行",
        "行啊",
        "行呀",
        "可以",
        "可以啊",
        "可以呀",
        "拍吧",
        "你拍",
        "拍一张",
        "拍一张吧",
        "开始",
        "开始吧",
        "行先拍一下",
        "先拍一下",
        "拍一下",
        "来吧",
        "拍",
        "好啊拍吧",
    }
)

_INVITE_PHOTO_KEYWORDS = (
    "你说可以我再拍",
    "你说好我再拍",
    "拍一张照片",
    "拍张照片",
    "拍张照",
    "拍一张",
    "拍个照",
    "拍一下皮肤",
    "拍一下",
    "看看你现在的皮肤",
    "看看皮肤",
    "给你拍一张",
    "帮你拍一张",
    "我再拍",
    "邀拍",
    "自拍",
    "再来一张",
)

# 规则 4：硬件规格 / 说明书参数询问护栏（命中间接询问设备规格时，强制屏蔽 ACTION，防止误控硬件）
_HARDWARE_SPEC_PATTERN = re.compile(
    r"(说明书|显色指数|多少尼特|几尼特|尼特|瓦数|多大功率|功率|流明|色温参数|"
    r"参数.*区别|模式.*区别|光和.*区别|有什么区别|最大亮度是多少|最低亮度是多少|"
    r"有哪些.*模式|几种.*模式|多少种.*灯)"
)

# 规则 4b：动作 + 伴随连接词的显式多意图复合句护栏（严禁只进 ACTION 丢弃“顺便/顺带/然后/并且”后的第二诉求）
_ACTION_CLAUSE_CUE = re.compile(
    r"(开灯|关灯|调亮|调暗|亮度|色温|音量|声音|静音|灯光|补光灯|镜前灯|"
    r"护肤光|通勤光|元气光|约会光|直播光|晚宴光|卸妆光|阅读光|"
    r"turn\s+(?:on|off)|dim\s+the|volume\s+(?:up|down)|mute)",
    re.IGNORECASE,
)
_COMPOUND_MULTI_CONNECTOR = re.compile(r"(顺便|顺带|顺手|然后再|另外|并且)")

# 规则 5：闭集短寒暄与感谢告别词（仅在归一化整句精准匹配时生效，杜绝“你好，我脸上总泛红...”误漏）
_PURE_FAREWELL_OR_THANKS = frozenset(
    {
        "谢谢",
        "谢谢你",
        "谢谢啦",
        "谢谢你啦",
        "多谢",
        "多谢啦",
        "好的谢谢",
        "非常感谢",
        "感谢",
        "thanks",
        "thankyou",
        "晚安",
        "再见",
        "拜拜",
        "bye",
        "byebye",
        "goodbye",
        "退下",
        "退下吧",
        "休眠",
        "闭嘴",
    }
)

_PURE_CHAT_EXACT = _PURE_FAREWELL_OR_THANKS | frozenset(
    {
        "在吗",
        "在不在",
        "在么",
        "你在吗",
        "你还在吗",
        "在呀",
        "你好",
        "你好呀",
        "你好啊",
        "哈喽",
        "hello",
        "hi",
        "嗨",
        "魔镜魔镜",
        "魔镜",
        "魔镜呀",
        "魔镜在吗",
        "魔镜你好",
        "嗯嗯",
        "嗯",
        "好的",
        "好",
        "明白",
        "明白啦",
        "收到",
        "收到啦",
        "知道了",
        "知道了啦",
        "好的明白",
        "好的明白了",
        "好的明白啦",
        "好呀",
        "好的呀",
        "早安",
        "早上好",
        "晚上好",
        "下午好",
    }
)


def _is_invite_photo_context(last_assistant_reply: str) -> bool:
    """判断上一轮助手回复是否处于拍照邀约上下文。"""
    if not last_assistant_reply:
        return False
    return any(kw in last_assistant_reply for kw in _INVITE_PHOTO_KEYWORDS)


def _l0_decision(lane: RouteLane, source: str) -> RouteDecision:
    """构造 L0 确定性护栏命中决策（0 向量调用）。"""
    return RouteDecision(
        lane=lane,
        source=source,
        top1_lane=lane.value,
        top1_prob=1.0,
        margin=1.0,
        probs={item.value: (1.0 if item == lane else 0.0) for item in RouteLane},
        latency_ms=0.0,
        error=None,
    )


def _from_semantic_result(res: SemanticRouteResult) -> RouteDecision:
    """将 Layer 1 语义路由输出转换为对外统一的 `RouteDecision`。"""
    return RouteDecision(
        lane=RouteLane(res.lane),
        source=res.source,
        top1_lane=res.top1_lane,
        top1_prob=res.top1_prob,
        margin=res.margin,
        probs=res.probs,
        latency_ms=res.latency_ms,
        error=res.error,
    )


def _prepare_l0_and_semantic_plan(
    cleaned: str,
    *,
    media: list[str] | None = None,
    last_assistant_reply: str = "",
) -> tuple[RouteDecision | None, frozenset[str], bool]:
    """共享 L0 确定性护栏；若未早退则返回 (None, blocked_lanes, short_followup_guard)。"""
    if media and len(media) > 0:
        return _l0_decision(RouteLane.HARD, "l0_media"), frozenset(), False

    if not cleaned or not _HAS_SEMANTIC_CHAR_RE.search(cleaned):
        return _l0_decision(RouteLane.CHAT, "l0_empty"), frozenset(), False

    for marker in _HARD_SYSTEM_EVENTS:
        if marker in cleaned:
            return _l0_decision(RouteLane.HARD, "l0_system_event"), frozenset(), False

    if _PROGRESS_PATTERNS.search(cleaned):
        return _l0_decision(RouteLane.HARD, "l0_progress"), frozenset(), False

    norm_cleaned = normalize_router_text(cleaned)
    if _is_invite_photo_context(last_assistant_reply):
        agree_parts = [p for p in re.split(r"[，。！？~、,\s]+", cleaned) if p]
        if norm_cleaned in _PHOTO_AGREE_TOKENS or (
            agree_parts
            and all(normalize_router_text(p) in _PHOTO_AGREE_TOKENS for p in agree_parts)
        ):
            return _l0_decision(RouteLane.HARD, "l0_photo_consent"), frozenset(), False

    is_spec_query = bool(_HARDWARE_SPEC_PATTERN.search(cleaned))
    blocked_lanes: frozenset[str] = (
        frozenset({RouteLane.ACTION.value}) if is_spec_query else frozenset()
    )

    if (
        not is_spec_query
        and len(cleaned) >= 10
        and _ACTION_CLAUSE_CUE.search(cleaned)
        and _COMPOUND_MULTI_CONNECTOR.search(cleaned)
    ):
        return _l0_decision(RouteLane.HARD, "l0_multi_intent"), blocked_lanes, False

    if last_assistant_reply and len(cleaned) <= 15:
        has_question = "?" in last_assistant_reply or "？" in last_assistant_reply
        if norm_cleaned in _PURE_FAREWELL_OR_THANKS:
            return _l0_decision(RouteLane.CHAT, "l0_pure_chat"), blocked_lanes, False
        if norm_cleaned in _PURE_CHAT_EXACT and not has_question:
            return _l0_decision(RouteLane.CHAT, "l0_pure_chat"), blocked_lanes, False
        return None, blocked_lanes, True

    if norm_cleaned in _PURE_CHAT_EXACT:
        return _l0_decision(RouteLane.CHAT, "l0_pure_chat"), blocked_lanes, False

    return None, blocked_lanes, False


def _finalize_semantic_decision(
    sem_res: SemanticRouteResult, *, short_followup: bool
) -> RouteDecision:
    if short_followup:
        if sem_res.lane == RouteLane.ACTION.value and sem_res.source == "l1_semantic":
            return _from_semantic_result(sem_res)
        return RouteDecision(
            lane=RouteLane.HARD,
            source="l0_short_followup",
            top1_lane=sem_res.top1_lane,
            top1_prob=sem_res.top1_prob,
            margin=sem_res.margin,
            probs=sem_res.probs,
            latency_ms=sem_res.latency_ms,
            error=sem_res.error,
        )
    return _from_semantic_result(sem_res)


def classify_turn_intent_detailed(
    message: str,
    *,
    media: list[str] | None = None,
    last_assistant_reply: str = "",
) -> RouteDecision:
    """结合 L0 确定性协议护栏与 L1 本地 ONNX 语义分类器输出完整可观测路由决策（同步版）。"""
    cleaned = (message or "").strip()
    l0_res, blocked_lanes, short_followup = _prepare_l0_and_semantic_plan(
        cleaned, media=media, last_assistant_reply=last_assistant_reply
    )
    if l0_res is not None:
        return l0_res
    sem_res = get_semantic_router().predict(cleaned, blocked_lanes=blocked_lanes)
    return _finalize_semantic_decision(sem_res, short_followup=short_followup)


async def aclassify_turn_intent_detailed(
    message: str,
    *,
    media: list[str] | None = None,
    last_assistant_reply: str = "",
) -> RouteDecision:
    """结合 L0 确定性护栏与非阻塞 L1 异步 ONNX 语义分类器的在线路由入口（绝不阻塞事件循环）。"""
    cleaned = (message or "").strip()
    l0_res, blocked_lanes, short_followup = _prepare_l0_and_semantic_plan(
        cleaned, media=media, last_assistant_reply=last_assistant_reply
    )
    if l0_res is not None:
        return l0_res
    sem_res = await aroute_semantic(cleaned, blocked_lanes=blocked_lanes)
    return _finalize_semantic_decision(sem_res, short_followup=short_followup)


def classify_turn_intent(
    message: str,
    *,
    media: list[str] | None = None,
    last_assistant_reply: str = "",
) -> RouteLane:
    """将单轮用户请求路由至四路专家通道之一（兼容既有同步函数签名）。"""
    return classify_turn_intent_detailed(
        message,
        media=media,
        last_assistant_reply=last_assistant_reply,
    ).lane


_ROUTER_MINI_LLM: Any | None = None


def _get_cached_router_mini_llm() -> Any:
    """获取缓存的 L2 路由校验轻量 Mini 模型客户端。"""
    global _ROUTER_MINI_LLM
    if _ROUTER_MINI_LLM is not None:
        return _ROUTER_MINI_LLM

    from Mojing.config import make_llm_config
    from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

    cfg = make_llm_config()
    mini_model = (
        os.getenv("VOLCENGINE_FIRST_TOKEN_MODEL", "doubao-seed-2-0-mini-260428").strip()
        or cfg.model
    )
    mini_key = os.getenv("VOLCENGINE_FIRST_TOKEN_API_KEY", "").strip() or cfg.api_key
    _ROUTER_MINI_LLM = VolcengineChatModel(
        config=VolcengineConfig(
            model=mini_model,
            api_key=mini_key,
            api_base=cfg.api_base or "https://ark.cn-beijing.volces.com/api/v3",
            max_tokens=16,
            temperature=0.0,
            thinking=False,
        )
    )
    return _ROUTER_MINI_LLM


async def classify_turn_intent_with_context(
    message: str,
    *,
    media: list[str] | None = None,
    recent_history: list[tuple[str, str]] | None = None,
    mini_llm: Any | None = None,
) -> RouteLane:
    """结合近轮对话上下文的三级意图路由器（L0 护栏 -> L1 ONNX 语义 -> L2 Mini 核验）。

    - L0 / L1 明确判定为 `HARD` / `ACTION` / `CHAT`（含灰区回退 `HARD`）时直接返回，零外网 LLM 延迟；
    - L1 判定为 `KNOWLEDGE` 且存在上轮助手回复且本轮 <= 15 字时，0ms 回退 `HARD` 防止丢工具上下文；
    - 其余 `KNOWLEDGE` 长句交由 `mini_llm` 结合近 4 条历史复核 `knowledge` vs `hard`，超时或异常一律 Fail-Open 回退至 `HARD`。
    """
    cleaned = (message or "").strip()
    last_assistant_reply = ""
    if recent_history:
        for role, text in reversed(recent_history):
            if role in ("assistant", "ai") and text:
                last_assistant_reply = text
                break

    decision = await aclassify_turn_intent_detailed(
        cleaned, media=media, last_assistant_reply=last_assistant_reply
    )
    if decision.lane in (RouteLane.HARD, RouteLane.ACTION, RouteLane.CHAT):
        return decision.lane

    # 存在上轮助手回复且当前追问 <= 15 字时（如“沈阳”、“那孕妇呢”），0ms 直接归为 HARD 防丢上下文
    if last_assistant_reply and len(cleaned) <= 15:
        return RouteLane.HARD

    # L2：仅对拟放行 0 工具 `KNOWLEDGE` 的非简短长句做近 4 轮上下文二次安全核验
    try:
        import asyncio

        from Mojing.llm.messages import SystemMessage, UserMessage

        llm = mini_llm if mini_llm is not None else _get_cached_router_mini_llm()
        ctx_lines = [f"{r}: {t[:180]}" for r, t in (recent_history or [])[-4:] if t]
        ctx_block = "\n".join(ctx_lines) if ctx_lines else "(无历史)"
        prompt = (
            "你是对话路由器，只需输出一个单词：knowledge 或 hard。\n"
            "- knowledge：纯通用护肤科普或产品参数问答，完全不需要查实时天气/时间/定位、不需要查用户个人记忆/历史记录/肤质档案、不需要查护肤柜/产品成分、也不是对助手追问的简短回答。\n"
            "- hard：涉及实时信息（天气/气温/城市/定位）、用户个人情况/历史/记忆、产品/护肤柜/报告/日记、或正在回答助手上一轮的追问（如城市名、产品名、是/否确认等）。不确定时一律输出 hard。\n"
            f"最近对话：\n{ctx_block}\n当前用户输入：{cleaned}\n输出："
        )
        resp = await asyncio.wait_for(
            llm.ainvoke(
                [
                    SystemMessage(content="只输出 knowledge 或 hard。"),
                    UserMessage(content=prompt),
                ]
            ),
            timeout=2.5,
        )
        verdict = str(getattr(resp, "content", "") or "").strip().lower()
        if "knowledge" in verdict and "hard" not in verdict:
            return RouteLane.KNOWLEDGE
        return RouteLane.HARD
    except Exception as exc:
        # 路由超时或模型异常时记录明确告警并安全回退到携带全工具的 HARD 通道
        logger.warning(
            "L2 语义核验异常，执行 Fail-Open 回退 HARD: {}: {}",
            type(exc).__name__,
            exc,
        )
        return RouteLane.HARD
