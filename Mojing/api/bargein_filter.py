"""Cascade semantic barge-in decision engine for duplex voice interaction.

解决语音交互中单纯依靠物理 VAD 导致的“嗯/啊”语气词误打断问题，
同时结合语法连词逃逸门控，避免单纯静态正则无法应对自然语言转折的缺陷。
"""

from __future__ import annotations

import re
from enum import Enum

from loguru import logger


class BargeInDecision(str, Enum):
    """打断判定结果。"""

    PASSIVE_LISTEN = "PASSIVE_LISTEN"
    IMMEDIATE_STOP = "IMMEDIATE_STOP"
    INTENT_SHIFT = "INTENT_SHIFT"


class CascadeBargeInEngine:
    """三级级联打断决策引擎。

    - Level 1: 0ms 纯独立语气词白名单与强阻断黑名单
    - Level 2: 启发式转折连词与疑问句逃逸门控(破除“好，那换一个”的穷举死穴)
    - Level 3: 端侧极轻量模型/兜底判定
    """

    _SOLO_BACKCHANNELS = frozenset(
        {
            "嗯",
            "嗯嗯",
            "唔",
            "啊",
            "哦",
            "嗷",
            "好",
            "好的",
            "好嘞",
            "行",
            "行啊",
            "对",
            "对的",
            "对啊",
            "是的",
            "没错",
            "了解",
            "听着呢",
            "原来如此",
            "OK",
            "ok",
            "这样啊",
        }
    )

    _HARD_STOPS = re.compile(
        r"(闭嘴|别说了|别讲了|不用说了|停下|停止|停一下|先停一下|暂停|别吵|太长了|不用了|打住|不要了|住口|^停+$|^(?:好啦?|快|先)?停[！!。.~～]*$|\bstop\b|shut\s*up)",
        re.IGNORECASE,
    )

    _TRANSITION_CUES = re.compile(
        r"(但是|不过|可是|如果|其实|我想问|换一个|不对|等等|为什么|多少钱|还能|还是|先别|不对啊)"
    )

    @classmethod
    def evaluate(cls, streaming_text: str) -> BargeInDecision:
        """评估端侧流式 ASR 文本的打断意图。"""
        text = streaming_text.strip()
        if not text:
            return BargeInDecision.PASSIVE_LISTEN

        if cls._HARD_STOPS.search(text):
            logger.info("[BargeIn] 命中强阻断指令 '{}'，执行即时掐断", text)
            return BargeInDecision.IMMEDIATE_STOP

        normalized = re.sub(r"[\s~.。!！]+$", "", text)
        if normalized in cls._SOLO_BACKCHANNELS:
            logger.debug("[BargeIn] 命中孤立倾听词 '{}'，维持当前播报流", text)
            return BargeInDecision.PASSIVE_LISTEN

        if cls._TRANSITION_CUES.search(text) or "？" in text or "?" in text:
            logger.info(
                "[BargeIn] 命中转折连词/疑问逃逸 '{}'，判定为真实语义打断", text
            )
            return BargeInDecision.INTENT_SHIFT

        if len(text) >= 6:
            logger.info(
                "[BargeIn] 文本长度达到 {} 字符 '{}'，判定为新提问真打断",
                len(text),
                text,
            )
            return BargeInDecision.INTENT_SHIFT

        return cls._edge_classifier_or_fallback(text)

    @classmethod
    def _edge_classifier_or_fallback(cls, text: str) -> BargeInDecision:
        """端侧超轻量分类器 / 启发式兜底。"""
        if re.match(r"^(好|行|嗯|对|哦){2,4}[呀吧呢啊]*$", text):
            return BargeInDecision.PASSIVE_LISTEN
        return BargeInDecision.INTENT_SHIFT


__all__ = [
    "BargeInDecision",
    "CascadeBargeInEngine",
]
