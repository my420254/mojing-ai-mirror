"""Mojing 自研工具基类 ``MojingBaseTool`` 及工具调用参数指纹计算模块。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

ToolExecutionMode = Literal["inline", "durable"]
ToolRiskLevel = Literal["low", "medium", "high"]
ToolExposureScope = Literal["global", "tenant", "session", "agent", "skill"]


class InjectedToolArg:
    """服务端参数注入标记注解：声明对应字段由服务端注入，向大模型工具 Schema 完全隐藏。"""


class BaseTool(BaseModel):
    """替代 ``langchain_core.tools.BaseTool`` 的 Mojing 自研工具抽象基类。"""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    name: str = ""
    description: str = ""
    args_schema: type[BaseModel] | None = None

    @property
    def tool_call_schema(self) -> type[BaseModel] | None:
        if self.args_schema is None:
            return None
        injected = injected_arg_names_for_schema(self.args_schema)
        if not injected:
            return self.args_schema
        kept_fields: dict[str, Any] = {}
        for fname, finfo in self.args_schema.model_fields.items():
            if fname in injected:
                continue
            kept_fields[fname] = (finfo.annotation or Any, finfo)
        return create_model(f"{self.args_schema.__name__}ToolCallSchema", **kept_fields)

    async def ainvoke(self, input: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        del kwargs
        payload = dict(input or {})
        return await self._arun(**payload)

    async def _arun(self, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{type(self).__name__} must implement _arun")


def convert_to_openai_tool(tool: Any) -> dict[str, Any]:
    """将 ``BaseTool`` 对象或 OpenAI 工具字典统一转换为标准 OpenAI Function Calling Schema。"""
    if isinstance(tool, dict):
        if tool.get("type") == "function" or "function" in tool:
            return dict(tool)
        return {"type": "function", "function": dict(tool)}
    args_schema = getattr(tool, "args_schema", None)
    injected = injected_arg_names_for_schema(args_schema)
    if args_schema is not None and hasattr(args_schema, "model_json_schema"):
        schema = dict(args_schema.model_json_schema())
        props = dict(schema.get("properties") or {})
        for name in injected:
            props.pop(name, None)
        schema["properties"] = props
        if isinstance(schema.get("required"), list):
            schema["required"] = [
                req for req in schema["required"] if req not in injected
            ]
    else:
        schema = dict(
            getattr(tool, "parameters", None) or {"type": "object", "properties": {}}
        )
    return {
        "type": "function",
        "function": {
            "name": str(getattr(tool, "name", "") or ""),
            "description": str(getattr(tool, "description", "") or ""),
            "parameters": schema,
        },
    }


def injected_arg_names_for_schema(schema_cls: Any) -> set[str]:
    """提取类定义或实例字段中带有 ``InjectedToolArg`` 标记的参数字段名集合。"""
    fields = (
        getattr(schema_cls, "model_fields", None) if schema_cls is not None else None
    )
    if not isinstance(fields, dict):
        return set()
    injected: set[str] = set()
    for fname, finfo in fields.items():
        for meta in getattr(finfo, "metadata", None) or ():
            if (
                meta is InjectedToolArg
                or isinstance(meta, InjectedToolArg)
                or (isinstance(meta, type) and issubclass(meta, InjectedToolArg))
            ):
                injected.add(str(fname))
                break
    return injected


def compute_tool_call_fingerprint(
    tool_name: str, params: dict[str, Any] | str | None
) -> str:
    """为 ``(tool_name, params)`` 二元组计算确定性 SHA-256 指纹，供防重门禁与幂等缓存使用。"""
    if isinstance(params, str):
        try:
            parsed = json.loads(params)
        except Exception:
            parsed = params
    else:
        parsed = params or {}
    canonical = json.dumps(
        {"tool": str(tool_name or "").strip(), "params": parsed},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


@dataclass(slots=True)
class ToolResult:
    """``MojingBaseTool.execute()`` 的统一结构化返回信封（含正文文本与可选媒体引用）。"""

    content: str
    ok: bool = True
    error: str | None = None
    media: list[Any] = field(default_factory=list)
    persist_to_history: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, content: str, **kwargs: Any) -> ToolResult:
        return cls(content=content, ok=True, **kwargs)

    @classmethod
    def fail(cls, error: str, content: str | None = None, **kwargs: Any) -> ToolResult:
        return cls(
            content=content
            if content is not None
            else json.dumps({"ok": False, "error": error}, ensure_ascii=False),
            ok=False,
            error=error,
            **kwargs,
        )


class MojingBaseTool(BaseTool):
    """向后兼容的 LangChain ``BaseTool`` 适配子类，保留 Mojing 原有 ``execute`` 与 ``set_context`` 契约。"""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    name: str = ""
    description: str = ""
    parameters: ClassVar[dict[str, Any]] = {}
    needs_followup: ClassVar[bool] = True
    tool_category: ClassVar[str] = "sync_write"
    execution_mode: ClassVar[str] = "sync"
    risk_level: ClassVar[ToolRiskLevel] = "low"
    exposure_scope: ClassVar[ToolExposureScope] = "session"
    concurrency_safe: ClassVar[bool] = False
    read_only: ClassVar[bool] = False
    cacheable: ClassVar[bool] = False
    cache_ttl: ClassVar[int] = 0
    invalidates_tools: ClassVar[list[str]] = []

    _INSTANCE_OVERRIDABLE_CLASSVARS: ClassVar[frozenset[str]] = frozenset(
        {
            "parameters",
            "needs_followup",
            "tool_category",
            "execution_mode",
            "risk_level",
            "exposure_scope",
            "concurrency_safe",
            "read_only",
            "cacheable",
            "cache_ttl",
            "invalidates_tools",
        }
    )

    def __new__(cls, *args: Any, **kwargs: Any) -> MojingBaseTool:
        instance = super().__new__(cls)
        if cls.__init__ is not BaseTool.__init__:
            BaseTool.__init__(instance)
        return instance

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # 将未显式标注类型的类属性自动补全类型注解，使 Pydantic v2 BaseTool
        # 能够干净接纳 Mojing 的旧式工具定义。
        ann = cls.__dict__.get("__annotations__", {})
        new_ann = dict(ann)
        field_types: dict[str, Any] = {
            "name": str,
            "description": str,
            "args_schema": Any,
        }
        for attr, val in cls.__dict__.items():
            if attr in new_ann or attr.startswith("_") or attr == "model_config":
                continue
            if isinstance(val, (property, classmethod, staticmethod)) or (
                callable(val) and not isinstance(val, type)
            ):
                continue
            if attr in field_types:
                new_ann[attr] = field_types[attr]
            else:
                new_ann[attr] = ClassVar[Any]
        if new_ann != ann:
            cls.__annotations__ = new_ann
        super().__init_subclass__(**kwargs)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._INSTANCE_OVERRIDABLE_CLASSVARS:
            object.__setattr__(self, name, value)
            return
        super().__setattr__(name, value)

    def injected_arg_names(self) -> set[str]:
        """返回标注了 ``InjectedToolArg``（隐藏参数）的工具参数名列表。"""
        return injected_arg_names_for_schema(self.args_schema)

    def model_post_init(self, __context: Any) -> None:
        for attr in ("name", "description"):
            if isinstance(getattr(type(self), attr, None), property):
                self.__dict__.pop(attr, None)
        if (
            not isinstance(getattr(type(self), "parameters", None), property)
            and not self.parameters
            and self.args_schema is not None
        ):
            schema_model = (
                self.tool_call_schema if self.injected_arg_names() else self.args_schema
            )
            if hasattr(schema_model, "model_json_schema"):
                object.__setattr__(self, "parameters", schema_model.model_json_schema())

    def set_context(
        self, **kwargs: Any
    ) -> None:  # pragma: no cover - overridden by tools needing ctx
        return None

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.args_schema is None or not isinstance(params, dict):
            return params
        injected = self.injected_arg_names()
        clean_params = (
            {k: v for k, v in params.items() if k not in injected}
            if injected
            else params
        )
        try:
            validated = self.args_schema.model_validate(clean_params)
            return validated.model_dump(mode="python", exclude=injected or None)
        except ValidationError:
            return clean_params

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        if self.args_schema is None:
            return []
        try:
            self.args_schema.model_validate(params)
            return []
        except ValidationError as exc:
            errors: list[str] = []
            for item in exc.errors():
                loc = ".".join(str(part) for part in item.get("loc") or ()) or "params"
                errors.append(f"{loc}: {item.get('msg', 'invalid value')}")
            return errors

    def concurrency_safe_for(self, params: dict[str, Any]) -> bool:
        del params
        return bool(self.concurrency_safe)

    def to_openai_schema(self) -> dict[str, Any]:
        if self.args_schema is not None:
            return convert_to_openai_tool(self)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters or {"type": "object", "properties": {}},
            },
        }

    def to_schema(self) -> dict[str, Any]:
        return self.to_openai_schema()

    def _run(self, *args: Any, **kwargs: Any) -> str:
        raise NotImplementedError(
            "Mojing tools are async-only; use ainvoke() or execute()."
        )

    async def _arun(self, **kwargs: Any) -> str:
        result = await self.execute(**kwargs)
        if isinstance(result, ToolResult):
            return result.content
        return str(result)

    async def execute(self, **kwargs: Any) -> ToolResult:
        raise NotImplementedError

    async def prepare_task(self, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def on_task_submitted(self, task: Any, queue_id: str) -> None:
        del task, queue_id

    def durable_result(self, task: Any, queue_id: str) -> ToolResult:
        payload = {
            "ok": True,
            "action": "queued",
            "status": "queued",
            "tool": self.name,
            "task_id": getattr(task, "task_id", ""),
            "queue_id": queue_id,
        }
        return ToolResult.success(json.dumps(payload, ensure_ascii=False))


Tool = MojingBaseTool
