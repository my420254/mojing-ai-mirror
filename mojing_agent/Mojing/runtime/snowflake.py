from __future__ import annotations

from Mojing.infra.uuid_utils import new_uuid7_hex


def next_uuidv7_trace_id() -> str:
    return new_uuid7_hex()


def next_uuidv7_str(prefix: str = "") -> str:
    tid = new_uuid7_hex()
    return f"{prefix}_{tid}" if prefix else tid
