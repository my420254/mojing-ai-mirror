"""应用组合根中循环依赖的显式延迟绑定（Late Binding）辅助函数。"""

from __future__ import annotations

from typing import Generic, TypeVar

T = TypeVar("T")


class BindingHandle(Generic[T]):
    """在循环依赖双方对象均完成实例化后，再显式回填绑定彼此引用，避免构造期死锁。"""

    def __init__(self, name: str) -> None:
        self._name = str(name or "dependency")
        self._value: T | None = None

    def bind(self, value: T) -> None:
        if self._value is not None and self._value is not value:
            raise RuntimeError(f"{self._name} is already bound")
        self._value = value

    def get(self) -> T | None:
        return self._value

    def require(self) -> T:
        if self._value is None:
            raise RuntimeError(f"{self._name} is not bound")
        return self._value


__all__ = ["BindingHandle"]
