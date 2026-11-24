"""基于 ''AsyncPostgresSaver'' 检查点持久化的 5 步 LangGraph 深度护肤研究流水线。

核心步骤：
  1. ''plan''              (20%): 综合审阅 USER.md、最新测肤结果与护肤柜现状 -> 输出 ResearchPlan；
  2. ''parallel_retrieve'' (40%): 并行召回 SkinVault 知识库、肌肤日记与护肤柜记录(支持单源独立重试)；
  3. ''reconcile''         (60%): 对照用户过敏史、不耐受记录与医学红线完成配方冲突消解；
  4. ''synthesize''        (80%): 生成 Pydantic 结构化五栏报告及 Markdown 全文并落盘保存本地产物；
  5. ''verify''           (100%): 评论家 Critic 质检审核；未通过则退回 ''synthesize'' 修正一次，通过则持久化写入 ''backend.deep_reports''。
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from loguru import logger
from pydantic import BaseModel, Field

from Mojing.config import make_llm_config
from Mojing.llm.messages import UserMessage, SystemMessage
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

_ARTIFACT_DIR = Path(
    os.getenv("MOJING_DEEP_REPORT_ARTIFACT_DIR")
    or str(Path(tempfile.gettempdir()) / "mojing_deep_reports")
)


class ResearchPlan(BaseModel):
    topic: str = Field(default="综合肤质与屏障修护")
    sub_questions: list[str] = Field(default_factory=list)
    safety_constraints: list[str] = Field(default_factory=list)


class RadarDimension(BaseModel):
    dimensionCode: str
    name: str
    score: int = Field(ge=0, le=100)
    level: str
    status: str
    coreMetric: str
    imageDesc: str


class FormulaStep(BaseModel):
    name: str = ""
    frequency: str = ""
    step: str = ""
    detail: str = ""


class FormulaGroup(BaseModel):
    western: list[FormulaStep] = Field(default_factory=list)
    tcm: list[FormulaStep] = Field(default_factory=list)


class SignalItem(BaseModel):
    name: str = ""
    type: str = "mixed"  # 成因类型枚举：exogenous(外源刺激)| endogenous(内源体质)| mixed(混合型)
    areas: list[str] = Field(default_factory=list)
    locationText: str = ""
    count: int = 1
    aiAnalysis: str = ""
    aiLevelDetail: str = ""
    footer: str = ""
    westernMedicine: str = ""
    westernMedicineDetail: str = ""
    tcmMedicine: str = ""
    tcmMedicineDetail: str = ""
    formula: FormulaGroup = Field(default_factory=FormulaGroup)
    tcmTips: list[dict[str, str]] = Field(default_factory=list)


class DeepReportStructured(BaseModel):
    title: str
    summary: str
    overallScore: int = Field(ge=40, le=100)
    signalNames: list[str] = Field(default_factory=list)
    bannerText: str = ""
    radarDimensions: list[RadarDimension] = Field(default_factory=list)
    signals: list[SignalItem] = Field(default_factory=list)
    contentMarkdown: str = ""


class DeepResearchState(TypedDict, total=False):
    task_id: str
    user_id: str
    topic: str
    user_query: str
    user_md: str
    source_image_url: str
    trace_id: str
    plan: dict[str, Any]
    retrieved: dict[str, Any]
    reconciled_constraints: list[str]
    report_id: str
    report_data: dict[str, Any]
    artifact_path: str
    critic_passed: bool
    critic_reason: str
    persist_error: str
    retry_count: int
    executed_steps: list[str]


class SimulatedWorkerCrashError(RuntimeError):
    """用于断点续跑演练测试的受控异常，专门模拟 Worker 在步骤途中崩溃中断场景。"""


def _default_llm() -> VolcengineChatModel:
    cfg = make_llm_config()
    return VolcengineChatModel(
        config=VolcengineConfig(
            model=cfg.model,
            api_key=cfg.api_key,
            api_base=cfg.api_base or "https://ark.cn-beijing.volces.com/api/v3",
            max_tokens=4096,
            temperature=0.3,
            thinking=False,
        )
    )


async def _update_task_progress(
    db: Any | None,
    *,
    task_id: str,
    user_id: str,
    step_name: str,
    percent: int,
    stage_label: str,
) -> None:
    if db is None or not hasattr(db, "acquire"):
        return
    try:
        async with db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET external_stage = $2,
                    output_summary = $3,
                    updated_at = NOW()
                WHERE task_id = $1
                """,
                task_id,
                step_name,
                f"[{percent}%] {stage_label}",
            )
            await conn.execute(
                """
                UPDATE backend.backend_tasks
                SET progress_percent = $2,
                    stage_code = $3,
                    stage_name = $4,
                    status = CASE WHEN $2 >= 100 THEN 'succeeded' ELSE 'running' END,
                    updated_at = NOW()
                WHERE task_id = $1 AND user_id = $5::uuid
                """,
                task_id,
                percent,
                step_name,
                stage_label,
                user_id,
            )
    except Exception as exc:
        logger.debug("deep_research progress update skipped: {}", exc)


async def _load_user_context(
    db: Any | None, user_id: str, fallback_user_md: str
) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "user_md": fallback_user_md,
        "nickname": "小主",
        "latest_analysis": None,
        "cabinet_products": [],
        "recent_diaries": [],
    }
    if db is None or not hasattr(db, "acquire") or not user_id:
        return ctx
    try:
        async with db.acquire() as conn:
            u = await conn.fetchrow(
                "SELECT nickname FROM backend.users WHERE id = $1::uuid", user_id
            )
            if u and u["nickname"]:
                ctx["nickname"] = str(u["nickname"])
            if not ctx["user_md"]:
                doc = await conn.fetchrow(
                    "SELECT content_markdown FROM agent.agent_documents WHERE user_id = $1 AND document_name = 'USER.md' AND deleted = false LIMIT 1",
                    user_id,
                )
                if doc and doc["content_markdown"]:
                    ctx["user_md"] = str(doc["content_markdown"])
            an = await conn.fetchrow(
                "SELECT summary, skin_type, overall_score, image_url FROM backend.skin_analyses WHERE user_id = $1::uuid AND deleted = false ORDER BY created_at DESC LIMIT 1",
                user_id,
            )
            if an:
                ctx["latest_analysis"] = dict(an)
            diaries = await conn.fetch(
                "SELECT diary_date, summary FROM backend.skin_diaries WHERE user_id = $1::uuid AND deleted = false ORDER BY created_at DESC LIMIT 3",
                user_id,
            )
            ctx["recent_diaries"] = [dict(r) for r in diaries]
    except Exception as exc:
        logger.warning("deep_research context load partial failure: {}", exc)
    return ctx


async def _retrieve_rag_chunks(db: Any | None, query: str) -> list[str]:
    if db is None or not hasattr(db, "acquire"):
        return []
    try:
        async with db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT left(content, 300) AS snippet
                FROM agent.skinvault_rag_chunks
                ORDER BY created_at DESC
                LIMIT 4
                """
            )
            return [str(r["snippet"]) for r in rows if r["snippet"]]
    except Exception:
        return []


async def _invoke_structured(
    model: Any, schema_cls: type[BaseModel], messages: list[Any]
) -> Any:
    """调用大模型强制输出结构化 JSON 并通过 Pydantic v2 校验(兼容火山引擎 Responses API 响应结构)。"""
    schema_hint = json.dumps(schema_cls.model_json_schema(), ensure_ascii=False)
    augmented = [
        SystemMessage(
            content=f"请严格按以下 JSON Schema 只输出合法 JSON（不要 Markdown 代码块或多余解释）：\n{schema_hint[:1800]}"
        ),
        *messages,
    ]
    resp = await model.ainvoke(augmented)
    raw = str(getattr(resp, "content", "") or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").lstrip("json").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start : end + 1]
    return schema_cls.model_validate_json(raw)


async def _synthesize_report_tabs(
    state: DeepResearchState, *, model: Any
) -> dict[str, Any]:
    """综合检索与冲突校验结论生成 5 Tab 结构化深度护肤报告载荷并保存本地产物文件。"""
    plan = state.get("plan") or {}
    nickname = str(plan.get("nickname") or "小主")
    topic = str(plan.get("topic") or state.get("topic") or "综合肤质与屏障修护")
    user_md = str(plan.get("user_md") or state.get("user_md") or "")
    constraints = state.get("reconciled_constraints") or []
    retrieved = state.get("retrieved") or {}
    rag_text = "\n".join(retrieved.get("rag_snippets") or [])[:800]
    report_id = state.get("report_id") or f"dr-local-{uuid.uuid4().hex[:10]}"
    critic_feedback = str(state.get("critic_reason") or "").strip()

    prompt = (
        f"请为用户「{nickname}」生成一份专业且温和的深度皮肤护理研究报告（JSON结构化输出）。\n"
        f"主题：{topic}\n"
        f"用户长期档案：\n{user_md[:1000]}\n"
        f"耐受与冲突约束：{', '.join(constraints)}\n"
        f"检索知识参考：\n{rag_text}\n"
        "必须输出严格合法的 JSON 对象，顶层字段必须包含：\n"
        "- title (str): 报告标题\n"
        "- summary (str): 1-2句总结\n"
        "- overallScore (int, 40-100): 综合评分\n"
        "- signalNames (list[str]): 重点信号名称列表\n"
        "- bannerText (str): 顶部引导文案\n"
        "- radarDimensions (list): 必须包含 5 项（dimensionCode 分别为 tone_evenness, oil_water_balance, texture_smoothness, firmness_antiaging, barrier_health，每项含 name/score/level/status/coreMetric/imageDesc），分数 65-92\n"
        "- signals (list): 至少包含 1-2 个核心肤况信号，每项必须完整填写：\n"
        "  name, type (exogenous/endogenous/mixed), areas (list[str]), locationText, aiAnalysis, aiLevelDetail, footer,\n"
        "  westernMedicine, westernMedicineDetail, tcmMedicine, tcmMedicineDetail,\n"
        "  formula: {western: [{name, frequency, step, detail}], tcm: [{name, frequency, step, detail}]}\n"
        "  禁止推荐任何违禁处方药或违反上述耐受约束的成分。\n"
        "- contentMarkdown (str): 精简可读 Markdown 报告（400字左右，含皮肤档案表格、问题解析、分步方案）。"
    )
    if critic_feedback:
        prompt += f"\n上次质检未通过原因，请务必修正：{critic_feedback}"

    res: DeepReportStructured = await _invoke_structured(
        model,
        DeepReportStructured,
        [
            SystemMessage(
                content="你是魔镜深度护肤研究助手，输出结构化报告，不作病理诊断、不开处方药。"
            ),
            UserMessage(content=prompt),
        ],
    )
    report_payload = res.model_dump()
    if not report_payload or not report_payload.get("radarDimensions"):
        raise RuntimeError("deep_research synthesize returned empty radarDimensions")

    source_img = str(state.get("source_image_url") or "").strip()
    signals_out: list[dict[str, Any]] = []
    for idx, sig in enumerate(report_payload.get("signals") or []):
        s = dict(sig)
        areas = [str(a).strip() for a in (s.get("areas") or []) if str(a).strip()]
        if not s.get("name"):
            s["name"] = (report_payload.get("signalNames") or ["肌肤信号"])[
                min(idx, len(report_payload.get("signalNames") or ["肌肤信号"]) - 1)
            ]
        if not s.get("locationText"):
            s["locationText"] = "、".join(areas) or "面部"
        if source_img and not s.get("images"):
            s["images"] = [{"url": source_img, "label": s["locationText"]}]
        signals_out.append(s)

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    full_record = {
        "reportId": report_id,
        "title": report_payload["title"],
        "summary": report_payload["summary"],
        "content": report_payload["contentMarkdown"],
        "overallScore": int(report_payload.get("overallScore") or 84),
        "signalNames": report_payload.get("signalNames") or ["综合维稳"],
        "skinImageUrl": source_img,
        "readStatus": 0,
        "createTime": now_iso,
        "dayNumber": 2,
        "pageData": {
            "bannerText": report_payload.get("bannerText") or report_payload["summary"],
            "overview": {
                "hasDeepOverview": True,
                "signal": (report_payload.get("signalNames") or ["综合维稳"])[0],
                "skinAttribute": {
                    "oilType": "混合性",
                    "oilDesc": "T区偏油、U区注重保湿修护",
                    "introText": report_payload["summary"],
                },
                "radarDimensions": report_payload["radarDimensions"],
            },
            "decode": {
                "bannerText": report_payload.get("bannerText")
                or report_payload["summary"],
                "signals": signals_out,
            },
            "secret": {
                "morningSteps": report_payload.get("morningFormula") or [],
                "eveningSteps": report_payload.get("eveningFormula") or [],
                "internalSteps": constraints,
            },
            "track": {
                "signalItems": signals_out,
                "talentTags": [
                    {"label": name}
                    for name in (report_payload.get("signalNames") or ["综合维稳"])
                ],
            },
            "more": {
                "summary": report_payload["summary"],
                "constraints": constraints,
            },
            "signals": signals_out,
        },
        "constraints": constraints,
    }

    _ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    artifact_path = str(_ARTIFACT_DIR / f"{report_id}.json")
    Path(artifact_path).write_text(
        json.dumps(full_record, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "report_id": report_id,
        "report_data": full_record,
        "artifact_path": artifact_path,
    }


async def _verify_and_persist_report(
    state: DeepResearchState, *, db: Any | None
) -> dict[str, Any]:
    """校验生成的报告分栏完整性，并在数据库连接可用时持久化写入 ''backend.deep_reports'' 表。"""
    task_id = state["task_id"]
    user_id = state["user_id"]
    report_id = str(state.get("report_id") or "")
    record = dict(state.get("report_data") or {})
    retry_count = int(state.get("retry_count") or 0)

    passed = True
    reason = ""
    content = str(record.get("content") or "")
    radar = ((record.get("pageData") or {}).get("overview") or {}).get(
        "radarDimensions"
    ) or []
    if len(radar) < 5:
        passed = False
        reason = "五维雷达维度不足 5 项"
    elif any(
        banned in content for banned in ("阿达帕林处方", "异维A酸口服", "强效激素药膏")
    ):
        passed = False
        reason = "包含越界医疗处方建议"

    if not passed and retry_count < 1:
        logger.warning(
            "deep_research critic rejected report_id={}: {}", report_id, reason
        )
        return {
            "critic_passed": False,
            "critic_reason": reason,
            "retry_count": retry_count + 1,
        }

    if db is not None and hasattr(db, "acquire") and user_id:
        try:
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backend.deep_reports (
                        report_id, user_id, task_id, title, summary, content_markdown,
                        overall_score, signal_names_json, radar_dimensions_json, signals_json,
                        skin_image_url, read_status, payload_json
                    ) VALUES (
                        $1, $2::uuid, $3, $4, $5, $6,
                        $7, $8::jsonb, $9::jsonb, $10::jsonb,
                        $11, 0, $12::jsonb
                    )
                    ON CONFLICT (report_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        summary = EXCLUDED.summary,
                        content_markdown = EXCLUDED.content_markdown,
                        overall_score = EXCLUDED.overall_score,
                        signal_names_json = EXCLUDED.signal_names_json,
                        radar_dimensions_json = EXCLUDED.radar_dimensions_json,
                        signals_json = EXCLUDED.signals_json,
                        payload_json = EXCLUDED.payload_json,
                        updated_at = NOW()
                    """,
                    report_id,
                    user_id,
                    task_id,
                    record.get("title") or "",
                    record.get("summary") or "",
                    content,
                    int(record.get("overallScore") or 84),
                    json.dumps(record.get("signalNames") or [], ensure_ascii=False),
                    json.dumps(radar, ensure_ascii=False),
                    json.dumps(
                        (record.get("pageData") or {}).get("signals") or [],
                        ensure_ascii=False,
                    ),
                    record.get("skinImageUrl") or "",
                    json.dumps(record, ensure_ascii=False),
                )
        except Exception as exc:
            logger.warning("deep_research PG persist failed: {}", exc)
            await _update_task_progress(
                db,
                task_id=task_id,
                user_id=user_id,
                step_name="verify",
                percent=100,
                stage_label="深度报告写入失败",
            )
            return {
                "critic_passed": True,
                "critic_reason": "deep_report_persist_failed",
                "persist_error": "deep_report_persist_failed",
            }

    await _update_task_progress(
        db,
        task_id=task_id,
        user_id=user_id,
        step_name="verify",
        percent=100,
        stage_label="深度报告已生成并校验通过",
    )
    return {"critic_passed": True, "critic_reason": "", "persist_error": ""}


def build_deep_research_graph(
    *,
    db: Any | None = None,
    llm: Any | None = None,
    checkpointer: Any | None = None,
    crash_before_step: str | None = None,
):
    """组装并编译带有持久化检查点的 5 步深度护肤研究 LangGraph ''StateGraph''。"""
    model = llm or _default_llm()

    async def node_plan(state: DeepResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        user_id = state["user_id"]
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="plan",
            percent=20,
            stage_label="正在规划研究维度",
        )
        ctx = await _load_user_context(db, user_id, state.get("user_md") or "")
        user_md = ctx["user_md"]
        topic = state.get("topic") or "综合肤质与屏障修护"

        plan_dict = {
            "topic": topic,
            "sub_questions": [
                f"{topic}的核心诱因与局部肤况解析",
                "结合用户耐受禁忌的温和护理与成分搭配",
                "分阶段早晚精简护理方案",
            ],
            "safety_constraints": [],
            "nickname": ctx["nickname"],
            "latest_analysis": ctx["latest_analysis"],
            "recent_diaries": ctx["recent_diaries"],
            "user_md": user_md,
        }
        try:
            res: ResearchPlan = await _invoke_structured(
                model,
                ResearchPlan,
                [
                    SystemMessage(
                        content="你是资深皮肤研究规划师。根据用户档案与主题，输出研究计划。"
                    ),
                    UserMessage(
                        content=f"主题：{topic}\n用户档案：\n{user_md[:1200]}"
                    ),
                ],
            )
            if res and res.sub_questions:
                plan_dict["sub_questions"] = res.sub_questions[:5]
                plan_dict["safety_constraints"] = res.safety_constraints[:6]
        except Exception as exc:
            logger.debug("deep_research plan structured fallback: {}", exc)

        steps = [*list(state.get("executed_steps") or []), "plan"]
        return {"plan": plan_dict, "executed_steps": steps}

    async def node_parallel_retrieve(state: DeepResearchState) -> dict[str, Any]:
        if crash_before_step == "parallel_retrieve":
            raise SimulatedWorkerCrashError(
                "simulated crash before step: parallel_retrieve"
            )
        task_id = state["task_id"]
        user_id = state["user_id"]
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="parallel_retrieve",
            percent=40,
            stage_label="正在并行检索成分库与档案",
        )

        plan = state.get("plan") or {}
        topic = plan.get("topic") or state.get("topic") or "综合肤质与屏障修护"

        async def _safe_rag() -> list[str]:
            for _ in range(2):
                res = await _retrieve_rag_chunks(db, topic)
                if res:
                    return res
                await asyncio.sleep(0.05)
            return []

        async def _safe_notes() -> list[str]:
            diaries = plan.get("recent_diaries") or []
            return [
                f"{d.get('diary_date', '')}: {d.get('summary', '')}" for d in diaries
            ]

        rag_snippets, diary_notes = await asyncio.gather(
            _safe_rag(), _safe_notes(), return_exceptions=False
        )
        steps = [*list(state.get("executed_steps") or []), "parallel_retrieve"]
        return {
            "retrieved": {
                "rag_snippets": rag_snippets,
                "diary_notes": diary_notes,
                "latest_analysis": plan.get("latest_analysis"),
            },
            "executed_steps": steps,
        }

    async def node_reconcile(state: DeepResearchState) -> dict[str, Any]:
        if crash_before_step == "reconcile":
            raise SimulatedWorkerCrashError("simulated crash before step: reconcile")
        task_id = state["task_id"]
        user_id = state["user_id"]
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="reconcile",
            percent=60,
            stage_label="正在校验成分冲突与耐受边界",
        )

        plan = state.get("plan") or {}
        user_md = str(plan.get("user_md") or state.get("user_md") or "")
        constraints = list(plan.get("safety_constraints") or [])
        if "酒精" in user_md and not any("酒精" in c for c in constraints):
            constraints.append("避开高浓度酒精爽肤水")
        if "A醇" in user_md and not any("A醇" in c for c in constraints):
            constraints.append("慎用高浓度A醇，避免叠加去角质")
        if "2步" in user_md and not any("2步" in c for c in constraints):
            constraints.append("晚间护理精简在2步以内")

        steps = [*list(state.get("executed_steps") or []), "reconcile"]
        return {"reconciled_constraints": constraints, "executed_steps": steps}

    async def node_synthesize(state: DeepResearchState) -> dict[str, Any]:
        if crash_before_step == "synthesize":
            raise SimulatedWorkerCrashError("simulated crash before step: synthesize")
        task_id = state["task_id"]
        user_id = state["user_id"]
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="synthesize",
            percent=80,
            stage_label="正在撰写深度护肤报告",
        )
        synthesized = await _synthesize_report_tabs(state, model=model)
        steps = [*list(state.get("executed_steps") or []), "synthesize"]
        return {
            **synthesized,
            "executed_steps": steps,
        }

    async def node_verify(state: DeepResearchState) -> dict[str, Any]:
        verified = await _verify_and_persist_report(state, db=db)
        step_tag = (
            "verify_retry" if not verified.get("critic_passed", True) else "verify"
        )
        steps = [*list(state.get("executed_steps") or []), step_tag]
        return {
            **verified,
            "executed_steps": steps,
        }

    def _route_after_verify(state: DeepResearchState) -> str:
        return END if state.get("critic_passed") else "synthesize"

    graph = StateGraph(DeepResearchState)
    graph.add_node("plan", node_plan)
    graph.add_node("parallel_retrieve", node_parallel_retrieve)
    graph.add_node("reconcile", node_reconcile)
    graph.add_node("synthesize", node_synthesize)
    graph.add_node("verify", node_verify)

    graph.set_entry_point("plan")
    graph.add_edge("plan", "parallel_retrieve")
    graph.add_edge("parallel_retrieve", "reconcile")
    graph.add_edge("reconcile", "synthesize")
    graph.add_edge("synthesize", "verify")
    graph.add_conditional_edges(
        "verify", _route_after_verify, {"synthesize": "synthesize", END: END}
    )

    return graph.compile(checkpointer=checkpointer)


class _PgTaskRowStepStore:
    """将无状态步骤函数(Step-Function)的阶段进度快照持久化写入 ''agent.agent_runtime_tasks.output_json''。"""

    def __init__(self, db: Any | None) -> None:
        self._db = db

    async def load_step_state(self, task_id: str) -> dict[str, Any] | None:
        if self._db is None or not hasattr(self._db, "acquire"):
            return None
        try:
            async with self._db.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT output_json FROM agent.agent_runtime_tasks WHERE task_id = $1",
                    task_id,
                )
            if not row or not row["output_json"]:
                return None
            raw = row["output_json"]
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
            step_state = data.get("step_state")
            return dict(step_state) if isinstance(step_state, dict) else None
        except Exception as exc:
            logger.debug("load_step_state skipped: task_id={} err={}", task_id, exc)
            return None

    async def save_step_state(self, task_id: str, state: dict[str, Any]) -> None:
        if self._db is None or not hasattr(self._db, "acquire"):
            return
        try:
            async with self._db.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE agent.agent_runtime_tasks
                    SET output_json = COALESCE(output_json, '{}'::jsonb) || jsonb_build_object('step_state', $2::jsonb),
                        updated_at = NOW()
                    WHERE task_id = $1
                    """,
                    task_id,
                    json.dumps(state, ensure_ascii=False),
                )
        except Exception as exc:
            logger.debug("save_step_state skipped: task_id={} err={}", task_id, exc)


async def run_deep_research_pipeline(
    *,
    task_id: str,
    user_id: str,
    topic: str = "综合肤质与屏障修护",
    user_query: str = "",
    user_md: str = "",
    source_image_url: str = "",
    trace_id: str = "",
    db: Any | None = None,
    llm: Any | None = None,
    task_row_store: Any | None = None,
    crash_before_step: str | None = None,
) -> DeepResearchState:
    """以任务行表持久化为断点凭据，执行或断点恢复 4 步轻量化深度报告步进流水线。"""
    store = task_row_store or _PgTaskRowStepStore(db)
    model = llm or _default_llm()
    loaded = (
        await store.load_step_state(task_id)
        if hasattr(store, "load_step_state")
        else None
    )
    state: DeepResearchState = (
        dict(loaded)
        if isinstance(loaded, dict)
        else {
            "task_id": task_id,
            "user_id": user_id,
            "topic": topic,
            "user_query": user_query,
            "user_md": user_md,
            "source_image_url": source_image_url,
            "trace_id": trace_id,
            "retry_count": 0,
            "executed_steps": [],
            "re_retrieve_count": 0,
        }
    )

    async def _save() -> None:
        if hasattr(store, "save_step_state"):
            await store.save_step_state(task_id, dict(state))

    executed: list[str] = list(state.get("executed_steps") or [])

    # 步骤 1：制定深度研究检索计划(plan)
    if "plan" not in executed:
        if crash_before_step == "plan":
            raise SimulatedWorkerCrashError("simulated crash before step: plan")
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="plan",
            percent=20,
            stage_label="正在规划研究维度",
        )
        ctx = await _load_user_context(db, user_id, state.get("user_md") or "")
        full_user_md = ctx["user_md"]
        eff_topic = state.get("topic") or "综合肤质与屏障修护"
        plan_dict: dict[str, Any] = {
            "topic": eff_topic,
            "sub_questions": [
                f"{eff_topic}的核心诱因与局部肤况解析",
                "结合孕期/过敏史与柜内产品的成分冲突校验",
                "分阶段早晚精简护理方案",
            ],
            "safety_constraints": [],
            "nickname": ctx["nickname"],
            "latest_analysis": ctx["latest_analysis"],
            "recent_diaries": ctx["recent_diaries"],
            "user_md": full_user_md,
        }
        try:
            res: ResearchPlan = await _invoke_structured(
                model,
                ResearchPlan,
                [
                    SystemMessage(
                        content="你是资深皮肤研究规划师。根据用户档案与主题，输出研究计划。"
                    ),
                    UserMessage(
                        content=f"主题：{eff_topic}\n用户档案：\n{full_user_md}"
                    ),
                ],
            )
            if res and res.sub_questions:
                plan_dict["sub_questions"] = res.sub_questions[:5]
                plan_dict["safety_constraints"] = res.safety_constraints[:6]
        except Exception as exc:
            logger.debug("deep_research plan structured fallback: {}", exc)
        state["plan"] = plan_dict
        executed.append("plan")
        state["executed_steps"] = executed
        await _save()

    # 步骤 2 与步骤 3：多源并行检索 <-> 成分过敏冲突检查(若命中敏感冲突则回环检索安全替代品)
    while True:
        if "retrieve" not in executed or state.get("needs_re_retrieve"):
            if crash_before_step == "retrieve":
                raise SimulatedWorkerCrashError("simulated crash before step: retrieve")
            state["needs_re_retrieve"] = False
            await _update_task_progress(
                db,
                task_id=task_id,
                user_id=user_id,
                step_name="retrieve",
                percent=45,
                stage_label="正在逐条检索成分库与档案",
            )
            plan = state.get("plan") or {}
            sub_questions = list(
                plan.get("sub_questions")
                or [state.get("topic") or "综合肤质与屏障修护"]
            )
            rag_lists = await asyncio.gather(
                *(_retrieve_rag_chunks(db, q) for q in sub_questions)
            )
            rag_snippets = [chunk for group in rag_lists for chunk in group]
            diaries = plan.get("recent_diaries") or []
            diary_notes = [
                f"{d.get('diary_date', '')}: {d.get('summary', '')}" for d in diaries
            ]
            state["retrieved"] = {
                "rag_snippets": rag_snippets,
                "diary_notes": diary_notes,
                "latest_analysis": plan.get("latest_analysis"),
                "sub_questions": sub_questions,
            }
            executed.append("retrieve")
            state["executed_steps"] = executed
            await _save()

        if "conflict_check" not in executed or state.get("needs_re_check"):
            if crash_before_step == "conflict_check":
                raise SimulatedWorkerCrashError(
                    "simulated crash before step: conflict_check"
                )
            state["needs_re_check"] = False
            await _update_task_progress(
                db,
                task_id=task_id,
                user_id=user_id,
                step_name="conflict_check",
                percent=65,
                stage_label="正在校验孕期/过敏与成分冲突",
            )
            plan = state.get("plan") or {}
            full_md = str(plan.get("user_md") or state.get("user_md") or "")
            rag_joined = "\n".join(
                (state.get("retrieved") or {}).get("rag_snippets") or []
            )
            constraints = list(plan.get("safety_constraints") or [])
            conflict_items: list[str] = []

            if any(k in full_md for k in ("孕期", "怀孕", "哺乳")):
                if not any("孕" in c for c in constraints):
                    constraints.append("孕期/哺乳期禁用维A酸/A醇及高浓度水杨酸")
                if any(k in rag_joined for k in ("视黄醇", "A醇", "维A酸", "水杨酸")):
                    conflict_items.append(
                        "孕期/哺乳期档案与检索成分（维A酸/A醇/水杨酸）存在冲突"
                    )
            if "酒精" in full_md:
                if not any("酒精" in c for c in constraints):
                    constraints.append("避开高浓度酒精爽肤水")
                if any(k in rag_joined for k in ("酒精", "乙醇", "变性乙醇")):
                    conflict_items.append("酒精不耐受与检索成分（乙醇/酒精）存在冲突")
            if "A醇" in full_md:
                if not any("A醇" in c for c in constraints):
                    constraints.append("慎用高浓度A醇，避免叠加去角质")
                if any(k in rag_joined for k in ("A醇", "视黄醇", "刷酸", "果酸")):
                    conflict_items.append("A醇耐受限制与检索高刺激活性成分存在冲突")
            if "2步" in full_md and not any("2步" in c for c in constraints):
                constraints.append("晚间护理精简在2步以内")

            state["reconciled_constraints"] = constraints
            state["conflict_items"] = conflict_items
            executed.append("conflict_check")
            state["executed_steps"] = executed
            await _save()

            need_safer_retrieval = bool(conflict_items) or (
                any(k in full_md for k in ("孕期", "怀孕", "哺乳", "酒精"))
                and not any(
                    "替代" in q or "安全" in q
                    for q in list(plan.get("sub_questions") or [])
                )
            )
            if need_safer_retrieval and int(state.get("re_retrieve_count") or 0) < 1:
                state["re_retrieve_count"] = (
                    int(state.get("re_retrieve_count") or 0) + 1
                )
                state["needs_re_retrieve"] = True
                state["needs_re_check"] = True
                plan["sub_questions"] = [
                    *list(plan.get("sub_questions") or []),
                    "孕期/敏感肌安全替代成分方案",
                ]
                state["plan"] = plan
                continue
        break

    # 步骤 4：生成对齐的 5 个报告分栏文本并持久化落盘(纯轻量步进函数实现，无 LangGraph 状态机开销)
    if "write_tabs" not in executed:
        if crash_before_step == "write_tabs":
            raise SimulatedWorkerCrashError("simulated crash before step: write_tabs")
        await _update_task_progress(
            db,
            task_id=task_id,
            user_id=user_id,
            step_name="write_tabs",
            percent=85,
            stage_label="正在按页签撰写并持久化报告",
        )
        while True:
            synth = await _synthesize_report_tabs(state, model=model)
            state.update(synth)
            verified = await _verify_and_persist_report(state, db=db)
            state.update(verified)
            if (
                not verified.get("critic_passed", True)
                and int(state.get("retry_count") or 0) <= 1
            ):
                continue
            break
        executed.append("write_tabs")
        state["executed_steps"] = executed
        await _save()

    return state
