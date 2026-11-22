"""Distributed Time-Ordered Snowflake ID Generator (`Mojing.runtime.snowflake`).

Why Snowflake for Audit/Event Tables vs. `(session_id, seq)` for Dialogue Messages:
-----------------------------------------------------------------------------------
1. Dialogue Messages (`agent.agent_messages`):
   - MUST use deterministic `(session_id, seq)` (`0, 1, 2, 3...`) so the LLM prompt
     builder can slice contiguous sliding windows, detect missing message gaps, and
     guarantee idempotent retry writes via `ON CONFLICT (session_id, seq) DO NOTHING`.
2. High-Volume Global Append-Only Tables (`agent_tool_invocations`, `agent_completion_events`,
   `agent_runtime_task_events`, `ingress_id`):
   - Previously used random `uuid.uuid4().hex`. Random UUIDv4 inserts scatter across
     every page of PostgreSQL B-Tree indexes, causing severe B-Tree Page Splits,
     index bloat, buffer pool thrashing, and random disk I/O (IOPS amplification).
   - Snowflake generates 64-bit strictly time-ordered IDs (`41-bit ms timestamp` +
     `10-bit worker_id` + `12-bit sequence`), ensuring new rows always append to the
     rightmost B-Tree leaf page (Sequential I/O) while remaining globally unique
     across multi-pod clusters without database round-trips.

Clock Rollback Defense (时钟回拨保护):
--------------------------------------
- Maintains a monotonic logical high-water mark (`_last_timestamp_ms`).
- If NTP adjusts the wall clock backwards (`now_ms < _last_timestamp_ms`), the generator
  rides the logical high-water mark and increments the 12-bit sequence counter; if the
  sequence overflows (`> 4095`), it advances the logical timestamp by 1ms, guaranteeing
  strict monotonicity and zero collisions even under severe NTP drift.

RFC 9562 UUIDv7 Support (大厂分布式高并发 Trace / Task ID):
-----------------------------------------------------------
- `next_uuidv7_trace_id()` & `next_uuidv7_str()`:
  Uses Python 3.14 native `uuid.uuid7()` combining 48-bit Unix millisecond timestamp
  with 74-bit random entropy. Eradicates 10-bit Snowflake worker ID collision risks
  without requiring a centralized coordinator or database schema migration.
"""

from __future__ import annotations

import hashlib
import os
import socket
import threading
import time
import uuid

# 自定义时间纪元起点：2025-01-01T00:00:00Z（单位：毫秒）
EPOCH_MS: int = 1735689600000

WORKER_ID_BITS: int = 10
SEQUENCE_BITS: int = 12

MAX_WORKER_ID: int = (1 << WORKER_ID_BITS) - 1  # 1023
MAX_SEQUENCE: int = (1 << SEQUENCE_BITS) - 1  # 4095

WORKER_ID_SHIFT: int = SEQUENCE_BITS
TIMESTAMP_SHIFT: int = SEQUENCE_BITS + WORKER_ID_BITS


def _resolve_default_worker_id() -> int:
    """从环境变量或 ``(hostname, pid)`` 哈希派生确定性的 10 位 Worker 节点 ID。"""
    raw_env = os.getenv("SNOWFLAKE_WORKER_ID", "").strip()
    if raw_env.isdigit():
        return int(raw_env) & MAX_WORKER_ID
    identity = f"{socket.gethostname()}:{os.getpid()}"
    digest = hashlib.sha256(identity.encode("utf-8")).digest()
    return int.from_bytes(digest[:2], "big") & MAX_WORKER_ID


class SnowflakeGenerator:
    """带逻辑时钟抗回拨保护的线程安全 64 位雪花算法（Snowflake）分布式 ID 生成器。"""

    def __init__(
        self, worker_id: int | None = None, *, epoch_ms: int = EPOCH_MS
    ) -> None:
        resolved_worker = (
            _resolve_default_worker_id() if worker_id is None else int(worker_id)
        )
        if not (0 <= resolved_worker <= MAX_WORKER_ID):
            raise ValueError(f"worker_id must be between 0 and {MAX_WORKER_ID}")
        self.worker_id: int = resolved_worker
        self.epoch_ms: int = epoch_ms
        self._lock = threading.Lock()
        self._last_timestamp_ms: int = -1
        self._sequence: int = 0
        self._clock_rollback_count: int = 0

    @property
    def clock_rollback_count(self) -> int:
        return self._clock_rollback_count

    def _current_ms(self) -> int:
        return int(time.time() * 1000)

    def next_id(self, *, _override_now_ms: int | None = None) -> int:
        """生成下一个单调递增、时间有序的 64 位整数型 Snowflake ID。"""
        with self._lock:
            now_ms = (
                _override_now_ms if _override_now_ms is not None else self._current_ms()
            )

            if now_ms < self._last_timestamp_ms:
                # 检测到物理时钟回拨：沿用当前逻辑高水位线继续推进序号，避免 ID 回退冲突
                self._clock_rollback_count += 1
                now_ms = self._last_timestamp_ms

            if now_ms == self._last_timestamp_ms:
                self._sequence = (self._sequence + 1) & MAX_SEQUENCE
                if self._sequence == 0:
                    # 单毫秒内 4096 个序号已耗尽：将逻辑时钟顺延步进 1 毫秒并归零序号
                    now_ms = self._last_timestamp_ms + 1
            else:
                self._sequence = 0

            self._last_timestamp_ms = now_ms
            delta_ms = max(0, now_ms - self.epoch_ms)
            return (
                (delta_ms << TIMESTAMP_SHIFT)
                | (self.worker_id << WORKER_ID_SHIFT)
                | self._sequence
            )

    def next_str(self, prefix: str = "") -> str:
        """生成按字典序天然时间有序的 19 位定长零填充字符串 ID。"""
        raw_id = self.next_id()
        formatted = f"{raw_id:019d}"
        return f"{prefix}_{formatted}" if prefix else formatted

    def next_trace_id(self) -> str:
        """生成兼容 W3C TraceContext 的 128 位（32 位十六进制字符）Snowflake ``trace_id``。

        位布局（128 位 = 32 个小写十六进制字符）：
        - 高 64 位（前 16 个十六进制字符）：标准 64 位 Snowflake ID
          （41 位毫秒时间戳 + 10 位 worker_id + 12 位同毫秒序列号）。
        - 低 64 位（后 16 个十六进制字符）：64 位密码学安全伪随机熵（``os.urandom(8)``）。

        设计动因：
        - W3C ``traceparent``（``00-{32-hex-trace-id}-{16-hex-span-id}-01``）、OpenTelemetry 与 Langfuse
          严格要求 32 字符小写十六进制（128 位）格式；
        - 若直接透传 19 位十进制的 64 位 Snowflake ID 作为 ``trace_id``，Go Backend 网关层
          （``request_link.go`` 中的 ``NormalizeTraceID``）会对其做 SHA-256 哈希截断，
          不仅破坏时间有序性，还会导致 ``X-Trace-Id`` 与 ``traceparent`` 不一致；
        - 将 64 位 Snowflake 嵌入 128 位的高 64 位，可原生满足 W3C 规范（零额外哈希），
          同时保留毫秒级时间排序特性与 Pod/Worker 溯源能力！
        """
        high64 = self.next_id()
        low64_hex = os.urandom(8).hex()
        return f"{high64:016x}{low64_hex}"

    @staticmethod
    def parse_id(snowflake_id: int, *, epoch_ms: int = EPOCH_MS) -> dict[str, int]:
        """将 64 位 Snowflake ID 反向拆解为 ``timestamp_ms``、``worker_id`` 与 ``sequence``。"""
        sequence = snowflake_id & MAX_SEQUENCE
        worker_id = (snowflake_id >> WORKER_ID_SHIFT) & MAX_WORKER_ID
        delta_ms = snowflake_id >> TIMESTAMP_SHIFT
        return {
            "timestamp_ms": epoch_ms + delta_ms,
            "worker_id": worker_id,
            "sequence": sequence,
        }

    @classmethod
    def parse_trace_id(
        cls, trace_id: str, *, epoch_ms: int = EPOCH_MS
    ) -> dict[str, int | str]:
        """从 32 位十六进制 Snowflake ``trace_id`` 高 64 位提取内嵌的雪花算法元数据。"""
        cleaned = str(trace_id or "").strip().lower().replace("-", "")
        if len(cleaned) != 32:
            raise ValueError(f"Expected 32-hex trace_id, got length {len(cleaned)}")
        high64 = int(cleaned[:16], 16)
        meta = cls.parse_id(high64, epoch_ms=epoch_ms)
        return {
            **meta,
            "snowflake_id": high64,
            "entropy_hex": cleaned[16:],
        }


_uuidv7_last_ms: int = -1
_uuidv7_seq: int = 0
_uuidv7_lock = threading.Lock()


def _generate_rfc9562_uuidv7_hex() -> str:
    """生成无第三方依赖的 RFC 9562 标准 UUIDv7 十六进制字符串。"""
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

    在不依赖 1024-Worker-ID 哈希的前提下天然保障毫秒级时间有序与全集群唯一性，
    并在所有 Python 版本下原生保证 UUIDv7 布局正确。
    """
    if hasattr(uuid, "uuid7"):
        return uuid.uuid7().hex
    return _generate_rfc9562_uuidv7_hex()


def next_uuidv7_str(prefix: str = "") -> str:
    """生成适用于 B-Tree 主键索引的 RFC 9562 UUIDv7 标准字符串标识。"""
    tid = next_uuidv7_trace_id()
    return f"{prefix}_{tid}" if prefix else tid
