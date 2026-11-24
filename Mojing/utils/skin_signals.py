"""规范化读取测肤信号载荷(Canonical Skin Analysis Signal)的辅助函数。"""

from __future__ import annotations

from typing import Any


def signal_label(signal: dict[str, Any]) -> str:
    """从标准 ''name'' 字段提取面向终端用户的皮肤问题展示名称。"""

    return (
        _text(signal.get("name"))
        or _text(signal.get("signalCode"))
        or _text(signal.get("label"))
    )


def signal_location_text(signal: dict[str, Any]) -> str:
    """生成适合放入皮肤档案摘要的可读面部区域位置描述字符串。"""

    return "·".join(signal_regions(signal))


def signal_regions(signal: dict[str, Any]) -> list[str]:
    """以字符串列表形式返回原始命中的面部区域名称列表。"""

    value = signal.get("regions")
    if not isinstance(value, list):
        value = signal.get("areas")
    regions = (
        [_text(item) for item in value if _text(item)]
        if isinstance(value, list)
        else []
    )
    if regions:
        return regions
    location_text = _text(signal.get("locationText")) or _text(signal.get("location"))
    if not location_text:
        return []
    return [
        part.strip()
        for part in location_text.replace("、", "·").split("·")
        if part.strip()
    ]


def signal_care_suggestions(signal: dict[str, Any]) -> list[str]:
    """从标准 ''careSuggestions'' 字段提取对应护理建议列表。"""

    value = signal.get("careSuggestions")
    if isinstance(value, list):
        return [_text(item) for item in value if _text(item)]
    single = _text(signal.get("care_suggestion")) or _text(signal.get("careSuggestion"))
    if not single:
        return []
    return [
        part.strip()
        for part in single.replace("；", "+").replace("、", "+").split("+")
        if part.strip()
    ]


def signal_severity(signal: dict[str, Any]) -> str:
    """将皮肤症状严重度标准化映射为本地轻/重分级词汇。"""

    raw = _text(signal.get("severity"))
    if raw == "重度" or raw == "中度":
        return "重度"
    if raw == "轻度":
        return "轻度"
    return ""


def severity_rank(severity: str) -> int:
    """将标准化严重度文本映射为数字等级以便进行数值比较与排序。

    入参说明:
        severity: 严重度文本，如 "重度"、"轻度"。

    返回值:
        重度返回 2，轻度返回 1，其他或无症状返回 0。
    """
    if severity == "重度":
        return 2
    if severity == "轻度":
        return 1
    return 0


def _text(value: Any) -> str:
    """安全地将任意类型值转换为剥离首尾空格的纯字符串。

    入参说明:
        value: 待转换的任意对象。

    返回值:
        清洗后的字符串；若为 None 则返回空字符串。
    """
    return str(value or "").strip()
