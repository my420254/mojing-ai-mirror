"""子智能体能力定义契约。

``SubagentBase`` 描述持久化子智能体通道（Lane）的运行形态；``SubagentDefinition`` 描述
某项子智能体能力应如何暴露、被路由选择以及受治理约束。将两者刻意分离，使同一套框架契约
可以统一表达持久化业务子智能体、临时派生 Worker 以及外部智能体。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from Mojing.subagent.runtime import SubagentPermission, SubagentRunMode

if TYPE_CHECKING:
    from Mojing.subagent.base import SubagentBase


SubagentKind = Literal["persistent", "ephemeral", "external"]
SubagentContextPolicy = Literal[
    "own_session",
    "inherit_parent_summary",
    "inherit_parent_history",
    "inherit_parent_system",
    "none",
]
SubagentResultContract = Literal[
    "reply_text",
    "artifact_summary",
    "runtime_task_completion",
    "attention_packet",
    "system_activation",
    "external",
]


@dataclass(slots=True)
class SubagentToolPolicy:
    """单个子智能体能力的工具暴露边界与允许清单策略。"""

    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    inherit_parent_tools: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SubagentDefinition:
    """单个子智能体能力的声明式元信息契约。

    本对象本身不是执行器，而是面向运行时层声明“该子智能体职责是什么、
    如何接收父级上下文、允许调用哪些工具、以及执行产物如何回传主会话”的统一描述。
    """

    name: str
    description: str = ""
    when_to_use: str = ""
    kind: SubagentKind = "persistent"
    default_run_mode: SubagentRunMode = "handoff"
    context_policy: SubagentContextPolicy = "own_session"
    result_contract: SubagentResultContract = "reply_text"
    tool_policy: SubagentToolPolicy = field(default_factory=SubagentToolPolicy)
    permission_profile: list[SubagentPermission] = field(default_factory=list)
    model: str | None = None
    max_turns: int | None = None
    adapter: "SubagentBase | None" = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        name = str(self.name or "").strip()
        if not name:
            raise ValueError("SubagentDefinition.name is required")
        self.name = name
        self.description = str(self.description or "").strip()
        self.when_to_use = str(self.when_to_use or "").strip()
        if self.max_turns is not None and self.max_turns <= 0:
            raise ValueError("SubagentDefinition.max_turns must be positive")
        if self.kind == "persistent" and self.adapter is None:
            # 允许注册仅包含元数据的声明定义（如用于文档/能力发现），但在描述符中显式标注
            # 缺少执行适配器，而不是在注册阶段直接报错阻断。
            self.metadata = {**self.metadata, "adapter_missing": True}

    @classmethod
    def from_base(
        cls,
        adapter: "SubagentBase",
        *,
        description: str | None = None,
        when_to_use: str | None = None,
        kind: SubagentKind | None = None,
        default_run_mode: SubagentRunMode | None = None,
        context_policy: SubagentContextPolicy | None = None,
        result_contract: SubagentResultContract | None = None,
        tool_policy: SubagentToolPolicy | None = None,
        permission_profile: list[SubagentPermission] | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "SubagentDefinition":
        effective_kind = kind or adapter.kind
        return cls(
            name=adapter.name,
            description=adapter.description if description is None else description,
            when_to_use=adapter.when_to_use if when_to_use is None else when_to_use,
            kind=effective_kind,
            default_run_mode=default_run_mode or adapter.default_run_mode,
            context_policy=context_policy or adapter.context_policy,
            result_contract=result_contract or adapter.result_contract,
            tool_policy=tool_policy or adapter.tool_policy,
            permission_profile=(
                list(adapter.permission_profile)
                if permission_profile is None
                else list(permission_profile)
            ),
            model=adapter.model if model is None else model,
            max_turns=adapter.max_turns if max_turns is None else max_turns,
            adapter=adapter,
            metadata=dict(adapter.metadata if metadata is None else metadata),
        )

    def session_key_for(self, tenant_key: str) -> str | None:
        if self.kind != "persistent" or self.adapter is None:
            return None
        return self.adapter.session_key_for(tenant_key)

    def matches_session_key(self, session_key: str) -> bool:
        if self.kind != "persistent" or self.adapter is None:
            return False
        return self.adapter.matches(session_key)

    def to_descriptor(self) -> dict[str, Any]:
        """生成对提示词渲染与工具目录暴露安全的精简能力描述符字典。"""

        return {
            "name": self.name,
            "description": self.description,
            "when_to_use": self.when_to_use,
            "kind": self.kind,
            "default_run_mode": self.default_run_mode,
            "context_policy": self.context_policy,
            "result_contract": self.result_contract,
            "tool_policy": self.tool_policy.to_dict(),
            "permission_profile": list(self.permission_profile),
            "model": self.model,
            "max_turns": self.max_turns,
            "metadata": dict(self.metadata),
        }
