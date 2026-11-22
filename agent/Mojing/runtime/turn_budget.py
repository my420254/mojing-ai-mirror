"""主对话循环与轮内新派发异步子任务共享的单回合 Token 预算控制器。"""

from __future__ import annotations

from contextvars import ContextVar, Token

from loguru import logger


class TurnTokenBudget:
    """对当前用户回合及其尝试新派发的后台子任务实施单轮总 Token 预算封顶。

    触发预算上限时仅拒绝派发新的增量任务，绝不会粗暴取消此前已进入 Kafka 或
    事务发件箱（Outbox）排队的在途任务。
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

    def observe_provider_usage(
        self, *, input_tokens: int = 0, output_tokens: int = 0
    ) -> bool:
        """从模型响应中扣除本步实耗的计费 Token 数；若响应未携带 usage 元数据则视作空操作。"""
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
