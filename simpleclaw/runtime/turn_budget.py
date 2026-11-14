"""Per-turn token budget shared by the main loop and new durable dispatches."""

from __future__ import annotations

from contextvars import ContextVar, Token

from loguru import logger


class TurnTokenBudget:
    """Cap tokens for this user turn and any subtasks it tries to start.

    Already-queued Kafka or outbox work is not cancelled here. This only
    refuses new dispatches after the cap is hit.
    """

    def __init__(self, max_tokens: int = 16384) -> None:
        self.max_tokens = max_tokens
        self.used_tokens: int = 0
        self._tripped: bool = False

    def consume(self, tokens: int) -> bool:
        self.used_tokens += max(0, tokens)
        if self.used_tokens >= self.max_tokens:
            self._tripped = True
            logger.warning(
                "TurnTokenBudget TRIPPED: consumed={}/max={}",
                self.used_tokens,
                self.max_tokens,
            )
            return False
        return True

    def observe_provider_usage(self, *, input_tokens: int = 0, output_tokens: int = 0) -> bool:
        """Commit billed tokens from the model response. Missing usage is a no-op."""
        return self.consume(max(0, int(input_tokens)) + max(0, int(output_tokens)))

    @property
    def is_exceeded(self) -> bool:
        return self._tripped or self.used_tokens >= self.max_tokens

    def check_subtask_dispatch(self, task_type: str = "") -> tuple[bool, str]:
        if self.is_exceeded:
            reason = (
                f"单轮 Token 预算超额熔断 (已消耗 {self.used_tokens} / 上限 {self.max_tokens})，"
                f"已拒绝派发新子任务 '{task_type}'"
            )
            logger.warning("TurnTokenBudget blocked subtask: {}", reason)
            return False, reason
        return True, "OK"


_current_turn_budget: ContextVar[TurnTokenBudget | None] = ContextVar(
    "simpleclaw_turn_token_budget", default=None
)


def get_current_turn_budget() -> TurnTokenBudget | None:
    return _current_turn_budget.get()


def set_current_turn_budget(budget: TurnTokenBudget | None) -> Token:
    return _current_turn_budget.set(budget)


def reset_current_turn_budget(token: Token) -> None:
    _current_turn_budget.reset(token)
