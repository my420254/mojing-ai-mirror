from __future__ import annotations

import os
import threading
import time
import uuid

_NATIVE_UUID7 = getattr(uuid, "uuid7", None)
_uuidv7_last_ms: int = -1
_uuidv7_seq: int = 0
_uuidv7_lock = threading.Lock()


def new_uuid7() -> uuid.UUID:
    """Return a monotonically ordered RFC 9562 UUIDv7 (native on Python 3.14+, CSPRNG + 12-bit seq on 3.12+)."""
    if _NATIVE_UUID7 is not None:
        return _NATIVE_UUID7()
    global _uuidv7_last_ms, _uuidv7_seq
    with _uuidv7_lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _uuidv7_last_ms:
            _uuidv7_last_ms = now_ms
            _uuidv7_seq = int.from_bytes(os.urandom(2), "big") & 0x07FF
        else:
            _uuidv7_seq = (_uuidv7_seq + 1) & 0x0FFF
            if _uuidv7_seq == 0:
                _uuidv7_last_ms += 1
        ts_ms = _uuidv7_last_ms & ((1 << 48) - 1)
        seq = _uuidv7_seq
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (ts_ms << 80) | (0x7 << 76) | (seq << 64) | (0x2 << 62) | rand_b
    return uuid.UUID(int=value)


def new_uuid7_str() -> str:
    """Return canonical 36-char hyphenated UUIDv7 string."""
    return str(new_uuid7())


def new_uuid7_hex() -> str:
    """Return 32-char lowercase hex UUIDv7 string."""
    return new_uuid7().hex
