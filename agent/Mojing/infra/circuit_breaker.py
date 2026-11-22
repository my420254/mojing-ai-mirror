"""专用进程内滑动时间窗熔断器（``Mojing.infra.circuit_breaker``）。

主要用于硬件设备指令控制等下游调用（``Mojing.tools.device_command``），防止级联 RPC 超时雪崩：
- 进程内滑动时间窗队列，用于实时统计失败率百分比；
- 连续失败次数阈值，用于突发全量故障下的秒级快速熔断；
- 最小样本量门禁，避免冷启动低流量阶段误触发熔断；
- 半开（Half-Open）试探探测期，探测成功后再恢复至闭合（Closed）态；
- 支持熔断打开/异常时的可选降级回调（Fallback）执行；
- 注意：计数器维护在单进程内存中，不依赖外部状态存储。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from enum import Enum
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerOpenException(Exception):
    """当熔断器处于断开（OPEN）状态且拒绝放行下游调用时抛出的异常。"""


class CircuitBreaker:
    """企业级三态熔断器（CLOSED / OPEN / HALF_OPEN），支持滑动窗口失败率统计与半开探测恢复。"""

    def __init__(
        self,
        name: str = "default",
        *,
        failure_threshold: int = 5,
        min_request_threshold: int | None = None,
        failure_rate_threshold: float = 0.50,
        window_size_s: float = 60.0,
        recovery_timeout_s: float = 10.0,
        half_open_probes: int = 2,
        expected_exceptions: tuple[type[Exception], ...] | None = None,
        default_fallback: Callable[..., Any] | None = None,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.min_request_threshold = max(
            1,
            min_request_threshold
            if min_request_threshold is not None
            else failure_threshold,
        )
        self.failure_rate_threshold = max(0.01, min(1.0, failure_rate_threshold))
        self.window_size_s = max(1.0, window_size_s)
        self.recovery_timeout_s = max(0.01, recovery_timeout_s)
        self.half_open_probes = max(1, half_open_probes)
        self.expected_exceptions = expected_exceptions or (Exception,)
        self.default_fallback = default_fallback

        self._state = CircuitState.CLOSED
        self._last_state_change = time.monotonic()
        self._lock = asyncio.Lock()

        # 滑动窗口样本双端队列，元素结构为：(单调时钟时间戳, 是否成功: bool)
        self._window: deque[tuple[float, bool]] = deque()
        self._consecutive_failures = 0
        self._half_open_successes = 0
        self._half_open_in_flight = 0

        # 进程生命周期累计统计计数器
        self.total_calls = 0
        self.total_trips = 0
        self.total_fast_fails = 0

    @property
    def state(self) -> CircuitState:
        """获取熔断器当前状态；若处于 OPEN 状态且已过冷却恢复窗口，则自动流转为 HALF_OPEN。"""
        now = time.monotonic()
        if (
            self._state == CircuitState.OPEN
            and (now - self._last_state_change) >= self.recovery_timeout_s
        ):
            return CircuitState.HALF_OPEN
        return self._state

    def _trim_window(self, now: float) -> None:
        """剔除滑动窗口 ``window_size_s`` 之外的过期调用样本。"""
        cutoff = now - self.window_size_s
        while self._window and self._window[0][0] < cutoff:
            self._window.popleft()

    def _calculate_window_stats(self, now: float) -> tuple[int, int, float]:
        """返回当前有效滑动窗口内的 ``(总调用数, 失败数, 失败率)``。"""
        self._trim_window(now)
        total = len(self._window)
        if total == 0:
            return 0, 0, 0.0
        failures = sum(1 for _, ok in self._window if not ok)
        return total, failures, failures / total

    async def acquire_slot(self) -> bool:
        """发起下游调用前的熔断门禁检查；若本次请求被选为半开试探请求则放行并返回 True。"""
        async with self._lock:
            self.total_calls += 1
            now = time.monotonic()

            if self._state == CircuitState.OPEN:
                if (now - self._last_state_change) >= self.recovery_timeout_s:
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_successes = 0
                    self._half_open_in_flight = 0
                    logger.info(
                        "CircuitBreaker '%s' transitioning OPEN -> HALF_OPEN (probing)",
                        self.name,
                    )
                else:
                    self.total_fast_fails += 1
                    raise CircuitBreakerOpenException(
                        f"Circuit breaker '{self.name}' is OPEN. Fast failing without calling downstream."
                    )

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_in_flight >= self.half_open_probes:
                    self.total_fast_fails += 1
                    raise CircuitBreakerOpenException(
                        f"Circuit breaker '{self.name}' is HALF_OPEN with max probes in flight."
                    )
                self._half_open_in_flight += 1
                return True
            return False

    async def record_failure(self, is_half_open_probe: bool = False) -> None:
        """记录一次下游调用失败，并在突破连续失败或窗口失败率阈值时触发熔断跳闸（OPEN）。"""
        async with self._lock:
            if is_half_open_probe:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
            now = time.monotonic()
            self._window.append((now, False))
            self._consecutive_failures += 1

            should_trip = False
            trip_reason = ""
            if self._state == CircuitState.HALF_OPEN:
                should_trip = True
                trip_reason = "probe failed in HALF_OPEN"
            elif self._consecutive_failures >= self.failure_threshold:
                should_trip = True
                trip_reason = f"consecutive failures ({self._consecutive_failures}) >= threshold ({self.failure_threshold})"
            else:
                win_calls, win_fails, win_rate = self._calculate_window_stats(now)
                if (
                    win_calls >= self.min_request_threshold
                    and win_rate >= self.failure_rate_threshold
                ):
                    should_trip = True
                    trip_reason = (
                        f"sliding-window failure rate {win_rate:.1%} ({win_fails}/{win_calls}) "
                        f">= threshold {self.failure_rate_threshold:.1%}"
                    )

            if should_trip:
                self._trip_circuit(now, trip_reason)

    async def record_success(self, is_half_open_probe: bool = False) -> None:
        """记录一次下游调用成功；若半开态试探成功数达标则闭合恢复（CLOSED）。"""
        async with self._lock:
            if is_half_open_probe:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
            now = time.monotonic()
            self._window.append((now, True))
            self._consecutive_failures = 0

            if self._state == CircuitState.HALF_OPEN:
                self._half_open_successes += 1
                if self._half_open_successes >= self.half_open_probes:
                    self._state = CircuitState.CLOSED
                    self._last_state_change = now
                    self._window.clear()
                    self._consecutive_failures = 0
                    self._half_open_successes = 0
                    self._half_open_in_flight = 0
                    logger.info(
                        "CircuitBreaker '%s' probes passed (%s successes). Transitioning HALF_OPEN -> CLOSED",
                        self.name,
                        self.half_open_probes,
                    )

    async def call(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        fallback: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> T:
        """在滑动窗口熔断器保护下执行异步可调用对象。

        若熔断器已处于 OPEN 状态，则立即快速失败，或执行调用方提供的降级处理逻辑（fallback）。
        """
        try:
            is_half_open_probe = await self.acquire_slot()
        except CircuitBreakerOpenException:
            active_fallback = fallback or self.default_fallback
            if active_fallback is not None:
                return await self._execute_fallback(active_fallback, *args, **kwargs)
            raise

        call_success = False
        try:
            result = await func(*args, **kwargs)
            call_success = True
            return result
        except self.expected_exceptions as exc:
            call_success = False
            await self.record_failure(is_half_open_probe)
            active_fallback = fallback or self.default_fallback
            if active_fallback is not None:
                return await self._execute_fallback(active_fallback, *args, **kwargs)
            raise exc
        finally:
            if call_success:
                await self.record_success(is_half_open_probe)

    async def _execute_fallback(
        self, fb: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        """安全兼容地执行同步或异步降级处理器（fallback）。"""
        if inspect.iscoroutinefunction(fb):
            return await fb(*args, **kwargs)
        res = fb(*args, **kwargs)
        if inspect.isawaitable(res):
            return await res
        return res

    def _trip_circuit(self, now: float, reason: str) -> None:
        """将熔断器状态机切换至断开（OPEN）状态并记录跳闸时间戳。"""
        self._state = CircuitState.OPEN
        self._last_state_change = now
        self.total_trips += 1
        self._half_open_successes = 0
        self._half_open_in_flight = 0
        logger.warning("CircuitBreaker '%s' TRIPPED to OPEN: %s", self.name, reason)

    def reset(self) -> None:
        """人工强制复位熔断器至闭合（CLOSED）状态并清空滑动窗口历史样本。"""
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._half_open_successes = 0
        self._half_open_in_flight = 0
        self._window.clear()
        self._last_state_change = time.monotonic()

    def trip(self) -> None:
        """人工强制触发熔断器进入断开（OPEN）状态。"""
        self._trip_circuit(time.monotonic(), "manual trip")

    def get_metrics(self) -> dict[str, Any]:
        """返回包含滑动窗口失败率与全量累计指标在内的熔断器可观测快照。"""
        now = time.monotonic()
        win_calls, win_fails, win_rate = self._calculate_window_stats(now)
        return {
            "name": self.name,
            "state": self.state.value,
            "consecutive_failures": self._consecutive_failures,
            "failure_threshold": self.failure_threshold,
            "min_request_threshold": self.min_request_threshold,
            "failure_rate_threshold": self.failure_rate_threshold,
            "recovery_timeout_s": self.recovery_timeout_s,
            "half_open_probes": self.half_open_probes,
            "window_size_s": self.window_size_s,
            "window_calls": win_calls,
            "window_failures": win_fails,
            "window_failure_rate": round(win_rate, 4),
            "total_calls": self.total_calls,
            "total_trips": self.total_trips,
            "total_fast_fails": self.total_fast_fails,
        }
