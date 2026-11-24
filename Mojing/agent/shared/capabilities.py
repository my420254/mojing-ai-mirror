"""Mojing 智能体单轮业务能力画像(Capabilities)定义。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class AgentCapabilities:
    """控制主 Agent 单轮可用硬件/拍照能力的只读业务开关组合。"""

    device_enabled: bool = False
    capture_photo_enabled: bool = True
    prompt_surface: str = "app"


def capabilities_from_device_context(
    *,
    device_id: Any = None,
    device_code: Any = None,
    prompt_surface: str = "app",
    capture_photo_enabled: bool = True,
) -> AgentCapabilities:
    """依据请求入口上下文(设备 ID、端点界面类型、拍照开关)构造单轮能力配置。"""
    surface = str(prompt_surface or "app").strip().lower()
    if surface not in {"app", "device"}:
        surface = "app"
    return AgentCapabilities(
        device_enabled=_has_value(device_id) or _has_value(device_code),
        capture_photo_enabled=bool(capture_photo_enabled),
        prompt_surface=surface,
    )


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    return bool(str(value).strip())
