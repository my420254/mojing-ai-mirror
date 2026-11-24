"""解析主动触发系统唤醒(Proactive Activation)所属的主会话归属关系。"""

from __future__ import annotations


def resolve_main_activation_session(*, tenant_key: str, source_session_key: str) -> str:
    tenant_key = str(tenant_key or "").strip()
    source_session_key = str(source_session_key or "").strip()
    if source_session_key.startswith("main:"):
        return source_session_key
    return f"main:{tenant_key}"
