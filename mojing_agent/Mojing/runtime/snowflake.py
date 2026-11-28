from __future__ import annotations

import os
import threading
import time
import uuid

_uuidv7_last_ms: int = -1
_uuidv7_seq: int = 0
_uuidv7_lock = threading.Lock()


def _generate_rfc9562_uuidv7_hex() -> str:
    global _uuidv7_last_ms, _uuidv7_seq
    with _uuidv7_lock:
        now_ms = int(time.time() * 1000)
        now_ms = max(now_ms, _uuidv7_last_ms)
        if now_ms == _uuidv7_last_ms:
            _uuidv7_seq = (_uuidv7_seq + 1) & 0x0FFF
            if _uuidv7_seq == 0:
                now_ms = _uuidv7_last_ms + 1
        else:
            _uuidv7_seq = int.from_bytes(os.urandom(2), "big") & 0x0FFF
        _uuidv7_last_ms = now_ms
        captured_ms = now_ms
        captured_seq = _uuidv7_seq

    time_bytes = captured_ms.to_bytes(6, "big")
    ver_and_seq = (0x7000 | captured_seq).to_bytes(2, "big")
    rand = os.urandom(8)
    var_byte = bytes([0x80 | (rand[0] & 0x3F)])
    uuid_bytes = time_bytes + ver_and_seq + var_byte + rand[1:]
    return uuid_bytes.hex()


def next_uuidv7_trace_id() -> str:
    if hasattr(uuid, "uuid7"):
        return uuid.uuid7().hex
    return _generate_rfc9562_uuidv7_hex()


def next_uuidv7_str(prefix: str = "") -> str:
    tid = next_uuidv7_trace_id()
    return f"{prefix}_{tid}" if prefix else tid
