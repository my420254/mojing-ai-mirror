"""面向领域服务的共享 PostgreSQL 字段与 JSONB 规范化转换工具。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from Mojing.infra.json_utils import parse_json_dict, parse_json_list


def is_uuid(value: Any) -> bool:
    """判断输入值是否可合法解析为标准 UUID 字符串。"""
    try:
        UUID(str(value or "").strip())
        return True
    except ValueError:
        return False
