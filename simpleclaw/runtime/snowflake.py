"""Distributed Time-Ordered Snowflake ID Generator (`simpleclaw.runtime.snowflake`).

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

# Custom epoch: 2025-01-01T00:00:00Z in milliseconds
EPOCH_MS: int = 1735689600000

WORKER_ID_BITS: int = 10
SEQUENCE_BITS: int = 12

MAX_WORKER_ID: int = (1 << WORKER_ID_BITS) - 1  # 1023
MAX_SEQUENCE: int = (1 << SEQUENCE_BITS) - 1     # 4095

WORKER_ID_SHIFT: int = SEQUENCE_BITS
TIMESTAMP_SHIFT: int = SEQUENCE_BITS + WORKER_ID_BITS


def _resolve_default_worker_id() -> int:
    """Derive a deterministic 10-bit worker ID from env or (hostname, pid)."""
    raw_env = os.getenv("SNOWFLAKE_WORKER_ID", "").strip()
    if raw_env.isdigit():
        return int(raw_env) & MAX_WORKER_ID
    identity = f"{socket.gethostname()}:{os.getpid()}"
    digest = hashlib.sha256(identity.encode("utf-8")).digest()
    return int.from_bytes(digest[:2], "big") & MAX_WORKER_ID


class SnowflakeGenerator:
    """Thread-safe 64-bit Snowflake ID generator with logical clock rollback protection."""

    def __init__(self, worker_id: int | None = None, *, epoch_ms: int = EPOCH_MS) -> None:
        resolved_worker = _resolve_default_worker_id() if worker_id is None else int(worker_id)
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
        """Generate the next 64-bit time-ordered Snowflake integer."""
        with self._lock:
            now_ms = _override_now_ms if _override_now_ms is not None else self._current_ms()

            if now_ms < self._last_timestamp_ms:
                # Clock rollback detected: ride the logical high-water mark
                self._clock_rollback_count += 1
                now_ms = self._last_timestamp_ms

            if now_ms == self._last_timestamp_ms:
                self._sequence = (self._sequence + 1) & MAX_SEQUENCE
                if self._sequence == 0:
                    # 4096 IDs exhausted within the same millisecond: advance logical clock by 1ms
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
        """Generate a lexicographically time-sortable string ID (19-digit zero-padded)."""
        raw_id = self.next_id()
        formatted = f"{raw_id:019d}"
        return f"{prefix}_{formatted}" if prefix else formatted

    def next_trace_id(self) -> str:
        """Generate a 128-bit (32-hex-char) W3C TraceContext-compliant Snowflake trace_id.

        Layout (128 bits = 32 lowercase hex chars):
        - High 64 bits (first 16 hex chars): 64-bit Snowflake ID
          (41-bit ms timestamp + 10-bit worker_id + 12-bit sequence).
        - Low 64 bits (last 16 hex chars): 64-bit CSPRNG random entropy (`os.urandom(8)`).

        Why this design:
        - W3C `traceparent` (`00-{32-hex-trace-id}-{16-hex-span-id}-01`), OpenTelemetry,
          and Langfuse strictly require a 32-character lowercase hex string (128 bits).
        - If a raw 19-digit decimal 64-bit Snowflake ID is passed as `trace_id`, the
          HotGo gateway (`NormalizeTraceID` in `request_link.go`) hashes it with SHA-256,
          destroying time-sortability and causing `X-Trace-Id` vs `traceparent` mismatch.
        - Embedding the 64-bit Snowflake ID as the high 64 bits of a 32-hex-char string
          satisfies W3C `traceparent` natively (zero SHA-256 hashing) while preserving
          millisecond time-ordering and worker/pod traceability!
        """
        high64 = self.next_id()
        low64_hex = os.urandom(8).hex()
        return f"{high64:016x}{low64_hex}"

    @staticmethod
    def parse_id(snowflake_id: int, *, epoch_ms: int = EPOCH_MS) -> dict[str, int]:
        """Decompose a 64-bit Snowflake ID into timestamp_ms, worker_id, and sequence."""
        sequence = snowflake_id & MAX_SEQUENCE
        worker_id = (snowflake_id >> WORKER_ID_SHIFT) & MAX_WORKER_ID
        delta_ms = snowflake_id >> TIMESTAMP_SHIFT
        return {
            "timestamp_ms": epoch_ms + delta_ms,
            "worker_id": worker_id,
            "sequence": sequence,
        }

    @classmethod
    def parse_trace_id(cls, trace_id: str, *, epoch_ms: int = EPOCH_MS) -> dict[str, int | str]:
        """Extract the embedded 64-bit Snowflake metadata from a 32-hex Snowflake trace_id."""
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


_DEFAULT_GENERATOR = SnowflakeGenerator()


def next_snowflake_id() -> int:
    """Return a globally unique, monotonically increasing 64-bit Snowflake integer."""
    return _DEFAULT_GENERATOR.next_id()


def next_snowflake_str(prefix: str = "") -> str:
    """Return a time-ordered Snowflake string identifier for B-Tree friendly PKs."""
    return _DEFAULT_GENERATOR.next_str(prefix=prefix)


def next_snowflake_trace_id() -> str:
    """Return a 32-hex-char W3C-compliant 128-bit trace_id with high-64-bit Snowflake."""
    return _DEFAULT_GENERATOR.next_trace_id()


_uuidv7_last_ms: int = -1
_uuidv7_seq: int = 0
_uuidv7_lock = threading.Lock()


def _generate_rfc9562_uuidv7_hex() -> str:
    """Generate an RFC 9562 UUIDv7 hex string without external dependencies or snowflake fallback."""
    global _uuidv7_last_ms, _uuidv7_seq
    with _uuidv7_lock:
        now_ms = int(time.time() * 1000)
        if now_ms < _uuidv7_last_ms:
            now_ms = _uuidv7_last_ms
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
    """Return an RFC 9562 UUIDv7 compliant 32-hex-char W3C trace ID.
    
    Guarantees millisecond time-ordering and global uniqueness across pods without
    relying on 1024-worker-ID hashing. Guaranteed native UUIDv7 on all Python versions.
    """
    if hasattr(uuid, "uuid7"):
        return uuid.uuid7().hex
    return _generate_rfc9562_uuidv7_hex()


def next_uuidv7_str(prefix: str = "") -> str:
    """Return an RFC 9562 UUIDv7 string identifier for B-Tree friendly PKs."""
    tid = next_uuidv7_trace_id()
    return f"{prefix}_{tid}" if prefix else tid

