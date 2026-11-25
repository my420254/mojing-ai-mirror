"""Mojing 工具基类 MojingBaseTool 及工具调用参数指纹计算模块。

本模块直接复用标准 langchain_core.tools.BaseTool、InjectedToolArg 与
langchain_core.utils.function_calling.convert_to_openai_tool，不再手写
BaseTool、tool_call_schema 动态裁剪与 OpenAI Schema 转换轮子；
在此之上仅叠加 Mojing 业务所需的执行模式元数据(inline/durable)、异步 execute 契约
以及防重门禁所需的参数指纹计算能力。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from langchain_core.tools import BaseTool, InjectedToolArg
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict, ValidationError

ToolExecutionMode = Literal["inline", "durable"]
ToolRiskLevel = Literal["low", "medium", "high"]
ToolExposureScope = Literal["global", "tenant", "session", "agent", "skill"]


def injected_arg_names_for_schema(schema_cls: Any) -> set[str]:
    """提取 Pydantic 参数模型中带有 langchain_core InjectedToolArg 标记的服务端注入字段名集合。

    入参说明:
        schema_cls: 工具的 Pydantic args_schema 模型类，可为 None。

    返回值:
        需要向大模型隐藏、由服务端自动注入的参数字段名集合。

    安全考量:
        确保 tenant_key、session_key、media 等服务端受信上下文永远不会泄露到大模型 Schema 中，
        杜绝大模型幻觉伪造租户 ID 越权访问。
    """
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
    """为 (tool_name, params) 二元组计算确定性 SHA-256 指纹，供防重门禁与幂等缓存使用。

    入参说明:
        tool_name: 工具名称字符串。
        params: 工具入参字典或 JSON 字符串。

    返回值:
        24 位十六进制指纹字符串，用于单轮死循环检测与并发写操作去重。
    """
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
    """MojingBaseTool.execute() 的统一结构化返回信封(含正文文本与可选媒体引用)。

    字段说明:
        content: 返回给大模型或上层的文本/JSON 正文。
        ok: 本次工具执行是否成功。
        error: 失败时的错误摘要。
        media: 附带的媒体资产列表(如测肤图/报告截图)。
        persist_to_history: 是否允许写入长期对话历史。
        metadata: 扩展元数据(如 cache_hit、deduped、task_id)。
    """

    content: str
    ok: bool = True
    error: str | None = None
    media: list[Any] = field(default_factory=list)
    persist_to_history: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, content: str, **kwargs: Any) -> ToolResult:
        """快捷构造成功状态的 ToolResult 返回信封。

        入参说明:
            content: 工具成功返回的正文文本。

        返回值:
            ok=True 的 ToolResult 实例。
        """
        return cls(content=content, ok=True, **kwargs)

    @classmethod
    def fail(cls, error: str, content: str | None = None, **kwargs: Any) -> ToolResult:
        """快捷构造失败状态的 ToolResult 返回信封。

        入参说明:
            error: 失败原因文本。
            content: 可选自定义返回正文，为空时自动序列化标准失败 JSON。

        返回值:
            ok=False 的 ToolResult 实例。
        """
        return cls(
            content=content
            if content is not None
            else json.dumps({"ok": False, "error": error}, ensure_ascii=False),
            ok=False,
            error=error,
            **kwargs,
        )


class MojingBaseTool(BaseTool):
    """直接继承官方 langchain_core.tools.BaseTool 的 Mojing 业务工具基类。

    保留 Mojing 业务所需的异步 execute、durable 异步任务提交及并发/缓存元数据契约，
    同时完全兼容 LangChain 与 LangGraph 的标准 Tool 接口与 Schema 推导体系。
    """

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
        """在自定义 __init__ 子类实例化前预先完成 Pydantic BaseTool 底座初始化。

        返回值:
            已完成底座字段初始化的 MojingBaseTool 实例。
        """
        instance = super().__new__(cls)
        if cls.__init__ is not BaseTool.__init__:
            BaseTool.__init__(instance)
        return instance

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """自动为未显式标注类型的类属性补全注解，使官方 Pydantic BaseTool 兼容旧式工具写法。"""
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
        """允许按实例覆写白名单中的类变量元数据，其余字段走标准 Pydantic 赋值校验。

        入参说明:
            name: 属性名。
            value: 待赋值的属性内容。
        """
        if name in self._INSTANCE_OVERRIDABLE_CLASSVARS:
            object.__setattr__(self, name, value)
            return
        super().__setattr__(name, value)

    def injected_arg_names(self) -> set[str]:
        """返回标注了 InjectedToolArg 的服务端隐藏参数名集合。"""
        return injected_arg_names_for_schema(self.args_schema)

    def model_post_init(self, __context: Any) -> None:
        """在实例化后清理与 property 冲突的默认值，并按需缓存模型可见的 JSON Schema。

        入参说明:
            __context: Pydantic 初始化上下文。
        """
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
        """可选上下文绑定钩子，供需要接收租户或会话信息的状态工具覆写。"""
        return None

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """利用 Pydantic args_schema 对大模型传入的松散参数做类型转换与隐藏字段过滤。

        入参说明:
            params: 大模型生成的原始入参字典。

        返回值:
            经过类型强转并剔除服务端注入字段的干净参数字典。
        """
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
        """利用 Pydantic args_schema 校验入参合法性并返回人类可读错误列表。

        入参说明:
            params: 待校验的参数字典。

        返回值:
            校验通过返回空列表，失败则返回逐字段错误描述列表。
        """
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
        """判定本次调用是否允许与其他只读工具并发执行。

        入参说明:
            params: 本次调用的参数字典。

        返回值:
            允许并发返回 True，需写互斥锁保护返回 False。
        """
        del params
        return bool(self.concurrency_safe or getattr(self, "read_only", False))

    def to_openai_schema(self) -> dict[str, Any]:
        """通过 langchain_core.utils.function_calling.convert_to_openai_tool 导出标准 OpenAI 工具定义。

        返回值:
            可直接透传给大模型 Function Calling API 的标准字典结构。
        """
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
        """to_openai_schema 的语义别名，兼容历史调用方。"""
        return self.to_openai_schema()

    def _run(self, *args: Any, **kwargs: Any) -> str:
        """LangChain BaseTool 同步钩子占位: Mojing 工具全异步运行，禁止在事件循环中同步阻塞。"""
        raise NotImplementedError(
            "Mojing tools are async-only; use ainvoke() or execute()."
        )

    async def _arun(self, **kwargs: Any) -> str:
        """LangChain BaseTool 标准异步执行钩子，统一桥接至 Mojing 业务 execute 方法。

        返回值:
            工具执行结果的正文字符串。
        """
        result = await self.execute(**kwargs)
        if isinstance(result, ToolResult):
            return result.content
        return str(result)

    async def execute(self, **kwargs: Any) -> ToolResult:
        """同步内联工具(inline)的业务执行入口，由具体业务工具子类实现。"""
        raise NotImplementedError

    async def prepare_task(self, **kwargs: Any) -> Any:
        """持久化异步工具(durable)构造后台 TaskEnvelope 的入口，由具体异步工具子类实现。"""
        raise NotImplementedError

    async def on_task_submitted(self, task: Any, queue_id: str) -> None:
        """后台异步任务投递成功后的可选回调钩子。

        入参说明:
            task: 已提交的 TaskEnvelope 任务信封。
            queue_id: 队列返回的投递凭证 ID。
        """
        del task, queue_id

    def durable_result(self, task: Any, queue_id: str) -> ToolResult:
        """构造持久化异步工具排队成功后的标准 ToolResult 响应。

        入参说明:
            task: 已提交的任务信封。
            queue_id: 队列投递凭证 ID。

        返回值:
            包含 queued 状态、task_id 与 queue_id 的成功 ToolResult。
        """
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

__all__ = [
    "BaseTool",
    "InjectedToolArg",
    "MojingBaseTool",
    "Tool",
    "ToolExecutionMode",
    "ToolExposureScope",
    "ToolResult",
    "ToolRiskLevel",
    "compute_tool_call_fingerprint",
    "convert_to_openai_tool",
    "injected_arg_names_for_schema",
]
