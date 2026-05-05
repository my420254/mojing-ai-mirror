"""SkinDiarySubagent — 肌肤日记子 Agent 的业务实现。

继承 SubagentBase，实现完整的"mini 主 Agent"能力，通过 session_key 前缀隔离：

  - session_key 派生规则：skin_diary:{tenant_key}
  - 路由识别：session_key.startswith("skin_diary:")

Prompt 结构
-----------
  Stable Prefix（Anthropic cache 边界内）：
    skin_diary.md                              ← 真稳定规则，便于前缀缓存

  Dynamic（每轮）：
    USER.md + SKIN_DIARY_TODO.md + latest analysis from DB

  Reminder（bubble-up，每轮）：
    子 Agent 自己的话题追踪状态                 ← topic_key = session_key，与主 Agent 隔离

完整能力
--------
  Postprocess：每轮后台更新 USER.md skin / SKIN_DIARY_TODO.md / BOUNDARIES.md
  Cold path：话题追踪（topic_key=session_key）
  Memory recall：查 source="skin_diary" 的记忆表（独立于主 Agent）
  工具：GenerateSkinDiaryTool（异步生成新版肌肤日记）、
       FetchLatestImageTool（按需获取历史图片）
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, TYPE_CHECKING

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.harness.hooks import PostrunHook
from simpleclaw.subagent.base import SubagentBase
from simpleclaw.tools.registry import ToolRegistry

from Mojing.storage.database import Database
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.memory_repo import MySQLMemory
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository
from Mojing.storage.skin_profile_repo import SkinProfileRepository
from Mojing.storage.topic_repo import TopicRepository
from Mojing.subagent.skin_diary_postprocess import SKIN_DIARY_TODO_DOC
from Mojing.utils.skin_diary_time import resolve_skin_diary_generation_window

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.runtime.side_effects import PostTurnEffects
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository

_PROMPT_PATH = Path(__file__).parent / "prompt" / "skin_diary.md"

_STATE_LABEL: dict[str, str] = {
    "concern":     "⚠️ 需要关注",
    "fluctuating": "↕️ 波动中",
    "stable":      "✅ 稳定",
    "improving":   "📈 改善中",
    "excellent":   "🌟 状态极佳",
}


def _load_prompt() -> str:
    """加载子 Agent 的 stable prompt；文件缺失直接抛 FileNotFoundError。"""
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


def _format_analysis(result: dict[str, Any]) -> str:
    """将最新 nb_skin_diary_results 行格式化为可注入上下文的 Markdown 段落。"""
    state = result.get("state", "")
    summary = result.get("summary", "")
    analyzed_at = result.get("analyzed_at", "")
    diary_date = result.get("diary_date", "")
    diary_slot = result.get("diary_slot", "")
    generation_reason = result.get("generation_reason", "")
    chips: list[dict] = result.get("chips") or []
    morning: list[dict] = result.get("morning_steps") or []
    evening: list[dict] = result.get("evening_steps") or []

    lines = ["## 最新肌肤日记分析"]
    if analyzed_at:
        lines.append(f"- 生成时间：{analyzed_at}")
    if diary_date:
        slot_text = {
            "morning": "晨间",
            "evening": "晚间",
            "midday": "午间补生成",
            "manual": "手动生成",
        }.get(str(diary_slot), str(diary_slot) or "未标注")
        lines.append(f"- 归属日记：{diary_date} {slot_text}")
    if generation_reason:
        lines.append(f"- 推导生成窗口：{generation_reason}")
    label = _STATE_LABEL.get(state, state)
    lines.append(f"- 皮肤状态：{label}")
    if summary:
        lines.append(f"- 总结：{summary}")

    if chips:
        lines.append("\n### 关注点")
        for chip in chips[:5]:
            label_str = chip.get("label", "")
            is_new = chip.get("isNew", False)
            analysis = chip.get("analysis", "")
            suggestion = chip.get("suggestion", "")
            new_tag = "（新发现）" if is_new else ""
            lines.append(f"- **{label_str}**{new_tag}")
            if analysis:
                lines.append(f"  - 分析：{analysis}")
            if suggestion:
                lines.append(f"  - 建议：{suggestion}")

    def _fmt_steps(steps: list[dict], title: str) -> None:
        if not steps:
            return
        lines.append(f"\n### {title}")
        for step in steps[:4]:
            t = step.get("title", "")
            usage = step.get("usage", "")
            effect = step.get("effect", "")
            lines.append(f"{step.get('order', '')}. **{t}**：{usage} — {effect}")

    _fmt_steps(morning, "晨间护肤步骤")
    _fmt_steps(evening, "晚间护肤步骤")

    return "\n".join(lines)


def _format_analysis_history(results: list[dict[str, Any]]) -> str:
    """格式化同一业务日期下保留的历史肌肤日记索引。"""
    if not results:
        return ""

    lines = ["## 今日/业务日期已保留的肌肤日记"]
    for idx, result in enumerate(results[:10], start=1):
        diary_date = result.get("diary_date") or "未标注日期"
        diary_slot = result.get("diary_slot") or "未标注时段"
        analyzed_at = result.get("analyzed_at") or "未知时间"
        summary = result.get("summary") or "暂无摘要"
        lines.append(f"{idx}. {diary_date} {diary_slot}｜{analyzed_at}｜{summary}")
    lines.append(
        "如果用户只是要求再看/再生成今日肌肤日记，必须先把这里已有的历史日记推送给她；"
        "只有当用户看完后明确表示不满意、刷新、重新生成、再来一版时，才调用 generate_skin_diary。"
    )
    return "\n".join(lines)


def _format_analysis_freshness(result: dict[str, Any]) -> str:
    """返回最新分析的新鲜度提示，帮助模型判断是否该建议刷新。"""
    analyzed_at_raw = str(result.get("analyzed_at") or "").strip()
    if not analyzed_at_raw:
        return ""

    parsed: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(analyzed_at_raw, fmt)
            break
        except ValueError:
            continue

    if parsed is None:
        return f"最新肌肤分析生成时间：{analyzed_at_raw}。如用户明确要最新判断，可考虑刷新一次分析。"

    delta_days = (datetime.now().date() - parsed.date()).days
    if delta_days <= 0:
        return (
            f"最新肌肤分析：今天生成（{analyzed_at_raw}）。"
            "如果用户只是想解读当前结果，可以直接基于这份分析继续聊。"
        )

    freshness = "昨天生成" if delta_days == 1 else f"{delta_days}天前生成"
    return (
        f"最新肌肤分析：{freshness}（{analyzed_at_raw}）。请优先基于这份分析回答用户。"
        "如果用户希望了解最新皮肤状态、或分析结论和她现在描述明显不一致，"
        "请主动引导用户去小程序拍一张最新皮肤照，新分析完成后再继续聊。"
    )


class SkinDiarySubagent(SubagentBase):
    """肌肤日记子 Agent 的具体实现。"""

    name = "skin_diary"

    def __init__(
        self,
        db: Database,
        document_repo: DocumentRepository,
        llm: "LLMProvider",
        hook_llm: "LLMProvider",
        topic_repo: TopicRepository,
        session_repo: SessionRepository,
        llm_cache_repo: object | None = None,
        image_repo: "ImageRepository | None" = None,
        crop_endpoint_url: str = "",
        crop_timeout_s: int = 20,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        post_turn_effects: "PostTurnEffects | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._llm = llm
        self._result_repo = SkinDiaryResultRepository(db)
        self._skin_profile_repo = SkinProfileRepository(db)
        self._image_repo = image_repo
        self._crop_endpoint_url = str(crop_endpoint_url or "").strip()
        self._crop_timeout_s = max(1, int(crop_timeout_s))
        self._runtime_task_repo = runtime_task_repo
        self._topic_repo = topic_repo
        self._prompt = _load_prompt()
        from Mojing.config import load_compliance
        self._compliance = load_compliance()

        # 后台 Hook 单例（构造一次，多轮复用）
        # hook 用独立的 lite LLM，不与子 Agent 对话的 pro LLM 竞争 caching。
        from Mojing.agent.cold_path import ColdPathHook
        from Mojing.subagent.skin_diary_postprocess import SkinDiaryPostprocessHook

        self._postprocess_hook: PostrunHook = SkinDiaryPostprocessHook(
            llm=hook_llm,
            document_repo=document_repo,
        )
        self._cold_path_hook: PostrunHook = ColdPathHook(
            llm=hook_llm,
            topic_repo=topic_repo,
            cache_repo=llm_cache_repo,
            topic_key_fn=lambda ctx: ctx.session_key,   # skin_diary:{tenant_key}，与主 Agent 隔离
        )
        # Post-turn side effect 调度器（外部注入，生命周期同 subagent 实例）。
        # 若为 None，SubagentStore 会退回到进程内 fire-and-forget 模式。
        self._post_turn_effects = post_turn_effects

    # ------------------------------------------------------------------
    # SubagentBase 必须实现的接口
    # ------------------------------------------------------------------

    def session_key_for(self, tenant_key: str) -> str:
        return f"skin_diary:{tenant_key}"

    def matches(self, session_key: str) -> bool:
        return session_key.startswith("skin_diary:")

    async def make_context_builder(self, tenant_key: str) -> ContextBuilder:
        """构建稳定前缀：skin_diary.md + compliance.md（共享合规层）。

        USER.md、SKIN_DIARY_TODO.md 和最新肌肤分析都通过 fetch_dynamic_sections() 每轮动态注入，
        以避免分析刷新或文档更新后前缀缓存失效。
        """
        memory = MySQLMemory(db=self._db, tenant_key=tenant_key, source="skin_diary")
        stable = [self._prompt]
        if self._compliance:
            stable.append(self._compliance)
        return ContextBuilder(
            stable_sections=stable,
            memory=memory,
            tenant_key=tenant_key,
            cache_lane="skin_diary",
        )

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        del tenant_key
        from Mojing.tools.generate_skin_diary import GenerateSkinDiaryTool
        from Mojing.tools.fetch_latest_image import FetchLatestImageTool
        from simpleclaw.harness.lifecycle import ToolLifecycle
        from Mojing.harness.readiness import HistoricalImageReadiness, SkinDiaryGenerationReadiness
        from Mojing.harness.tool_gates import HistoricalImageGate, SkinDiaryGenerationGate

        before_tool_hooks = [
            SkinDiaryGenerationGate(SkinDiaryGenerationReadiness(
                skin_profile_repo=self._skin_profile_repo,
                skin_diary_result_repo=self._result_repo,
                runtime_task_repo=self._runtime_task_repo,
            )),
        ]
        if self._image_repo is not None:
            before_tool_hooks.append(
                HistoricalImageGate(HistoricalImageReadiness(image_repo=self._image_repo)),
            )
        registry = ToolRegistry(tool_lifecycle=ToolLifecycle(before_tool_hooks=before_tool_hooks))
        registry.register(GenerateSkinDiaryTool(
            llm=self._llm,
            document_repo=self._document_repo,
            skin_profile_repo=self._skin_profile_repo,
            result_repo=self._result_repo,
            crop_endpoint_url=self._crop_endpoint_url,
            crop_timeout_s=self._crop_timeout_s,
        ))
        if self._image_repo is not None:
            registry.register(FetchLatestImageTool(image_repo=self._image_repo))
        return registry

    # ------------------------------------------------------------------
    # SubagentBase 可选方法：完整 mini 主 Agent 能力
    # ------------------------------------------------------------------

    async def fetch_dynamic_sections(
        self,
        tenant_key: str,
        *,
        report_id: str | None = None,
    ) -> list[str]:
        """每轮注入 USER.md + SKIN_DIARY_TODO.md + 最新肌肤分析（动态，与稳定前缀分离）。

        `report_id` 仅深度报告子 Agent 使用，本子 Agent 忽略；签名跟随基类
        以避免 SubagentStore 透传时 TypeError。
        """
        del report_id
        sections: list[str] = []

        user_md = await self._document_repo.get(tenant_key, "USER.md")
        if user_md and user_md.strip():
            sections.append(user_md.strip())

        todo_md = await self._document_repo.get(tenant_key, SKIN_DIARY_TODO_DOC)
        if todo_md and todo_md.strip():
            sections.append(
                "## 用户皮肤任务（SKIN_DIARY_TODO.md）\n"
                f"{todo_md.strip()}\n\n"
                "这些是用户已确认的皮肤护理/观察/复盘任务；优先用于承接安排，不要把它当作图片检测结论。"
            )

        latest = await self._result_repo.get_latest(tenant_key)
        if latest:
            freshness = _format_analysis_freshness(latest)
            if freshness:
                sections.append(freshness)
            sections.append(_format_analysis(latest))
            history_date_raw = latest.get("diary_date")
            history_date = None
            if history_date_raw:
                try:
                    history_date = datetime.strptime(str(history_date_raw), "%Y-%m-%d").date()
                except ValueError:
                    history_date = None
            if history_date is None:
                history_date = resolve_skin_diary_generation_window().business_date
            if history_date is not None:
                history = await self._result_repo.get_results_for_business_date(
                    tenant_key,
                    history_date,
                )
                if len(history) > 1:
                    history_block = _format_analysis_history(history)
                    if history_block:
                        sections.append(history_block)

        task_notice = await self._format_generation_task_notice(tenant_key, latest)
        if task_notice:
            sections.append(task_notice)

        return sections

    async def _format_generation_task_notice(
        self,
        tenant_key: str,
        latest: dict[str, Any] | None,
    ) -> str:
        """把最新肌肤日记生成 runtime task 注入给模型。"""
        runtime_task_repo = getattr(self, "_runtime_task_repo", None)
        if runtime_task_repo is None:
            return ""
        from Mojing.runtime.task_types import MojingTaskType

        task = await runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        )
        if not task:
            return ""

        status = str(task.get("status") or "").strip()
        updated_at = task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "未知时间"
        latest_time = ""
        if latest:
            latest_time = str(latest.get("create_time") or latest.get("analyzed_at") or "").strip()

        lines = [
            "## 肌肤日记生成任务状态",
            f"- 最近任务状态：{status or 'unknown'}",
            f"- 最近更新时间：{updated_at}",
        ]
        if latest_time:
            lines.append(f"- 当前注入的最新肌肤日记时间：{latest_time}")

        if status in {"queued", "running", "triggered"}:
            lines.append(
                "- 说明：新版肌肤日记仍在生成中。不要声称已经生成完成；可以告诉用户正在处理，先继续聊当前关注。"
            )
        elif status == "succeeded":
            lines.append(
                "- 说明：最近一次新版肌肤日记生成已完成，系统已向前端发送 skin_diary_generated 事件。"
                "前端可能会等当前输出结束后再展示卡片；不要断言用户已经看到卡片。"
            )
        elif status == "noop":
            lines.append(
                "- 说明：最近一次生成任务没有产生新版日记，常见原因是没有可用的最新皮肤画像。"
                "如果用户想看最新状态，请引导她先去小程序拍照。"
            )
        elif status == "failed":
            err = str(task.get("last_error") or "").strip()
            if err:
                lines.append(f"- 失败原因：{err[:200]}")
            lines.append("- 说明：最近一次生成失败。不要假装已生成；可以温和说明稍后重试或先基于现有日记沟通。")
        return "\n".join(lines)

    async def fetch_reminder(self, tenant_key: str) -> str | None:
        """返回子 Agent 自己的话题追踪 reminder，与主 Agent 状态完全隔离。"""
        from Mojing.agent.cold_path import build_reminder
        session_key = self.session_key_for(tenant_key)
        state = await self._topic_repo.get(session_key)
        if not state:
            return None
        return build_reminder(state) or None

    def make_postprocess_hook(self) -> PostrunHook:
        """返回子 Agent 专用的 Postprocess Hook（单例）。"""
        return self._postprocess_hook

    def make_cold_path_hook(self) -> PostrunHook:
        """返回子 Agent 专用的 ColdPath Hook（单例）。"""
        return self._cold_path_hook

    def make_post_turn_effects(self) -> "PostTurnEffects | None":
        """返回子 Agent 专用的 PostTurnEffects（由 server.py 注入）。"""
        return self._post_turn_effects
