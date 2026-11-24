"""面向用户提问的证据检索类型路由器。

本模块刻意不引入任何数据库访问或大模型调用，仅负责依据纯规则判断当前用户问题需要何种证据，
从而让上下文 Provider、预取钩子与检索工具共享同一套路由边界，避免多处散落重复的关键词正则。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

EvidenceRouteKind = Literal[
    "none", "text_memory", "historical_image", "recent_analysis_image"
]


@dataclass(frozen=True, slots=True)
class EvidenceRoute:
    kind: EvidenceRouteKind
    reason: str = ""
    matched_history: tuple[str, ...] = ()
    matched_visual: tuple[str, ...] = ()
    matched_text_memory: tuple[str, ...] = ()


_HISTORY_ANCHORS = frozenset(
    {
        "上次",
        "上回",
        "之前",
        "以前",
        "前几天",
        "前几轮",
        "上周",
        "上个月",
        "昨天",
        "那天",
        "那次",
        "那个时候",
        "当时",
        "你之前",
        "我们之前",
        "我之前",
    }
)

_RECENT_IMAGE_ANCHORS = frozenset(
    {
        "刚刚",
        "刚才",
        "刚发",
        "刚传",
        "刚上传",
        "刚拍",
        "刚刚发",
        "刚刚传",
        "刚刚上传",
        "刚刚拍",
        "刚才发",
        "刚才传",
        "刚才上传",
        "刚才拍",
        "刚那张",
        "这次上传",
        "这次传",
    }
)

_TEXT_MEMORY_CUES = frozenset(
    {
        "记得",
        "记不得",
        "记不住",
        "忘了",
        "忘记",
        "你说过",
        "你推荐过",
        "你提过",
        "说的那个",
        "推荐过",
        "说过",
        "提过",
        "聊过",
    }
)
_HISTORY_ONLY_TEXT_CUES = frozenset({"你推荐的", "之前推荐", "上次推荐", "之前建议"})
_DIARY_GENERATION_RE = re.compile(
    r"(?:在做|再做|想做|做个|做一份|生成|制作|写个|写一份|创建|再来|重新|刷新|更新|弄个|搞个).{0,6}(?:肌肤)?日记"
)

_IMAGE_OBJECT_CUES = frozenset(
    {
        "照片",
        "图片",
        "图",
        "自拍",
        "那张",
        "这一张",
        "这张",
        "原图",
        "历史图",
    }
)

_PERSONAL_DOC_CUES = frozenset(
    {
        "体检报告",
        "检验报告",
        "检测报告",
        "测肤报告",
        "斑贴报告",
        "化验单",
        "化验",
        "体检",
        "病历",
        "斑贴",
        "过敏原",
        "肌肤日记",
        "日记",
        "档案",
        "visia",
        "tewl",
        "肝功",
        "肾功",
        "甲状腺",
        "性激素",
        "甘油三酯",
        "胆固醇",
        "alt",
        "ast",
        "tsh",
        "ldl",
    }
)

_SELFIE_IMAGE_CUES = frozenset(
    {
        "自拍",
        "正脸",
        "脸照",
        "皮肤照",
        "肤况图",
    }
)

_SKIN_VISUAL_CUES = frozenset(
    {
        "脸",
        "面颊",
        "脸颊",
        "额头",
        "鼻子",
        "鼻翼",
        "痘",
        "痘痘",
        "痘印",
        "泛红",
        "肤况",
        "皮肤状态",
    }
)

_VISUAL_ACTION_CUES = frozenset(
    {
        "看",
        "看看",
        "看一下",
        "看出来",
        "看得出",
        "发现",
        "明显",
        "明显吗",
        "有吗",
        "是不是",
        "像不像",
        "怎么样",
        "清晰",
        "模糊",
        "糊",
    }
)


def route_evidence_query(
    query: str, *, has_current_media: bool = False
) -> EvidenceRoute:
    """判定当前用户查询所需的证据模态与路由类别(纯文本记忆 vs 历史图片视觉证据)。

    优先级显式偏向图像视觉证据：当用户明确寻求视觉观察判断时优先走图像检索；
    诸如“我们之前说过/推荐过什么”的回顾类问题则走文本长期记忆检索。
    """

    text = str(query or "")
    history = _matches(text, _HISTORY_ANCHORS)
    image_objects = _matches(text, _IMAGE_OBJECT_CUES)
    selfie_objects = _matches(text, _SELFIE_IMAGE_CUES)
    skin_visuals = _matches(text, _SKIN_VISUAL_CUES)
    visual_actions = _matches(text, _VISUAL_ACTION_CUES)
    text_memory = _matches(text, _TEXT_MEMORY_CUES)
    recent_image = _matches(text, _RECENT_IMAGE_ANCHORS)

    if not has_current_media and recent_image and (selfie_objects or skin_visuals):
        return EvidenceRoute(
            kind="recent_analysis_image",
            reason="recent_upload_visual_question",
            matched_history=recent_image,
            matched_visual=tuple(
                dict.fromkeys(
                    (*image_objects, *selfie_objects, *skin_visuals, *visual_actions)
                )
            ),
            matched_text_memory=text_memory,
        )

    if history and image_objects:
        return EvidenceRoute(
            kind="historical_image",
            reason="history_anchor_with_image_object",
            matched_history=history,
            matched_visual=image_objects,
            matched_text_memory=text_memory,
        )

    if history and skin_visuals and visual_actions:
        return EvidenceRoute(
            kind="historical_image",
            reason="visual_skin_question_with_history_anchor",
            matched_history=history,
            matched_visual=tuple(
                dict.fromkeys((*image_objects, *skin_visuals, *visual_actions))
            ),
            matched_text_memory=text_memory,
        )

    if not has_current_media and image_objects and skin_visuals and visual_actions:
        return EvidenceRoute(
            kind="historical_image",
            reason="visual_skin_question_with_image_reference",
            matched_visual=tuple(
                dict.fromkeys((*image_objects, *skin_visuals, *visual_actions))
            ),
            matched_text_memory=text_memory,
        )

    if not has_current_media and skin_visuals and visual_actions and not text_memory:
        return EvidenceRoute(
            kind="historical_image",
            reason="visual_skin_question_needs_image_evidence",
            matched_visual=tuple(dict.fromkeys((*skin_visuals, *visual_actions))),
        )

    if history and (text_memory or _matches(text, _HISTORY_ONLY_TEXT_CUES)):
        return EvidenceRoute(
            kind="text_memory",
            reason="history_anchor_with_text_memory_cue",
            matched_history=history,
            matched_text_memory=tuple(
                dict.fromkeys((*text_memory, *_matches(text, _HISTORY_ONLY_TEXT_CUES)))
            ),
        )

    if text_memory and not skin_visuals:
        return EvidenceRoute(
            kind="text_memory",
            reason="text_memory_cue",
            matched_text_memory=text_memory,
        )

    personal_doc_hits = tuple(
        cue for cue in _PERSONAL_DOC_CUES if cue in text.lower()
    )
    if (
        personal_doc_hits
        and "深度报告" not in text
        and not (
            set(personal_doc_hits).issubset({"肌肤日记", "日记"})
            and _DIARY_GENERATION_RE.search(text)
        )
    ):
        return EvidenceRoute(
            kind="text_memory",
            reason="personal_doc_or_lab_cue",
            matched_text_memory=personal_doc_hits,
        )

    return EvidenceRoute(kind="none")


def _matches(text: str, keywords: frozenset[str]) -> tuple[str, ...]:
    return tuple(keyword for keyword in keywords if keyword in text)
