"""Rule-based application layer intent router for Mojing Agent.

Fast-path 0ms regex/keyword classifier to dispatch turns to one of four expert lanes:
- chat: Pure greetings / chitchat (Mini model, 0 tools, first_token prompt)
- knowledge: Skincare QA & advice (Lite model, 0 tools, short prompt)
- action: Device lighting & volume commands (Lite model, 2 tools: device_command, device_status)
- hard: Photo, cabinet, weather, progress, complex workflows (Pro model, full tools)
"""

from __future__ import annotations

import re
from enum import Enum


class RouteLane(str, Enum):
    CHAT = "chat"
    KNOWLEDGE = "knowledge"
    ACTION = "action"
    HARD = "hard"


# 规则 1：系统事件 / 图片回传
_HARD_SYSTEM_EVENTS = (
    "[设备/系统事件]",
    "照片已回传",
    "快分析事实",
)

# 规则 2：进度 / 结果查询词
_PROGRESS_PATTERNS = re.compile(
    r"(好了没|生成了吗|出来了吗|完成了吗|日记出来了吗|报告好了吗|同步了吗|记录好了吗|进度怎么样|现在完成了吗)"
)

# 规则 3：邀拍同意词
_PHOTO_AGREE_TOKENS = frozenset({
    "好", "好啊", "好的", "好的呀", "好呀", "行", "行啊", "行呀",
    "可以", "可以啊", "可以呀", "拍吧", "你拍", "拍一张",
    "开始", "开始吧", "行，先拍一下", "先拍一下", "拍一下", "来吧", "拍"
})

_INVITE_PHOTO_KEYWORDS = (
    "你说可以我再拍",
    "你说好我再拍",
    "拍一张照片",
    "拍张照片",
    "拍一下皮肤",
    "拍一下",
    "看看你现在的皮肤",
    "看看皮肤",
    "给你拍一张",
    "帮你拍一张",
    "我再拍",
    "邀拍",
)

# 规则 4：强依赖工具的护肤词（柜子、成分查询、天气、提醒、实体指代、长任务研究、日记图像）
_HARD_KEYWORDS = (
    "柜子", "入柜", "护肤柜", "私有柜", "柜里",
    "这瓶", "这款", "刚才那个", "刚才那款", "刚才说的那个", "刚才说的这款",
    "成分查询", "查成分", "具体成分",
    "天气", "紫外线", "气温", "下雨", "几度",
    "提醒我", "定个提醒", "闹钟", "定时",
    "深研", "深度研究", "生成日记", "肌肤日记",
    "分析下这是", "拍了一张", "测肤", "测下肤质",
)

# 规则 5：简单设备动作（控灯、亮度、色温、场景光、音量、离开）
# 注意：严禁单独匹配“护肤”，只有“护肤光”或明确的灯光/亮度/音量词才算动作
_ACTION_SCENE_LIGHTS = (
    "护肤光", "通勤光", "元气光", "约会光",
    "直播光", "晚宴光", "卸妆光", "阅读光",
    "通勤模式", "元气模式", "约会模式", "直播模式",
    "晚宴模式", "卸妆模式", "阅读模式", "护肤模式",
)

_ACTION_KEYWORDS = (
    "开灯", "关灯", "把灯", "开下灯", "关下灯", "开一下灯", "关一下灯",
    "开掉灯", "关掉灯", "开了灯", "关了灯", "调灯",
    "亮一点", "暗一点", "调亮", "调暗", "太亮", "太暗",
    "亮度", "色温", "冷光", "暖光", "自然光",
    "音量", "大声一点", "小声一点", "静音", "调大声", "调小声",
    "声音太大了", "声音小点", "大点声", "小点声", "声音大点",
    "离开", "离开房间",
)

# 规则 6：纯寒暄或简单应答（无问句、无护肤名词）
_PURE_CHAT_EXACT = frozenset({
    "在吗", "在不在", "在么", "你在吗", "你还在吗", "在呀",
    "你好", "你好呀", "你好啊", "哈喽", "hello", "hi", "嗨",
    "魔镜魔镜", "魔镜", "魔镜呀", "魔镜在吗", "魔镜你好",
    "谢谢", "谢谢你", "谢谢啦", "谢谢你啦", "多谢", "多谢啦", "好的谢谢", "非常感谢", "感谢",
    "嗯嗯", "嗯", "好的", "好", "明白", "明白啦", "收到", "收到啦", "知道了", "知道了啦",
    "好的明白", "好的明白了", "好的明白啦", "好呀", "好的呀",
    "早安", "晚安", "早上好", "晚上好", "下午好",
    "退下", "退下吧", "休眠", "闭嘴",
})

_SKINCARE_NOUNS = (
    "脸", "皮", "痘", "油", "干", "泛红", "敏感", "刺痛", "防晒", "洁面", "水", "乳",
    "精华", "面霜", "眼霜", "皂基", "氨基酸", "烟酰胺", "维c", "玻尿酸", "刷酸", "水杨酸",
    "黑头", "毛孔", "闭口", "皱纹", "暗沉",
)


def _is_invite_photo_context(last_assistant_reply: str) -> bool:
    if not last_assistant_reply:
        return False
    return any(kw in last_assistant_reply for kw in _INVITE_PHOTO_KEYWORDS)


def classify_turn_intent(
    message: str,
    *,
    media: list[str] | None = None,
    last_assistant_reply: str = "",
) -> RouteLane:
    """Classify user turn into one of the 4 expert routes strictly by code rules.

    Priority order:
    1. Media or system events -> HARD
    2. Progress queries -> HARD
    3. User agreed to photo after assistant invite -> HARD
    4. Cabinet / weather / cron / entity-reference keywords -> HARD
    5. Light, brightness, scene light, volume, leave -> ACTION
    6. Pure greeting / chitchat (without question/skincare terms) -> CHAT
    7. Default -> KNOWLEDGE
    """
    cleaned = (message or "").strip()

    # 1. 本轮带图片，或正文里有 [设备/系统事件]、照片已回传、快分析事实 -> 困难
    if media and len(media) > 0:
        return RouteLane.HARD
    for marker in _HARD_SYSTEM_EVENTS:
        if marker in cleaned:
            return RouteLane.HARD

    # 2. 进度 / 结果查询词 -> 困难
    if _PROGRESS_PATTERNS.search(cleaned):
        return RouteLane.HARD

    # 3. 上一句助手是在邀拍，这一句是同意拍照 -> 困难
    if _is_invite_photo_context(last_assistant_reply):
        norm_agree = re.sub(r"[，。！？~、\s]", "", cleaned)
        agree_parts = [p for p in re.split(r"[，。！？~、\s]+", cleaned) if p]
        if norm_agree in _PHOTO_AGREE_TOKENS or (agree_parts and all(p in _PHOTO_AGREE_TOKENS for p in agree_parts)):
            return RouteLane.HARD

    # 4. 句子里有柜子、入柜、这瓶、这款、品牌、成分查询、天气、紫外线，或“刚才那个/款” -> 困难
    for kw in _HARD_KEYWORDS:
        if kw in cleaned:
            return RouteLane.HARD
    if re.search(r"查.*成分", cleaned):
        return RouteLane.HARD

    # 5. 句子里有灯、亮度、色温、场景光、音量、离开 -> 简单·动作
    # 边界保护：若只是询问设备规格/参数/说明书（如“最大亮度是多少尼特”），归知识问答，不误发硬件控制
    is_spec_query = any(q in cleaned for q in ("是多少", "有多大", "多高", "说明书", "参数", "几尼特", "多少尼特"))
    if not is_spec_query:
        for light in _ACTION_SCENE_LIGHTS:
            if light in cleaned:
                return RouteLane.ACTION
        for act in _ACTION_KEYWORDS:
            if act in cleaned:
                return RouteLane.ACTION

    # 6. 整句只是寒暄或简单应答，且没有护肤名词 -> 闲聊
    norm_chat = re.sub(r"[，。！？~、\s]", "", cleaned)
    if norm_chat in _PURE_CHAT_EXACT:
        has_skin = any(noun in cleaned for noun in _SKINCARE_NOUNS)
        if not has_skin:
            return RouteLane.CHAT

    # 7. 其余全归简单·知识 (拿不准时去简单·知识，不去 Pro)
    return RouteLane.KNOWLEDGE
