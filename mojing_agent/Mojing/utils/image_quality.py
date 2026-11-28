from __future__ import annotations


def image_unusable(error: str) -> bool:
    text = str(error or "")
    markers = (
        "清晰度",
        "不够清晰",
        "不清晰",
        "无法精准",
        "无法准确",
        "无法辨识",
        "未检测到清晰",
        "INVALID_FACE",
    )
    return any(marker in text for marker in markers)
