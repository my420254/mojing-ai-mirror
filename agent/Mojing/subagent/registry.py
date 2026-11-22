"""子智能体能力定义（``SubagentDefinition``）中心化注册表。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, TypeAlias

from Mojing.subagent.definition import SubagentDefinition

if TYPE_CHECKING:
    from Mojing.subagent.base import SubagentBase


SubagentSpec: TypeAlias = "SubagentDefinition | SubagentBase"


class SubagentRegistry:
    """子智能体能力声明注册表。

    注册表本身不直接执行任何子智能体，而是为运行时与业务编排层提供统一稳定的
    能力发现契约，以便查询当前系统已注册且可用的子智能体清单。
    """

    def __init__(self, specs: Iterable[SubagentSpec] | None = None) -> None:
        self._definitions: dict[str, SubagentDefinition] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: SubagentSpec) -> SubagentDefinition:
        definition = normalize_subagent_definition(spec)
        if definition.name in self._definitions:
            raise ValueError(f"duplicate subagent definition: {definition.name}")
        self._definitions[definition.name] = definition
        return definition

    def get(self, name: str) -> SubagentDefinition | None:
        return self._definitions.get(str(name or "").strip())

    def require(self, name: str) -> SubagentDefinition:
        key = str(name or "").strip()
        definition = self.get(key)
        if definition is None:
            raise KeyError(f"unknown subagent definition: {key}")
        return definition

    def find_by_session_key(self, session_key: str) -> SubagentDefinition | None:
        for definition in self._definitions.values():
            if definition.matches_session_key(session_key):
                return definition
        return None

    def names(self) -> list[str]:
        return sorted(self._definitions)

    def items(self) -> list[SubagentDefinition]:
        return [self._definitions[name] for name in self.names()]

    def descriptors(self) -> list[dict]:
        return [definition.to_descriptor() for definition in self.items()]

    def __len__(self) -> int:
        return len(self._definitions)

    def __bool__(self) -> bool:
        return bool(self._definitions)


def normalize_subagent_definition(spec: SubagentSpec) -> SubagentDefinition:
    if isinstance(spec, SubagentDefinition):
        return spec
    return SubagentDefinition.from_base(spec)
