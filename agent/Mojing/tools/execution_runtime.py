"""
工具执行运行时 (Tool Execution Runtime)

【模块定位与设计哲学】
让 ReActLoop (智能体推理循环) 保持极简与纯粹，将所有与具体工具执行相关的：
1. 校验防护 (JSON Schema 校验、业务参数校验、门禁 Lifecycle Gate、权限审批 Permission & Approval)
2. 执行派发 (Inline 同步执行 vs Durable 持久化异步执行)
3. 状态审计 (ToolInvocationStore 调用链生命周期追踪、耗时统计、链路 trace_id 穿透)
4. 结果归一化 (JSON 协议解析、成败状态自动研判、错误提示引导 Prompt 增强)
全部收敛内聚在此处。

【行业大厂标准化设计与解决的痛点】
- 痛点 1：LLM 生成的工具调用参数经常存在类型漂移（如数字变字符串、缺少必填字段）。
  解决：引入严格的 JSON Schema 预校验与 `cast_params` 自动强制类型转换，避免将脏数据抛入业务逻辑引发未捕获崩溃。
- 痛点 2：高危写操作（如删库、转账、发送外部通知）缺乏安全审批机制。
  解决：内置基于策略的权限拦截 (`ToolPermissionPolicy`) 与人机协同审批暂存器 (`ToolApprovalStore`)，支持 "ask" 挂起流程。
- 痛点 3：长耗时异步任务（Durable Tasks）容易因为进程重启、网络超时丢失上下文。
  解决：区分同步/持久化任务；Durable 任务通过 `TaskEnvelope` 打包投递到异步任务系统，并强校验多租户与会话上下文，杜绝无主任务。
- 痛点 4：LLM 遇到工具失败时若直接报错，往往会陷入无意义的重试死循环。
  解决：在报错信息末尾附带统一的反思引导标记 `_ERROR_HINT`，提示 LLM "分析上方错误并尝试其他途径"。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
import uuid
from typing import Any

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from loguru import logger

from Mojing.context.types import ToolCall
from Mojing.harness.approval import (
    InMemoryToolApprovalStore,
    MetadataToolPermissionPolicy,
    ToolApprovalStore,
    ToolPermissionDecision,
    ToolPermissionPolicy,
)
from Mojing.harness.tool_gates import (
    ToolGateDecision,
    ToolInvocationContext,
    ToolLifecycle,
)
from Mojing.infra.llm_obs import (
    observe_tool_failure,
    observe_tool_idempotent_replay,
    observe_tool_retry,
    observe_tool_uncertain_write,
)
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.interrupt import interrupted_result, is_interrupted
from Mojing.tools.invocation import (
    ToolInvocationCompletion,
    ToolInvocationRecord,
    ToolInvocationStore,
)


class ToolExecutionRuntime:
    """工具统一执行运行时 (ToolExecutionRuntime)

    负责承接来自 LLM 的单个 ToolCall，执行门禁校验、权限鉴权、模式派发、调用记录与结果归一化。
    """

    # 遇到错误时追加到结果末尾的引导提示，促使 LLM 进行反思与重规划，避免无脑死循环
    _ERROR_HINT = "\n\n[Analyze the error above and try a different approach.]"

    # 工具返回 JSON 中判定为“语义成功”的动作列表 (Action)
    # 包括执行完成、提交后台、进入队列、去重命中、需用户审批等良性业务状态
    _SUCCESS_ACTIONS = {
        "executed",
        "submitted",
        "queued",
        "wait_external",
        "triggered",
        "accepted",
        "noop",
        "deduped",
        "blocked",
        "deferred",
        "approval_required",
        "external",
        "waiting_external",
    }

    # 工具返回 JSON 中判定为“语义成功”的状态列表 (Status)
    _SUCCESS_STATUSES = {
        "executed",
        "submitted",
        "queued",
        "wait_external",
        "triggered",
        "triggered_async",
        "external",
        "waiting_external",
        "already_submitted_in_turn",
        "accepted",
        "noop",
        "deduped",
        "deferred",
    }

    def __init__(
        self,
        runtime_services: RuntimeServices | None = None,
        tool_lifecycle: ToolLifecycle | None = None,
        invocation_store: ToolInvocationStore | None = None,
        permission_policy: ToolPermissionPolicy | None = None,
        approval_store: ToolApprovalStore | None = None,
        *,
        tool_cache: object | None = None,
    ) -> None:
        """初始化工具执行运行时

        Args:
            runtime_services: 运行时全局底座服务（包含任务提交 submit_task 等能力，持久化异步工具必须）
            tool_lifecycle: 工具生命周期门禁钩子（在工具调用前后进行前置拦截与后置处理）
            invocation_store: 工具调用记录持久化存储（用于追踪工具调用链路、状态流转与可观测性）
            permission_policy: 工具执行权限策略（判断是允许 allow、拒绝 deny 还是需要审批 ask）
            approval_store: 人工审批挂起存储库（处理 ask 状态下的审批令牌消费与挂起）
            tool_cache: 工具缓存层
        """
        self._runtime_services = runtime_services
        self._tool_lifecycle = tool_lifecycle
        self._invocation_store = invocation_store
        self._tool_cache = tool_cache
        self._write_idempotency_ledger = None
        # 默认使用基于元数据的权限策略，若未提供则全量策略放行
        self._permission_policy = permission_policy or MetadataToolPermissionPolicy()
        # 默认使用内存型审批存储
        self._approval_store = approval_store or InMemoryToolApprovalStore()

    @property
    def runtime_services(self) -> RuntimeServices | None:
        """获取当前配置的运行时底座服务"""
        return self._runtime_services

    def set_runtime_services(self, runtime_services: RuntimeServices | None) -> None:
        """动态配置或热替换运行时底座服务"""
        self._runtime_services = runtime_services

    @property
    def tool_lifecycle(self) -> ToolLifecycle | None:
        """获取当前生命周期门禁钩子"""
        return self._tool_lifecycle

    def set_tool_lifecycle(self, tool_lifecycle: ToolLifecycle | None) -> None:
        """动态配置或热替换工具生命周期门禁钩子"""
        self._tool_lifecycle = tool_lifecycle

    @property
    def invocation_store(self) -> ToolInvocationStore | None:
        """获取工具调用记录审计存储库"""
        return self._invocation_store

    def set_invocation_store(
        self, invocation_store: ToolInvocationStore | None
    ) -> None:
        """动态配置或热替换工具调用记录存储库"""
        self._invocation_store = invocation_store

    @property
    def permission_policy(self) -> ToolPermissionPolicy:
        """获取工具权限管控策略"""
        return self._permission_policy

    @property
    def approval_store(self) -> ToolApprovalStore:
        """获取人机协同审批存储库"""
        return self._approval_store

    @property
    def tool_cache(self) -> Any:
        """获取工具结果与写状态缓存器"""
        return self._tool_cache

    def set_tool_cache(self, tool_cache: Any) -> None:
        """动态配置或热替换工具结果与写状态缓存器"""
        self._tool_cache = tool_cache
        self._write_idempotency_ledger = None

    async def invoke(
        self,
        call: ToolCall,
        tool: Tool | None,
        available_tools: list[str],
        *,
        interrupt_event: asyncio.Event | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolResult:
        """执行单一工具调用的核心总入口

        完整编排流程：
        1. 存在性检查：检查模型调用的工具名称是否在注册表中，不在则列出可用工具辅助 LLM 纠错。
        2. 中断事件检测：检查是否已被外部取消或打断（如用户插话打断）。
        3. 参数 Schema 校验：根据工具声明的 JSON Schema 进行严格的结构与类型校验。
        4. 参数类型强转：调用 `tool.cast_params` 将松散字符串转为业务所需数据类型。
        5. 构建调用上下文与审计记录：分配全局唯一的 `invocation_id`，标记为 `running`。
        6. 自定义业务参数校验：调用 `tool.validate_params` 进行深层业务规则检验。
        7. 生命周期门禁检查：调用 `tool_lifecycle.before_tool` 判定是否允许放行。
        8. 权限管控与审批拦截：调用 `permission_policy.check`，若需审批则返回审批挂起卡片。
        9. 执行派发：根据 `tool.execution_mode` 分流到 Durable 异步执行或 Inline 同步执行。
        10. 状态审计完成与结果归一化：落盘执行状态并返回标准化的 `ToolResult`。

        Args:
            call: 大模型生成的工具调用结构 (包含 id, name, arguments)
            tool: 查找到的对应 Tool 实例（若不存在则为 None）
            available_tools: 当前轮次大模型可见的所有工具名称列表
            interrupt_event: 外部异步打断事件通知机制

        Returns:
            归一化后的标准 ToolResult
        """
        # 1. 工具存在性校验：若模型幻觉了不存在的工具名，直接返回错误并友好地告知可用工具列表
        if tool is None:
            available = ", ".join(available_tools)
            return self._error_result(
                f"Unknown tool: '{call.name}'. Available: {available}"
            )

        # 2. 调用前检查中断信号（若用户在执行前已打断，直接快速失败，避免浪费资源）
        if is_interrupted(interrupt_event):
            return interrupted_result(call.name, "not_started")

        invocation_id: str | None = None
        raw_params: dict[str, Any] = dict(call.arguments or {})
        injected_names = (
            tool.injected_arg_names() if hasattr(tool, "injected_arg_names") else set()
        )
        if injected_names:
            raw_params = {
                k: v for k, v in raw_params.items() if k not in injected_names
            }
        resolved_ctx = self._resolve_runtime_context(tool, runtime_context)

        # 3. JSON Schema 格式合法性严格检查
        schema_errors = _json_schema_errors(tool.parameters, raw_params)
        if schema_errors:
            return self._error_result(
                f"Invalid parameters for tool '{call.name}': "
                + "; ".join(schema_errors)
                + " [参数不合法，必须修改参数后重试，禁止原样重复调用]"
            )

        # 4. 参数类型纠偏与归一化（例如将字符串 "123" 强转为整型 123）
        params = raw_params
        try:
            params = tool.cast_params(params)
        except Exception as exc:
            logger.warning("tool cast_params failed: tool={} err={}", call.name, exc)
            return self._error_result(
                f"Failed to normalize parameters for '{call.name}': {self._stringify(exc)} [参数类型错误，必须修改参数格式后重试]"
            )

        # 5. 构建工具调用上下文，并在审计存储中记录“调用已启动 (running)”
        ctx = self._build_invocation_context(
            call,
            tool,
            params,
            available_tools,
            runtime_context=resolved_ctx,
        )
        invocation_id = await self._record_invocation_started(ctx)

        # 6. 工具内部深度业务参数校验
        try:
            errors = tool.validate_params(params)
        except Exception as exc:
            logger.warning(
                "tool validate_params failed: tool={} err={}", call.name, exc
            )
            result = self._error_result(
                f"Validator failed for '{call.name}': {self._stringify(exc)} [参数校验异常，必须修改参数后重试]"
            )
            await self._mark_invocation_completed(invocation_id, tool, result)
            return result

        if errors:
            result = self._error_result(
                f"Invalid parameters for tool '{call.name}': "
                + "; ".join(str(e) for e in errors)
                + " [参数不合法，必须修改参数后重试，禁止原样重复调用]"
            )
            await self._mark_invocation_completed(invocation_id, tool, result)
            return result

        # 7. 执行生命周期门禁拦截检查 (Lifecycle Gate)
        gated = await self._invoke_before_tool(ctx)
        if gated is not None:
            await self._mark_invocation_completed(invocation_id, tool, gated)
            return gated

        # 8. 权限管控校验与审批流程 (Permission & Approval Gate)
        permission_result = await self._check_permission(ctx)
        if permission_result is not None:
            await self._mark_invocation_completed(
                invocation_id, tool, permission_result
            )
            return permission_result

        # 9. 真正执行前的最后一次中断检测
        if is_interrupted(interrupt_event):
            result = interrupted_result(call.name, "not_started")
            await self._mark_invocation_completed(invocation_id, tool, result)
            return result

        # 10. 模式分流派发：Durable 持久化异步执行 vs Inline 内存同步执行
        try:
            if tool.execution_mode == "durable":
                result = await self._invoke_durable(
                    tool,
                    params,
                    interrupt_event=interrupt_event,
                    runtime_context=resolved_ctx,
                )
            else:
                result = await self._invoke_inline(
                    tool,
                    params,
                    interrupt_event=interrupt_event,
                    runtime_context=resolved_ctx,
                )
        except asyncio.CancelledError:
            # 捕获协程级取消信号，准确审计记录为 cancelled 状态后重新向上抛出
            await self._mark_invocation_completed(
                invocation_id,
                tool,
                interrupted_result(call.name, "cancelled"),
            )
            raise

        # 11. 标记审计记录为已完成 (completed/failed/succeeded)
        await self._mark_invocation_completed(invocation_id, tool, result)
        return result

    async def _check_permission(self, ctx: ToolInvocationContext) -> ToolResult | None:
        """检查工具调用权限，并在需要人工审批时挂起等待

        Returns:
            若放行执行返回 None；若拒绝或需要人工审批则返回格式化的 ToolResult
        """
        try:
            decision = await self._permission_policy.check(ctx)
        except Exception as exc:
            logger.warning(
                "tool permission check failed: tool={} err={}", ctx.tool_name, exc
            )
            return self._error_result(
                f"Tool '{ctx.tool_name}' permission check failed: {self._stringify(exc)}"
            )

        if not isinstance(decision, ToolPermissionDecision):
            return self._error_result(
                f"Tool '{ctx.tool_name}' permission policy returned an invalid decision"
            )

        # 策略放行：直接继续后续执行
        if decision.behavior == "allow":
            return None
        # 策略拒绝：直接阻止并告知原因
        if decision.behavior == "deny":
            return self._permission_result(ctx.tool_name, decision)
        # 策略非 allow/deny/ask，防御性报错
        if decision.behavior != "ask":
            return self._error_result(
                f"Tool '{ctx.tool_name}' returned unknown permission behavior: {decision.behavior}"
            )

        # 策略为 ask：需要人机协同审批
        try:
            # 尝试消费是否已存在此前审批通过的凭证
            approved = await self._approval_store.consume_approved(ctx)
            if approved is not None:
                return None
            # 无有效审批凭证，向审批中心注册一条待审批请求
            request = await self._approval_store.request(ctx, reason=decision.reason)
        except Exception as exc:
            logger.warning(
                "tool approval store failed: tool={} err={}", ctx.tool_name, exc
            )
            return self._error_result(
                f"Tool '{ctx.tool_name}' approval check failed: {self._stringify(exc)}"
            )

        # 组装返回给 LLM 的语义卡片，告知“需要用户审批”，并携带 approval_id 引导用户或前端介入
        payload = {
            "ok": True,
            "action": "approval_required",
            "allowed": False,
            **request.to_payload(),
            "message_focus": "Ask the user to approve this exact tool invocation before retrying it.",
        }
        return ToolResult(
            content=json.dumps(payload, ensure_ascii=False),
            ok=True,
            metadata={"approval_id": request.approval_id},
        )

    async def _invoke_before_tool(
        self,
        ctx: ToolInvocationContext,
    ) -> ToolResult | None:
        """执行生命周期前置门禁钩子 (Lifecycle Gate)"""
        if self._tool_lifecycle is None:
            return None
        try:
            decision = await self._tool_lifecycle.before_tool(ctx)
        except Exception as exc:
            logger.warning(
                "tool before_tool failed: tool={} err={}", ctx.tool_name, exc
            )
            return self._error_result(
                f"Tool '{ctx.tool_name}' before_tool check failed: {self._stringify(exc)}"
            )
        if decision is None or decision.allowed:
            return None
        return self.normalize_result(self._gate_result(ctx.tool_name, decision))

    @staticmethod
    def _resolve_runtime_context(
        tool: Tool,
        runtime_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """使用单次调用显式传入的 ``runtime_context`` 覆盖合并旧式 ``tool._*`` 上下文属性。"""
        resolved: dict[str, Any] = {}
        for attr in (
            "_agent_name",
            "_tenant_key",
            "_session_key",
            "_origin_session_key",
            "_query",
            "_media",
            "_message_id",
            "_trace_id",
        ):
            value = getattr(tool, attr, None)
            if value not in (None, ""):
                resolved[attr.removeprefix("_")] = value
        if isinstance(runtime_context, dict):
            for key, value in runtime_context.items():
                if value not in (None, ""):
                    resolved[str(key)] = value
        if "user_query" not in resolved and resolved.get("query"):
            resolved["user_query"] = resolved["query"]
        return resolved

    @staticmethod
    def _build_invocation_context(
        call: ToolCall,
        tool: Tool,
        params: dict[str, Any],
        available_tools: list[str],
        *,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolInvocationContext:
        """根据模型调用与工具元数据组装统一的调用上下文 (ToolInvocationContext)"""
        metadata = ToolExecutionRuntime._resolve_runtime_context(tool, runtime_context)

        return ToolInvocationContext(
            call=call,
            tool=tool,
            tool_name=call.name,
            params=params,
            available_tools=list(available_tools),
            agent_name=_clean_optional_str(metadata.get("agent_name")),
            tenant_key=_clean_optional_str(metadata.get("tenant_key")),
            session_key=_clean_optional_str(metadata.get("session_key")),
            origin_session_key=_clean_optional_str(metadata.get("origin_session_key")),
            user_message=_clean_optional_str(metadata.get("query")),
            metadata=metadata,
        )

    async def _invoke_inline(
        self,
        tool: Tool,
        params: dict[str, Any],
        *,
        interrupt_event: asyncio.Event | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolResult:
        """执行同步内联工具 (Inline Tool Execution)

        直接在当前智能体事件循环中异步调用 `tool.execute(**params)`，并进行微秒级耗时监控。
        """
        if is_interrupted(interrupt_event):
            return interrupted_result(tool.name, "not_started")
        started = time.perf_counter()
        tool_cat = _tool_category(tool)
        is_read_only = (
            tool_cat == "sync_read"
            or getattr(tool, "is_read_only", False)
            or getattr(tool, "read_only", False)
        )

        resolved_ctx = self._resolve_runtime_context(tool, runtime_context)
        tenant_key = str(resolved_ctx.get("tenant_key") or "").strip()
        session_key = str(resolved_ctx.get("session_key") or "").strip()
        query = str(resolved_ctx.get("query") or "").strip()
        msg_id = str(resolved_ctx.get("message_id") or "").strip()

        injected_names = (
            tool.injected_arg_names() if hasattr(tool, "injected_arg_names") else set()
        )
        exec_params = dict(params)
        for key in injected_names:
            if key in resolved_ctx:
                exec_params[key] = resolved_ctx[key]

        ctx_dict: dict[str, Any] = {}
        if tenant_key:
            ctx_dict["tenant_key"] = tenant_key
        if session_key:
            ctx_dict["session_key"] = session_key
        if query:
            ctx_dict["query"] = query

        # 缓存判定：只读工具且未被显式禁止缓存
        is_cacheable = is_read_only and getattr(tool, "cacheable", True)
        if tool.name in ("retrieve_evidence", "runtime_status", "cron_list"):
            is_cacheable = False

        if is_cacheable and self._tool_cache is not None:
            cached_entry = await self._tool_cache.get_entry(
                tool.name,
                params,
                tenant_key=tenant_key or None,
                context=ctx_dict or None,
            )
            if cached_entry is not None:
                cached_content, cached_media = cached_entry
                return ToolResult(
                    content=cached_content,
                    media=cached_media,
                    ok=True,
                    metadata={"cache_hit": True},
                )

        # 写工具并发与幂等保护
        idemp_key = ""
        if not is_read_only and self._tool_cache is not None:
            sig = hashlib.sha256(
                json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            idemp_key = f"{tenant_key}:{session_key}:{msg_id}:{tool.name}:{sig}"
            state = await self._tool_cache.get_write_state(idemp_key)
            if state:
                short_circuit = self._write_idempotency_result(tool.name, state)
                if short_circuit is not None:
                    return short_circuit
            claimed, existing = await self._tool_cache.claim_write_state(
                idemp_key, {"status": "in_flight"}
            )
            if not claimed:
                short_circuit = self._write_idempotency_result(
                    tool.name, existing or {"status": "in_flight"}
                )
                if short_circuit is not None:
                    return short_circuit
                return ToolResult(
                    content="Error: Concurrent write already in flight.",
                    ok=False,
                    metadata={"deduped": True, "error_code": "WRITE_ALREADY_IN_FLIGHT"},
                )

        timeout_s = getattr(tool, "timeout_s", None)
        retried_count = 0
        try:
            if timeout_s is not None and not is_read_only:
                result = await asyncio.wait_for(
                    tool.execute(**exec_params), timeout=float(timeout_s)
                )
            else:
                result = await tool.execute(**exec_params)
        except TimeoutError:
            if idemp_key and self._tool_cache is not None:
                await self._tool_cache.set_write_state(
                    idemp_key, {"status": "uncertain_after_timeout"}
                )
            observe_tool_uncertain_write(tool.name)
            observe_tool_failure(tool.name, "WRITE_TOOL_TIMEOUT_NO_RETRY")
            return ToolResult(
                content="Error: Write tool execution timed out, state uncertain",
                ok=False,
                metadata={
                    "error_code": "WRITE_TOOL_TIMEOUT_NO_RETRY",
                    "side_effect_status": "uncertain_may_have_executed",
                },
            )
        except Exception as exc:
            # 判断是否为瞬时网络/超时异常
            is_transient = isinstance(
                exc,
                (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError),
            ) or any(
                k in str(exc).lower()
                for k in ("timeout", "connection", "connect", "reset by peer")
            )

            # 瞬时网络错误且为只读工具时：使用 tenacity 退避重试一次
            if is_transient and is_read_only and not is_interrupted(interrupt_event):
                from tenacity import AsyncRetrying, stop_after_attempt, wait_fixed

                logger.info(
                    "tool '{}' transient error ({}), retrying once with tenacity backoff...",
                    tool.name,
                    exc,
                )
                observe_tool_retry(tool.name, "transient_network")
                retried_count = 1
                try:
                    async for attempt in AsyncRetrying(
                        stop=stop_after_attempt(1),
                        wait=wait_fixed(0.5),
                        reraise=True,
                    ):
                        with attempt:
                            await asyncio.sleep(0.5)
                            result = await tool.execute(**exec_params)
                except Exception as retry_exc:
                    logger.warning(
                        "tool '{}' transient retry failed: {}", tool.name, retry_exc
                    )
                    observe_tool_failure(tool.name, "TRANSIENT_RETRY_EXHAUSTED")
                    return self._error_result(
                        f"Tool '{tool.name}' network timeout/transient error after retry: {self._stringify(retry_exc)}"
                    )
            else:
                logger.warning("tool execute failed: tool={} err={}", tool.name, exc)
                observe_tool_failure(tool.name, "UNHANDLED_EXCEPTION")
                if idemp_key and self._tool_cache is not None:
                    await self._tool_cache.clear_write_state(idemp_key)
                return self._error_result(
                    f"Tool '{tool.name}' raised: {self._stringify(exc)}"
                )

        normalized = self.normalize_result(result)
        if retried_count > 0:
            normalized.metadata["retry_count"] = retried_count
        if normalized.ok:
            _log_inline_tool(tool.name, _elapsed_ms(started))
            if is_cacheable and self._tool_cache is not None:
                await self._tool_cache.put(
                    tool.name,
                    params,
                    normalized.content,
                    tenant_key=tenant_key or None,
                    context=ctx_dict or None,
                    media=list(normalized.media),
                )
            if hasattr(tool, "invalidates_tools") and self._tool_cache is not None:
                for target in tool.invalidates_tools:
                    await self._tool_cache.invalidate(
                        target, tenant_key=tenant_key or None
                    )
            if idemp_key and self._tool_cache is not None:
                await self._tool_cache.set_write_state(
                    idemp_key,
                    {
                        "status": "succeeded",
                        "content": str(normalized.content or "")[:8192],
                        "media": list(normalized.media),
                        "metadata": dict(normalized.metadata or {}),
                    },
                )
        else:
            observe_tool_failure(
                tool.name, str(normalized.metadata.get("error_code") or "tool_error")
            )
            if idemp_key and self._tool_cache is not None:
                side_status = normalized.metadata.get("side_effect_status")
                if side_status == "not_executed":
                    await self._tool_cache.clear_write_state(idemp_key)
                elif side_status == "uncertain_may_have_executed":
                    observe_tool_uncertain_write(tool.name)
                    await self._tool_cache.set_write_state(
                        idemp_key, {"status": "uncertain_after_timeout"}
                    )
                else:
                    await self._tool_cache.clear_write_state(idemp_key)

        return normalized

    @staticmethod
    def _write_idempotency_result(
        tool_name: str, state: dict[str, Any]
    ) -> ToolResult | None:
        status = str(state.get("status") or "").strip()
        if status == "succeeded":
            observe_tool_idempotent_replay(tool_name)
            replay_meta = dict(state.get("metadata") or {})
            replay_meta.update({"replayed": True, "deduped": True})
            return ToolResult(
                content=str(state.get("content") or ""),
                media=list(state.get("media") or []),
                ok=True,
                metadata=replay_meta,
            )
        if status == "uncertain_after_timeout":
            observe_tool_uncertain_write(tool_name)
            return ToolResult(
                content="Error: Write operation state is uncertain after timeout. Re-execution blocked.",
                ok=False,
                metadata={
                    "error_code": "WRITE_UNCERTAIN_AFTER_TIMEOUT",
                    "side_effect_status": "uncertain_may_have_executed",
                },
            )
        return None

    async def _invoke_durable(
        self,
        tool: Tool,
        params: dict[str, Any],
        *,
        interrupt_event: asyncio.Event | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> ToolResult:
        """执行持久化异步工具 (Durable Tool Execution)

        行业生产级异步任务生命周期编排：
        1. 准备阶段：调用 `tool.prepare_task(**params)` 打包任务信封 `TaskEnvelope`。
        2. 上下文绑定：将当前 trace_id 穿透注入到 TaskEnvelope 及载荷中，实现全链路追踪。
        3. 安全校验：严格核对多租户 tenant_key 与会话 session_key，杜绝跨租户乱入。
        4. 投递后台：通过 `runtime_services.submit_task` 提交到后台持久化任务队列（如 Postgres/Redis/Celery）。
        5. 提交后回调：触发 `tool.on_task_submitted` 进行业务级标记或持久化。
        6. 构造返回：生成包含任务排队信息的 ToolResult 返回给 LLM。
        """
        if self._runtime_services is None:
            return self._error_result(
                f"Tool '{tool.name}' requires runtime services for durable execution"
            )

        resolved_ctx = self._resolve_runtime_context(tool, runtime_context)
        injected_names = (
            tool.injected_arg_names() if hasattr(tool, "injected_arg_names") else set()
        )
        exec_params = dict(params)
        for key in injected_names:
            if key in resolved_ctx:
                exec_params[key] = resolved_ctx[key]

        # 1. 准备任务信封
        try:
            prepared = await tool.prepare_task(**exec_params)
        except Exception as exc:
            logger.warning("tool prepare_task failed: tool={} err={}", tool.name, exc)
            return self._error_result(
                f"Tool '{tool.name}' failed to prepare task: {self._stringify(exc)}"
            )

        if isinstance(prepared, ToolResult):
            return self.normalize_result(prepared)
        if not isinstance(prepared, TaskEnvelope):
            return self._error_result(
                f"Tool '{tool.name}' returned invalid durable task"
            )

        # 2. 注入全局链路追踪 trace_id
        tool_trace_id = _clean_optional_str(resolved_ctx.get("trace_id"))
        if tool_trace_id:
            prepared.trace_id = tool_trace_id
            if isinstance(prepared.payload, dict):
                prepared.payload["trace_id"] = tool_trace_id

        # 3. 校验多租户与会话隔离完整性
        context_error = self._validate_durable_task_context(tool, prepared)
        if context_error:
            return self._error_result(context_error)

        # 4. 提交前若已被打断，则放弃投递
        if is_interrupted(interrupt_event):
            logger.info(
                "durable tool skipped before submit after interrupt: tool={}", tool.name
            )
            return interrupted_result(tool.name, "not_submitted")

        # 5. 投递至后台任务队列
        started = time.perf_counter()
        try:
            queue_id = await self._submit_runtime_task(prepared, tool_name=tool.name)
        except Exception as exc:
            logger.warning("tool durable submit failed: tool={} err={}", tool.name, exc)
            return self._error_result(
                f"Tool '{tool.name}' failed to submit task: {self._stringify(exc)}"
            )
        _log_durable_tool(tool.name, _elapsed_ms(started))

        # 6. 触发投递成功回调
        try:
            await tool.on_task_submitted(prepared, queue_id)
        except Exception as exc:
            logger.warning(
                "tool on_task_submitted failed: tool={} err={}", tool.name, exc
            )

        # 7. 返回携带排队凭证的统一结果
        return self.normalize_result(tool.durable_result(prepared, queue_id))

    @staticmethod
    def _validate_durable_task_context(tool: Tool, task: TaskEnvelope) -> str | None:
        """严格校验持久化异步任务的租户与会话有效性，杜绝无主或跨租户任务污染"""
        tenant_key = str(task.tenant_key or "").strip()
        session_key = str(task.session_key or "").strip()
        if not tenant_key or tenant_key == "__default__":
            return (
                f"Tool '{tool.name}' refused to submit durable task because tenant context is missing. "
                "This is a runtime wiring error; do not claim the task was submitted."
            )
        if session_key == "cli:direct":
            return (
                f"Tool '{tool.name}' refused to submit durable task because session context is missing. "
                "This is a runtime wiring error; do not claim the task was submitted."
            )
        return None

    async def _submit_runtime_task(self, task: TaskEnvelope, *, tool_name: str) -> str:
        """向底层运行时服务提交任务，自动适配单参或包含 tool_name 关键字的双参接口"""
        if self._runtime_services is None:
            raise RuntimeError("runtime services are not configured")
        from Mojing.runtime.turn_budget import get_current_turn_budget

        budget = get_current_turn_budget()
        if budget is not None:
            allowed, reason = budget.check_subtask_dispatch(task.task_type or tool_name)
            if not allowed:
                raise RuntimeError(reason)
        submit_task = self._runtime_services.submit_task
        if _call_accepts_keyword(submit_task, "tool_name"):
            return await submit_task(task, tool_name=tool_name)
        return await submit_task(task)

    async def _record_invocation_started(
        self, ctx: ToolInvocationContext
    ) -> str | None:
        """在审计存储中记录工具调用已开始 (status=running)"""
        if self._invocation_store is None:
            return None
        invocation_id = uuid.uuid4().hex
        tool = ctx.tool
        record = ToolInvocationRecord(
            invocation_id=invocation_id,
            tenant_key=ctx.tenant_key or "",
            session_key=ctx.session_key or "",
            tool_call_id=ctx.call.id,
            tool_name=ctx.tool_name,
            tool_category=_tool_category(tool),
            execution_mode=str(getattr(tool, "execution_mode", "")),
            status="running",
            input_json=_json_object(ctx.params),
            source_message_id=_clean_optional_str(ctx.metadata.get("message_id")),
            trace_id=_clean_optional_str(ctx.metadata.get("trace_id")),
        )
        try:
            await self._invocation_store.record_started(record)
        except Exception as exc:
            logger.warning(
                "tool invocation record_started failed: tool={} err={}",
                ctx.tool_name,
                exc,
            )
            return None
        return invocation_id

    async def _mark_invocation_completed(
        self,
        invocation_id: str | None,
        tool: Tool,
        result: ToolResult,
    ) -> None:
        """在审计存储中回填工具调用的最终结果与状态 (succeeded/failed/deduped/blocked)"""
        if not invocation_id or self._invocation_store is None:
            return
        payload = self._parse_payload(result.content) or {}
        completion = ToolInvocationCompletion(
            status=_invocation_status(tool, result, payload),
            output_summary=_summary(result.content),
            runtime_task_id=_optional_str(payload.get("task_id")),
            business_ref_type=_business_ref_type(tool, payload),
            business_ref_id=_business_ref_id(tool, payload),
            trace_id=_optional_str(payload.get("trace_id"))
            or _clean_optional_str(getattr(tool, "_trace_id", None)),
            last_error=_last_error(result, payload),
        )
        try:
            await self._invocation_store.mark_completed(invocation_id, completion)
        except Exception as exc:
            logger.warning(
                "tool invocation mark_completed failed: tool={} err={}", tool.name, exc
            )

    def normalize_result(self, result: ToolResult) -> ToolResult:
        """结果归一化处理器

        【设计目标】
        统一各工具风格不一的返回值，将 JSON 协议与文本返回解析为严格标准化的 `ToolResult`。
        自动辨识内部 JSON 中的 `ok`、`action`、`status`、`error` 字段，并在失败时自动追加 `_ERROR_HINT`。
        """
        payload = self._parse_payload(result.content)
        # 非 JSON 普通文本输出
        if payload is None:
            if result.ok:
                return result
            return ToolResult(
                content=self._with_error_hint(result.content),
                ok=False,
                persist_to_history=result.persist_to_history,
                metadata=dict(result.metadata),
                media=list(result.media),
            )

        # 结构化 JSON 载荷成功判定
        ok = self._payload_indicates_success(payload)
        if ok:
            return ToolResult(
                content=result.content,
                ok=True,
                persist_to_history=result.persist_to_history,
                metadata=dict(result.metadata),
                media=list(result.media),
            )

        # 结构化 JSON 载荷失败判定
        error = payload.get("error")
        if error is not None:
            err_text = result.content or f"Error: {error}"
            return ToolResult(
                content=self._with_error_hint(err_text),
                ok=False,
                persist_to_history=result.persist_to_history,
                metadata=dict(result.metadata),
                media=list(result.media),
            )
        if result.ok:
            return result
        return ToolResult(
            content=self._with_error_hint(result.content),
            ok=False,
            persist_to_history=result.persist_to_history,
            metadata=dict(result.metadata),
            media=list(result.media),
        )

    @classmethod
    def _payload_indicates_success(cls, payload: dict[str, Any]) -> bool:
        """判定 JSON 字典载荷是否代表业务执行成功"""
        explicit_ok = payload.get("ok")
        if isinstance(explicit_ok, bool):
            return explicit_ok
        action = str(payload.get("action") or "").strip().lower()
        status = str(payload.get("status") or "").strip().lower()
        if action in cls._SUCCESS_ACTIONS or status in cls._SUCCESS_STATUSES:
            return True
        if bool(payload.get("created_new_job")) or bool(payload.get("deduped")):
            return True
        return False

    @staticmethod
    def _parse_payload(content: str) -> dict[str, Any] | None:
        """安全尝试将文本反序列化为 JSON 字典对象"""
        try:
            value = json.loads(content)
        except Exception:
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _stringify(exc: Exception) -> str:
        """将异常对象安全转为无头尾空白的纯文本描述"""
        return str(exc).strip() or exc.__class__.__name__

    @classmethod
    def _with_error_hint(cls, text: str) -> str:
        """为错误信息追加 LLM 反思与重规划提示词后缀"""
        if not text:
            text = "Tool execution failed"
        return text if text.endswith(cls._ERROR_HINT) else text + cls._ERROR_HINT

    @classmethod
    def _error_result(cls, error: str) -> ToolResult:
        """快捷构造标准失败 ToolResult 并自动注入引导后缀"""
        if not error.startswith("Error"):
            error = f"Error: {error}"
        return ToolResult(content=cls._with_error_hint(error), ok=False)

    @staticmethod
    def _gate_result(tool_name: str, decision: ToolGateDecision) -> ToolResult:
        """将门禁决策包装为标准的 ToolResult"""
        return ToolResult(
            content=json.dumps(
                decision.to_payload(tool_name=tool_name), ensure_ascii=False
            ),
            ok=decision.ok,
        )

    @staticmethod
    def _permission_result(
        tool_name: str, decision: ToolPermissionDecision
    ) -> ToolResult:
        """将权限拒绝决策包装为结构化拒绝响应"""
        payload = {
            "ok": False,
            "action": "permission_denied",
            "allowed": False,
            "tool": tool_name,
            "reason": decision.reason or "Permission denied",
        }
        return ToolResult(content=json.dumps(payload, ensure_ascii=False), ok=False)


def _clean_optional_str(value: Any) -> str | None:
    """清理字符串空白，空字符串返回 None"""
    text = str(value or "").strip()
    return text or None


def _json_schema_errors(schema: dict[str, Any], params: dict[str, Any]) -> list[str]:
    """在大模型参数进入业务执行前，基于 JSON Schema 进行严格的参数类型与必填校验"""
    try:
        validator_cls = validator_for(schema)
        validator_cls.check_schema(schema)
        validator = validator_cls(schema)
    except SchemaError as exc:
        return [f"tool declares an invalid JSON Schema: {exc.message}"]
    except Exception as exc:
        return [
            f"tool schema could not be loaded: {str(exc).strip() or exc.__class__.__name__}"
        ]

    errors = sorted(
        validator.iter_errors(params), key=lambda error: list(error.absolute_path)
    )
    rendered: list[str] = []
    for error in errors:
        path = ".".join(str(part) for part in error.absolute_path)
        rendered.append(f"{path}: {error.message}" if path else error.message)
    return rendered


def _call_accepts_keyword(func: Any, keyword: str) -> bool:
    """反射检查函数签名是否接受指定关键字参数或 `**kwargs` 可变参数"""
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return True
    for param in signature.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return keyword in signature.parameters


def _json_object(value: Any) -> dict[str, Any] | None:
    """确保入参为有效且可序列化的 JSON 字典"""
    if not isinstance(value, dict):
        return None
    try:
        json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return {"_unserializable": str(value)}
    return value


def _tool_category(tool: Tool | None) -> str:
    """识别工具类别 (sync_read / async_task 等)"""
    if tool is None:
        return "sync_read"
    explicit = str(getattr(tool, "tool_category", "") or "").strip()
    if explicit:
        return explicit
    return (
        "async_task"
        if getattr(tool, "execution_mode", "inline") == "durable"
        else "sync_read"
    )


def _invocation_status(tool: Tool, result: ToolResult, payload: dict[str, Any]) -> str:
    """根据执行结果与载荷状态推断最终审计状态 (failed / deduped / blocked / submitted / succeeded)"""
    if not result.ok:
        return "failed"

    action = str(payload.get("action") or "").strip().lower()
    status = str(payload.get("status") or "").strip().lower()
    signal = action or status
    if signal in {"deduped", "already_submitted_in_turn"}:
        return "deduped"
    if signal in {"deferred", "blocked", "approval_required"}:
        return "blocked"
    if signal == "noop":
        return "succeeded"
    if getattr(tool, "execution_mode", "inline") == "durable":
        if signal in {
            "submitted",
            "queued",
            "wait_external",
            "triggered",
            "accepted",
            "triggered_async",
            "external",
            "waiting_external",
        }:
            return "submitted"
        return "submitted"
    return "succeeded"


def _summary(content: str) -> str:
    """安全截断过长输出内容，防止单条审计日志撑爆数据库"""
    text = str(content or "")
    if len(text) <= 2000:
        return text
    return text[:2000] + "...[truncated]"


def _business_ref_type(tool: Tool, payload: dict[str, Any]) -> str | None:
    """提取业务对象关联类型（如 work_item, skin_diary）"""
    explicit = _optional_str(payload.get("business_ref_type"))
    if explicit:
        return explicit
    return _optional_str(getattr(tool, "business_ref_type", None))


def _business_ref_id(tool: Tool, payload: dict[str, Any]) -> str | None:
    """提取业务对象关联 ID"""
    explicit = _optional_str(payload.get("business_ref_id"))
    if explicit:
        return explicit
    field = _optional_str(getattr(tool, "business_ref_id_field", None))
    if field:
        return _optional_str(payload.get(field))
    return None


def _last_error(result: ToolResult, payload: dict[str, Any]) -> str | None:
    """提取最近一次错误信息"""
    if result.ok:
        return None
    return _optional_str(payload.get("error")) or _summary(result.content)


def _optional_str(value: Any) -> str | None:
    """安全转换为非空字符串或 None"""
    text = str(value or "").strip()
    return text or None


def _elapsed_ms(started: float) -> int:
    """计算自 started 至今的毫秒耗时"""
    ms = int((time.perf_counter() - started) * 1000)
    return max(0, ms)


def _log_inline_tool(name: str, elapsed_ms: int) -> None:
    """记录同步内联工具执行耗时指标"""
    from Mojing.runtime.telemetry import emit_inline_tool

    emit_inline_tool(name, elapsed_ms)


def _log_durable_tool(name: str, elapsed_ms: int) -> None:
    """记录持久化异步工具提交耗时指标"""
    from Mojing.runtime.telemetry import emit_durable_tool

    emit_durable_tool(name, elapsed_ms)
