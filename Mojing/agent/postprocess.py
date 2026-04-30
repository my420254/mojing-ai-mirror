"""PostprocessHook — 每轮主对话结束后在后台运行的档案归档 Agent。

每轮用户对话结束后，该 Hook 将：
  1. 从数据库获取该租户当前的 USER.md / SOUL.md
  2. 构建一个包含本轮对话摘要及当前文档状态的提示词
  3. 运行一个小型 ReactLoop（最多 3 次迭代），搭载 UpdateDocTool
  4. LLM 判断本轮是否产生了值得归档的稳定信息，最多调用一次 update_doc，
     然后回复 "done."

该 Hook 采用触发即忘模式——所有异常均被捕获并记录日志。
"""

from __future__ import annotations

import json
from pathlib import Path

from loguru import logger

from simpleclaw.core.events import ErrorEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.harness.hooks import PostrunHook, TurnContext
from simpleclaw.llm.base import LLMProvider
from simpleclaw.runtime.task_protocol import TaskExecutionResult
from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.registry import ToolRegistry

from Mojing.storage.document_repo import DocumentRepository

_POSTPROCESS_PROMPT_PATH = Path(__file__).parent.parent / "workspace" / "postprocess.md"

_USER_MD_TEMPLATE_PATH  = Path(__file__).parent.parent / "workspace" / "USER.md.skeleton"
_ALLOWED_DOCS = {"USER.md", "BOUNDARIES.md"}


class _UpdateDocTool(Tool):
    name = "update_doc"
    description = (
        "Create or fully update a user document. Allowed docs: "
        "USER.md (long-term profile), BOUNDARIES.md (rejection list / 红线). "
        "Provide the complete updated content — the old content is replaced entirely."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_key": {
                "type": "string",
                "enum": sorted(_ALLOWED_DOCS),
                "description": "Which document to update.",
            },
            "content": {
                "type": "string",
                "description": "Full document content to write.",
            },
        },
        "required": ["doc_key", "content"],
    }

    def __init__(self, tenant_key: str, document_repo: DocumentRepository) -> None:
        self._tenant_key = tenant_key
        self._doc_repo = document_repo
        self.changed_docs: list[str] = []

    async def execute(self, *, doc_key: str, content: str) -> ToolResult:
        if doc_key not in _ALLOWED_DOCS:
            return ToolResult(content=f"Error: doc_key must be one of {sorted(_ALLOWED_DOCS)}", ok=False)
        existing = await self._doc_repo.get(self._tenant_key, doc_key)
        if (existing or "") == content:
            return ToolResult(content=f"noop: {doc_key} unchanged")
        await self._doc_repo.set(self._tenant_key, doc_key, content)
        if doc_key not in self.changed_docs:
            self.changed_docs.append(doc_key)
        return ToolResult(content=f"ok: {doc_key} updated")
_SEP = "\n\n---\n\n"


def _load_postprocess_prompt() -> str:
    if _POSTPROCESS_PROMPT_PATH.exists():
        return _POSTPROCESS_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return "你是后台档案维护员。根据本轮对话决定是否更新用户档案，完成后回 done."


def _load_user_md_template() -> str:
    if _USER_MD_TEMPLATE_PATH.exists():
        return _USER_MD_TEMPLATE_PATH.read_text(encoding="utf-8").strip()
    return ""


def _render_input(
    *,
    user_message: str,
    assistant_reply: str,
    user_md: str,
    postprocess_hints: list[dict] | None = None,
) -> str:
    """构造 user message：只含本轮动态数据（对话 + 当前 USER.md）。

    USER.md 格式模板已合并进 system prompt（稳定不变，享 prefix cache），
    不在这里重复。
    """
    parts = [
        f"## 本轮对话\n\n用户：{user_message}\n\n魔镜：{assistant_reply}",
    ]
    if postprocess_hints:
        parts.append(
            "## 工具结构化归档提示\n\n"
            "以下 JSON 来自工具返回的 postprocess_hint，优先按其中的 target_doc / operation / instructions 更新文档；"
            "不要把它输出给用户。\n\n"
            f"```json\n{json.dumps(postprocess_hints, ensure_ascii=False, indent=2)}\n```"
        )
    if user_md:
        parts.append(f"## 当前 USER.md（此用户现有内容）\n\n{user_md}")
    else:
        parts.append("## 当前 USER.md（此用户现有内容）\n\n（暂无，首次写入）")
    return _SEP.join(parts)


def _build_system_prompt(postprocess_prompt: str, user_md_template: str) -> str:
    """合并 postprocess.md + USER.md 格式模板为 system prompt（稳定，进 prefix cache）。"""
    return f"{postprocess_prompt}{_SEP}## USER.md 格式模板\n\n{user_md_template}"


class PostprocessHook(PostrunHook):
    """在每轮主 Agent 对话结束后运行后处理归档 Agent。"""

    def __init__(self, llm: LLMProvider, document_repo: DocumentRepository) -> None:
        self._llm = llm
        self._doc_repo = document_repo
        # 系统提示 = postprocess.md 规则 + USER.md 格式骨架（都稳定不变）
        # → 整体进 prefix cache，每轮 LLM 调用都能复用，省 prefill
        self._system_prompt = _build_system_prompt(
            _load_postprocess_prompt(),
            _load_user_md_template(),
        )

    async def on_turn_end(self, ctx: TurnContext) -> TaskExecutionResult:
        try:
            return await self._run(ctx)
        except Exception as exc:
            logger.warning(
                "postprocess 执行失败 tenant={} session={}：{}",
                ctx.tenant_key, ctx.session_key, exc,
            )
            return TaskExecutionResult.failed(
                f"postprocess failed: {exc}",
                summary="postprocess execution failed",
            )

    async def _run(self, ctx: TurnContext) -> TaskExecutionResult:
        # 获取该租户当前的 USER.md（可能为空，新用户首次写入）
        user_md = await self._doc_repo.get(ctx.tenant_key, "USER.md")

        input_text = _render_input(
            user_message=ctx.user_message,
            assistant_reply=ctx.assistant_reply,
            user_md=user_md or "",
            postprocess_hints=list(ctx.postprocess_hints or []),
        )

        # 为该租户构建一个全新的 ToolRegistry，注册 UpdateDocTool
        registry = ToolRegistry()
        update_tool = _UpdateDocTool(ctx.tenant_key, self._doc_repo)
        registry.register(update_tool)

        loop = ReactLoop(
            llm=self._llm,
            tool_registry=registry,
            system_prompt=self._system_prompt,
            max_iterations=3,
        )

        error_message: str | None = None
        # 消费循环事件——仅关注副作用（文档写入）
        async for event in loop.run(input_text):
            if isinstance(event, ErrorEvent):
                error_message = event.message

        if error_message:
            return TaskExecutionResult.failed(
                error_message,
                summary="postprocess react loop returned error",
            )

        logger.debug(
            "postprocess 完成 tenant={} session={}",
            ctx.tenant_key, ctx.session_key,
        )
        if update_tool.changed_docs:
            return TaskExecutionResult.succeeded(
                summary=f"updated {', '.join(update_tool.changed_docs)}",
                details={"changed_docs": list(update_tool.changed_docs)},
            )
        return TaskExecutionResult.noop(
            summary="postprocess completed with no document changes",
            details={"changed_docs": []},
        )
