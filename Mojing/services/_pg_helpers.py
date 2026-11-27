from __future__ import annotations

from typing import Any
from uuid import UUID

from Mojing.infra.json_utils import parse_json_dict, parse_json_list


def is_uuid(value: Any) -> bool:
    try:
        UUID(str(value or "").strip())
        return True
    except ValueError:
        return False
