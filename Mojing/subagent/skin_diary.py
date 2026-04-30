"""SkinDiarySubagent — 肌肤日记子 Agent 的业务实现。

继承 SubagentBase，实现完整的"mini 主 Agent"能力，通过 session_key 前缀隔离：

  - session_key 派生规则：skin_diary:{tenant_key}
  - 路由识别：session_key.startswith("skin_diary:")

Prompt 结构
-----------
  Stable Prefix（Anthropic cache 边界内）：
    skin_diary.md                              ← 真稳定规则，便于前缀缓存

  Dynamic（每轮）：
    USER.md + latest analysis from DB          ← 每轮注入，始终拿到最新分析

  Reminder（bubble-up，每轮）：
    子 Agent 自己的话题追踪状态                 ← topic_key = session_key，与主 Agent 隔离

完整能力
--------
  Postprocess：每轮后台更新 USER.md（基于子 Agent 对话历史，不看主 Agent）
  Cold path：话题追踪（topic_key=session_key）
  Memory recall：查 source="skin_diary" 的记忆表（独立于主 Agent）
  工具：GenerateSkinDiaryTool（刷新分析）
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
from Mojing.storage.topic_repo import TopicRepository

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.runtime.side_effects import PostTurnEffects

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
    chips: list[dict] = result.get("chips") or []
    morning: list[dict] = result.get("morning_steps") or []
    evening: list[dict] = result.get("evening_steps") or []

    lines = ["## 最新肌肤日记分析"]
    if analyzed_at:
        lines.append(f"- 生成时间：{analyzed_at}")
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
        post_turn_effects: "PostTurnEffects | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._result_repo = SkinDiaryResultRepository(db)
        self._topic_repo = topic_repo
        self._prompt = _load_prompt()
        from Mojing.config import load_compliance
        self._compliance = load_compliance()

        # 后台 Hook 单例（构造一次，多轮复用）
        # hook 用独立的 lite LLM，不与子 Agent 对话的 pro LLM 竞争 caching。
        from Mojing.agent.postprocess import PostprocessHook
        from Mojing.agent.cold_path import ColdPathHook

        self._postprocess_hook: PostrunHook = PostprocessHook(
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

        USER.md 和最新肌肤分析都通过 fetch_dynamic_sections() 每轮动态注入，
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
        from Mojing.tools.generate_skin_diary import GenerateSkinDiaryTool

        registry = ToolRegistry()
        registry.register(GenerateSkinDiaryTool(
            result_repo=self._result_repo,
        ))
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
        """每轮注入 USER.md + 最新肌肤分析（动态，与稳定前缀分离）。

        `report_id` 仅深度报告子 Agent 使用，本子 Agent 忽略；签名跟随基类
        以避免 SubagentStore 透传时 TypeError。
        """
        del report_id
        sections: list[str] = []

        user_md = await self._document_repo.get(tenant_key, "USER.md")
        if user_md and user_md.strip():
            sections.append(user_md.strip())

        latest = await self._result_repo.get_latest(tenant_key)
        if latest:
            freshness = _format_analysis_freshness(latest)
            if freshness:
                sections.append(freshness)
            sections.append(_format_analysis(latest))

        return sections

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
