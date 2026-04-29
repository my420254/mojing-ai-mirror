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
  工具：GenerateSkinDiaryTool（刷新分析）、RecordSkinConcernTool（当前关注）
"""

from __future__ import annotations

import json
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
from Mojing.storage.skin_diary_concern_repo import SkinDiaryConcernRepository
from Mojing.storage.skin_diary_dispute_repo import SkinDiaryDisputeRepository
from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository
from Mojing.storage.topic_repo import TopicRepository
from Mojing.utils.skin_diary_time import resolve_skin_diary_generation_window

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.harness.hooks import TurnContext
    from simpleclaw.runtime.side_effects import PostTurnEffects
    from Mojing.storage.image_repo import ImageRepository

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


def _format_current_concerns(concerns: list[dict[str, Any]]) -> str:
    """将用户主诉/复核确认的当前关注注入动态上下文。"""
    if not concerns:
        return ""

    lines = [
        "## 肌肤日记当前关注（含用户主诉关注）",
        "以下关注用于承接检测异议、护理步骤和观察提醒；其中 source=user_claim 的项目不等同于图片检测结论。",
    ]
    for item in concerns[:5]:
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        source = str(item.get("source") or "user_claim")
        status = str(item.get("status") or "pending_confirmation")
        source_label = "用户主诉关注" if source == "user_claim" else "图片复核关注"
        if source == "mixed":
            source_label = "用户反馈 + 图片复核关注"
        meta = []
        if item.get("body_part"):
            meta.append(f"部位：{item['body_part']}")
        if item.get("issue_type"):
            meta.append(f"类型：{item['issue_type']}")
        if item.get("sensation"):
            meta.append(f"感受：{item['sensation']}")
        lines.append(f"- **{label}**（{source_label}，状态：{status}）")
        if meta:
            lines.append(f"  - {'；'.join(meta)}")
        if item.get("note"):
            lines.append(f"  - 备注：{item['note']}")
    return "\n".join(lines)


_DISPUTE_REVIEW_KEYWORDS = (
    "检测不准", "没检测到", "没有检测到", "检测错", "结果不对", "不满意检测",
    "不准", "漏检", "误检", "复核", "原图",
    "我明明有", "你们没看出来", "没看出来", "还是不对", "还是没检测",
)
_BROAD_REVIEW_KEYWORDS = ("重新看", "再看", "重看")
_REVIEW_CONTEXT_KEYWORDS = (
    "照片", "图片", "自拍", "图", "检测", "结果", "问题", "痘", "闭口",
    "泛红", "黑头", "起皮", "下巴", "脸颊", "额头", "鼻翼", "太阳穴",
)
_ISSUE_TYPE_KEYWORDS = ("闭口", "痘痘", "痘", "泛红", "黑头", "起皮", "干燥", "敏感", "红肿")
_BODY_PART_KEYWORDS = ("下巴", "脸颊", "额头", "鼻翼", "鼻子", "唇周", "下颌线", "太阳穴", "T区", "眼下")
_REFUSAL_KEYWORDS = ("你自己看", "不想说", "别问", "不知道", "懒得说", "不用问")
_CONFIRM_EXACT_MESSAGES = (
    "满意", "满意了", "准确", "准确了", "可以", "可以的", "可以了",
    "确认", "确认了", "对", "对的", "是", "是的", "没问题", "就这样",
    "好的", "好", "行", "行了",
)
_STRONG_CONFIRM_KEYWORDS = (
    "确认", "准确", "满意", "没问题", "就这样", "按这个", "按它",
    "这版可以", "这个可以", "这版可以了", "这个可以了", "这样可以", "这样可以了",
)
_CONFIRM_BLOCKING_CONTEXT = ("不", "不要", "别", "不是", "不对", "还是", "再看", "重新看", "复核", "原图", "吗", "？", "?")
_RETAKE_WORDS = ("重拍", "补拍", "新照片", "新图", "重新拍", "再拍")


def _looks_like_detection_dispute_or_review(message: str) -> bool:
    text = str(message or "").strip()
    if not text:
        return False
    if any(keyword in text for keyword in _DISPUTE_REVIEW_KEYWORDS):
        return True
    return (
        any(keyword in text for keyword in _BROAD_REVIEW_KEYWORDS)
        and any(keyword in text for keyword in _REVIEW_CONTEXT_KEYWORDS)
    )


def _extract_dispute_issue(message: str) -> tuple[str, str, str]:
    text = str(message or "")
    issue_type = next((kw for kw in _ISSUE_TYPE_KEYWORDS if kw in text), "")
    body_part = next((kw for kw in _BODY_PART_KEYWORDS if kw in text), "")
    label = "".join([body_part, issue_type]) or issue_type or body_part or "检测异议"
    return label, issue_type, body_part


def _has_refused_dispute_questions(message: str) -> bool:
    text = str(message or "")
    return any(keyword in text for keyword in _REFUSAL_KEYWORDS)


def _has_confirmed_concern(message: str) -> bool:
    text = "".join(str(message or "").split())
    if not text:
        return False
    if any(keyword in text for keyword in _CONFIRM_BLOCKING_CONTEXT):
        return False
    if text in _CONFIRM_EXACT_MESSAGES:
        return True
    return any(keyword in text for keyword in _STRONG_CONFIRM_KEYWORDS)


def _mentions_retake(message: str) -> bool:
    text = str(message or "")
    return any(keyword in text for keyword in _RETAKE_WORDS)


def _format_dispute_state(state: dict[str, Any]) -> str:
    asked = max(0, min(int(state.get("asked_count") or 0), 3))
    return (
        "【系统内部状态 · 检测异议代码侧进度】\n"
        f"issue={state.get('issue') or '检测异议'}; "
        f"asked={asked}/3; "
        f"refused={str(bool(state.get('refused'))).lower()}; "
        f"retake_invited={str(bool(state.get('retake_invited'))).lower()}; "
        f"retake_received={str(bool(state.get('retake_received'))).lower()}; "
        f"stage={state.get('stage') or 'questioning'}; "
        f"concern_confirmed={str(bool(state.get('concern_confirmed'))).lower()}\n"
        "这是代码侧事实进度，优先级高于自由对话推断。asked>=2 时停止追问并复核；"
        "retake_invited=true 后禁止再次邀请重拍；retake_received=true 后禁止继续追问，直接复核或兜底；"
        "stage=fallback/concern_confirmation/closed 时只承接当前关注确认和护理步骤，不回到追问或重拍。"
    )


def _derive_dispute_patch(
    state: dict[str, Any],
    *,
    user_message: str,
    assistant_reply: str,
    media: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """根据本轮真实用户输入/助手回复推导状态补丁；bool 表示是否关闭。"""
    text = str(user_message or "")
    reply = str(assistant_reply or "")
    stage = str(state.get("stage") or "questioning")
    patch: dict[str, Any] = {
        "last_user_message": text,
        "last_assistant_reply": reply,
    }
    close = False

    if media and (state.get("retake_invited") or _mentions_retake(text)):
        patch.update({"retake_received": True, "stage": "retake_review"})
        stage = "retake_review"

    if _has_refused_dispute_questions(text):
        patch.update({"refused": True, "stage": "current_review"})
        stage = "current_review"

    if any(word in reply for word in ("重新拍", "重拍", "补拍", "再拍一张", "拍照指引", "标准拍照")):
        patch.update({"retake_invited": True, "stage": "retake_invited"})
        stage = "retake_invited"

    if any(word in reply for word in ("检测局限", "没有足够把握", "用户主诉关注", "不作为本次图片检测结论")):
        patch.update({"stage": "concern_confirmation"})
        stage = "concern_confirmation"

    if any(word in reply for word in ("record_skin_concern", "加入当前关注", "当前关注")):
        patch["concern_recorded"] = True

    asks_question = ("？" in reply or "?" in reply) and any(
        word in reply for word in ("部位", "哪里", "什么问题", "类型", "感受", "痒", "刺痛", "发烫", "紧绷")
    )
    if asks_question and stage == "questioning" and not state.get("retake_invited"):
        patch["asked_count"] = min(int(state.get("asked_count") or 0) + 1, 3)

    if stage in {"confirmation", "concern_confirmation", "fallback"} and _has_confirmed_concern(text):
        patch["concern_confirmed"] = True
        close = True

    return patch, close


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
        image_repo: "ImageRepository | None" = None,
        post_turn_effects: "PostTurnEffects | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._result_repo = SkinDiaryResultRepository(db)
        self._concern_repo = SkinDiaryConcernRepository(db)
        self._dispute_repo = SkinDiaryDisputeRepository(db)
        self._image_repo = image_repo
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
        )

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        from Mojing.tools.generate_skin_diary import GenerateSkinDiaryTool
        from Mojing.tools.record_skin_concern import RecordSkinConcernTool

        registry = ToolRegistry()
        registry.register(GenerateSkinDiaryTool(
            result_repo=self._result_repo,
        ))
        registry.register(RecordSkinConcernTool(
            concern_repo=self._concern_repo,
        ))
        return registry

    # ------------------------------------------------------------------
    # SubagentBase 可选方法：完整 mini 主 Agent 能力
    # ------------------------------------------------------------------

    async def fetch_dynamic_sections(self, tenant_key: str) -> list[str]:
        """每轮注入 USER.md + 最新肌肤分析（动态，与稳定前缀分离）。"""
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

        concerns = await self._concern_repo.list_active(tenant_key, limit=5)
        current_concerns = _format_current_concerns(concerns)
        if current_concerns:
            sections.append(current_concerns)

        return sections

    async def fetch_turn_dynamic_sections(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
    ) -> list[str]:
        sections = await self.fetch_dynamic_sections(tenant_key)
        session_key = self.session_key_for(tenant_key)
        dispute_state = await self._ensure_dispute_state_for_turn(
            tenant_key,
            session_key,
            message=message,
            media=list(media or []),
        )
        if dispute_state:
            sections.append(_format_dispute_state(dispute_state))

        if media or not (dispute_state or _looks_like_detection_dispute_or_review(message)):
            return sections
        if self._image_repo is None:
            return sections

        latest_image = await self._image_repo.get_latest(tenant_key)
        if latest_image:
            sections.append(
                "【系统内部状态 · 历史图片复核】\n"
                "用户本轮没有重新上传图片；为了处理检测异议，系统已把最近一张已上传皮肤照附到本轮多模态输入。\n"
                "请把这张图当作原图/历史图复核，不要当作用户完成了重拍；只有本轮真实上传图片时才视为重拍/补拍。"
            )
        else:
            sections.append(
                "【系统内部状态 · 历史图片复核】\n"
                "当前没有可附带的历史皮肤照片。若需要图片复核，请诚实说明看不到原图；不要假装已经完成看图复核。"
            )
        return sections

    async def prepare_turn_media(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
    ) -> list[str]:
        refs = list(media or [])
        if refs or self._image_repo is None:
            return refs
        has_active_dispute = await self._dispute_repo.get_active(tenant_key, self.session_key_for(tenant_key))
        if not has_active_dispute and not _looks_like_detection_dispute_or_review(message):
            return refs
        latest_image = await self._image_repo.get_latest(tenant_key)
        return [latest_image] if latest_image else refs

    async def _ensure_dispute_state_for_turn(
        self,
        tenant_key: str,
        session_key: str,
        *,
        message: str,
        media: list[str],
    ) -> dict[str, Any] | None:
        state = await self._dispute_repo.get_active(tenant_key, session_key)
        if state is None:
            if not _looks_like_detection_dispute_or_review(message):
                return None
            issue, issue_type, body_part = _extract_dispute_issue(message)
            stage = "current_review" if issue != "检测异议" or _has_refused_dispute_questions(message) else "questioning"
            state = await self._dispute_repo.ensure_active(
                tenant_key,
                session_key,
                issue=issue,
                issue_type=issue_type,
                body_part=body_part,
                stage=stage,
                last_user_message=message,
            )

        patch: dict[str, Any] = {"last_user_message": message}
        if media and (state.get("retake_invited") or _mentions_retake(message)):
            patch.update({"retake_received": True, "stage": "retake_review"})
        if _has_refused_dispute_questions(message):
            patch.update({"refused": True, "stage": "current_review"})
        if len(patch) > 1:
            state = await self._dispute_repo.update_active(tenant_key, session_key, **patch) or state
        return state

    async def on_turn_completed(self, ctx: "TurnContext") -> None:
        state = await self._dispute_repo.get_active(ctx.tenant_key, ctx.session_key)
        if state is None:
            if not _looks_like_detection_dispute_or_review(ctx.user_message):
                return
            issue, issue_type, body_part = _extract_dispute_issue(ctx.user_message)
            stage = "current_review" if issue != "检测异议" else "questioning"
            state = await self._dispute_repo.ensure_active(
                ctx.tenant_key,
                ctx.session_key,
                issue=issue,
                issue_type=issue_type,
                body_part=body_part,
                stage=stage,
                last_user_message=ctx.user_message,
            )

        patch, close = _derive_dispute_patch(
            state,
            user_message=ctx.user_message,
            assistant_reply=ctx.assistant_reply,
            media=list(ctx.media or []),
        )
        if close:
            await self._dispute_repo.close_active(
                ctx.tenant_key,
                ctx.session_key,
                concern_confirmed=bool(patch.get("concern_confirmed")),
                last_user_message=ctx.user_message,
                last_assistant_reply=ctx.assistant_reply,
            )
        else:
            await self._dispute_repo.update_active(ctx.tenant_key, ctx.session_key, **patch)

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
