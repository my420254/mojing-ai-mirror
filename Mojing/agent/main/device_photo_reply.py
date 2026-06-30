"""User-visible replies for device photo tool results."""

from __future__ import annotations

from typing import Any, Sequence

_FIRST_PHOTO_FAILED_MESSAGE = "刚才这张没拍下来，图片没有成功返回。你重新对准一下，再跟我说一声，我重新拍。"
_SECOND_PHOTO_FAILED_MESSAGE = (
    "这次镜子还是没顺利拿到照片，我们先别折腾镜子重拍了。"
    "你先用手机拍一张清晰面部照，在小程序里发给我，我继续帮你看；"
    "没有新的有效照片前，我不会用之前的照片来判断你现在的状态。"
)

_RETRY_PHOTO_USER_MARKERS = (
    "重新对准",
    "再拍",
    "再来一张",
    "重试",
    "再试",
    "重新拍",
    "对准了",
)
_NO_PHOTO_USER_MARKERS = (
    "没拍到",
    "没有拍到",
    "没有拍照",
    "没拍",
    "没拿到照片",
    "还是没拍到",
    "用的是前面的照片",
    "前面的照片",
)
_RECENT_PHOTO_FAILURE_MARKERS = (
    "刚才这张没拍下来",
    "图片没有成功返回",
    "还没收到图片",
    "重新对准一下",
    "我重新拍",
    "镜子还是没顺利拿到照片",
    "没有新的有效照片",
)


def build_device_photo_problem_message(
    photo_result: dict[str, Any],
    *,
    user_message: str = "",
    messages: Sequence[Any] | None = None,
) -> str:
    if _is_retry_photo_failure_context(user_message=user_message, messages=messages):
        return _SECOND_PHOTO_FAILED_MESSAGE

    action = str(photo_result.get("action") or "").strip()
    timeout_s = photo_result.get("timeout_s")
    if action in {"photo_timeout", "photo_pending"}:
        try:
            timeout_text = str(int(float(timeout_s)))
        except (TypeError, ValueError):
            timeout_text = "15"
        return f"我这边等了 {timeout_text} 秒还没收到图片，先不硬等了。你重新对准一下，再跟我说一声，我重新拍。"
    return _FIRST_PHOTO_FAILED_MESSAGE


def _is_retry_photo_failure_context(
    *,
    user_message: str = "",
    messages: Sequence[Any] | None = None,
) -> bool:
    current_text = str(user_message or "")
    if _contains_any(current_text, _RETRY_PHOTO_USER_MARKERS) or _contains_any(current_text, _NO_PHOTO_USER_MARKERS):
        return True

    for message in list(messages or [])[-10:]:
        if type(message).__name__ == "ToolResultMessage":
            continue
        text = _message_text(message)
        if _contains_any(text, _RECENT_PHOTO_FAILURE_MARKERS) or _contains_any(text, _NO_PHOTO_USER_MARKERS):
            return True
    return False


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    return str(content or "")


def _contains_any(text: str, markers: Sequence[str]) -> bool:
    return any(marker in text for marker in markers)
