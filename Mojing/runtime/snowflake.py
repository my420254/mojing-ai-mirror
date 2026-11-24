"""分布式时间有序 UUIDv7 标识生成模块(Mojing.runtime.snowflake)。

本模块提供符合 RFC 9562 规范的 UUIDv7 标识生成函数，用于全链路 W3C Trace ID 与
数据库 B-Tree 友好主键生成。优先使用 Python 3.14 标准库 uuid.uuid7()，
在低版本运行环境下自动降级到无第三方依赖的线程安全 RFC 9562 实现。
"""

from __future__ import annotations

import os
import threading
import time
import uuid

_uuidv7_last_ms: int = -1
_uuidv7_seq: int = 0
_uuidv7_lock = threading.Lock()


def _generate_rfc9562_uuidv7_hex() -> str:
    """生成无第三方依赖的 RFC 9562 标准 UUIDv7 十六进制字符串。

    返回值:
        32 位小写十六进制字符串，高 48 位为单调递增毫秒时间戳，保证数据库索引顺序写入。
    """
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
    """生成符合 RFC 9562 UUIDv7 规范的 32 位十六进制 W3C Trace ID。

    返回值:
        满足 W3C traceparent 与 OpenTelemetry 规范的 32 字符小写十六进制标识。
    """
    if hasattr(uuid, "uuid7"):
        return uuid.uuid7().hex
    return _generate_rfc9562_uuidv7_hex()


def next_uuidv7_str(prefix: str = "") -> str:
    """生成适用于 B-Tree 主键索引的 RFC 9562 UUIDv7 标准字符串标识。

    入参说明:
        prefix: 可选业务前缀，例如 'cron' 或 'evt'。

    返回值:
        带可选前缀的 UUIDv7 字符串标识。
    """
    tid = next_uuidv7_trace_id()
    return f"{prefix}_{tid}" if prefix else tid
