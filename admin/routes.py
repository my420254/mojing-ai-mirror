"""SimpleClaw Admin — FastAPI router 工厂。

用法（在 server.py startup 中）：
    from admin.routes import make_admin_router
    app.include_router(make_admin_router(...))
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse, Response
from loguru import logger
from starlette.requests import Request

from admin.prompt_files import make_prompt_file_map

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.memory_repo import MySQLMemory
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.session_repo import SessionRepository
    from Mojing.storage.topic_repo import TopicRepository
    from Mojing.storage.tenant_state_repo import TenantStateRepository
    from Mojing.storage.database import Database


_PREVIEW_DIVIDER = "═" * 60


def _assemble_runtime_prompt(
    *,
    stable_prefix: str,
    dynamic_parts: list[str],
    reminder: str,
    tool_schemas: list[dict],
) -> str:
    """把运行时实际下发到 LLM 的内容拼成可读文本（用于 admin 预览，仅展示用）。

    布局：
      ── STATIC（system 主体，享 prefix cache）
      ── DYNAMIC（每轮变 —— USER.md / 时间 / 自拍时距 等，附在 system 末尾）
      ── SYSTEM REMINDER（运行时冒泡到最后一条 user 消息前）
      ── TOOLS（registry.schemas() —— 通过 tools= 字段下发给 LLM）
    """
    lines: list[str] = []

    lines.append(_PREVIEW_DIVIDER)
    lines.append("STATIC PROMPT  ·  stable_prefix（享 prefix cache）")
    lines.append(_PREVIEW_DIVIDER)
    lines.append(stable_prefix or "(空)")

    lines.append("")
    lines.append(_PREVIEW_DIVIDER)
    lines.append(f"DYNAMIC SECTIONS  ·  {len(dynamic_parts)} 段（拼到 system 末尾）")
    lines.append(_PREVIEW_DIVIDER)
    if dynamic_parts:
        lines.append("\n\n---\n\n".join(p.strip() for p in dynamic_parts if p))
    else:
        lines.append("(无)")

    lines.append("")
    lines.append(_PREVIEW_DIVIDER)
    lines.append("SYSTEM REMINDER  ·  冒泡注入到最后一条 user 消息前")
    lines.append(_PREVIEW_DIVIDER)
    lines.append(reminder.strip() if reminder else "(无)")

    lines.append("")
    lines.append(_PREVIEW_DIVIDER)
    lines.append(f"TOOLS  ·  {len(tool_schemas)} 个（通过 tools= 字段下发）")
    lines.append(_PREVIEW_DIVIDER)
    if tool_schemas:
        import json as _json
        lines.append(_json.dumps(tool_schemas, ensure_ascii=False, indent=2))
    else:
        lines.append("(无)")

    return "\n".join(lines)


def _scenario_from_admin_payload(body: dict) -> dict:
    """Convert Scenario Lab JSON into the runner's scenario shape."""
    if not isinstance(body, dict):
        raise ValueError("payload must be a JSON object")
    agent = str(body.get("agent") or "main").strip()
    if agent not in {"main", "skin_diary", "deep_report"}:
        raise ValueError(f"unsupported agent: {agent!r}")
    stage = str(body.get("initial_stage") or body.get("stage") or "novice").strip() or "novice"
    raw_turns = body.get("turns") or []
    if not isinstance(raw_turns, list):
        raise ValueError("turns must be a list")
    turns = _admin_turns_from_raw(raw_turns, max_turns=30)
    if not turns:
        raise ValueError("至少需要一轮 query 或图片 URL")

    scenario_id = str(body.get("id") or f"admin_scenario_{datetime.now().strftime('%Y%m%d%H%M%S')}").strip()
    scenario = {
        "id": scenario_id,
        "name": str(body.get("name") or scenario_id),
        "description": str(body.get("description") or "Admin Scenario Lab run"),
        "agent": agent,
        "initial_stage": stage,
        "wait_side_effects_s": float(body.get("wait_side_effects_s") or 0),
        "turns": turns,
    }
    tenant_key = str(body.get("tenant_key") or "").strip()
    if tenant_key:
        scenario["tenant_key"] = tenant_key
    seed = body.get("seed")
    if isinstance(seed, dict) and seed:
        scenario["seed"] = seed
    return scenario


def _admin_turns_from_raw(raw_turns: object, *, max_turns: int) -> list[dict]:
    if not isinstance(raw_turns, list):
        raise ValueError("turns must be a list")
    if len(raw_turns) > max_turns:
        raise ValueError(f"最多支持 {max_turns} 轮")

    turns: list[dict] = []
    for item in raw_turns:
        if isinstance(item, str):
            user = item.strip()
            media: list[str] = []
        elif isinstance(item, dict):
            user = str(item.get("user") or item.get("query") or "").strip()
            media = _normalize_media(item.get("media") or item.get("images") or [])
        else:
            continue
        if not user and not media:
            continue
        turn_no = len(turns) + 1
        turns.append({
            "user": user,
            "media": media,
            "phase": "measured",
            "measure": True,
            "capture_prompt": True,
            "capture_prompt_chars": 1_000_000 if turn_no == 1 else 120_000,
        })
    return turns


def _scenario_suite_from_admin_payload(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("payload must be a JSON object")
    stage = str(body.get("initial_stage") or body.get("stage") or "novice").strip() or "novice"
    suite_id = str(body.get("id") or f"admin_suite_{datetime.now().strftime('%Y%m%d%H%M%S')}").strip()
    tenant_key = str(body.get("tenant_key") or _short_admin_tenant_key()).strip()
    wait_s = float(body.get("wait_side_effects_s") or 0)
    windows_raw = body.get("windows") or {}
    if not isinstance(windows_raw, dict):
        raise ValueError("windows must be an object")

    windows: dict[str, dict] = {}
    total_turns = 0
    for agent in ("main", "skin_diary", "deep_report"):
        raw = windows_raw.get(agent) or {}
        if isinstance(raw, list):
            raw_turns = raw
        elif isinstance(raw, dict):
            raw_turns = raw.get("turns") or []
        else:
            raw_turns = []
        turns = _admin_turns_from_raw(raw_turns, max_turns=30) if raw_turns else []
        total_turns += len(turns)
        windows[agent] = {
            "agent": agent,
            "session_key": str(
                (raw.get("session_key") if isinstance(raw, dict) else "")
                or _default_admin_session_key(agent, tenant_key)
            ),
            "turns": turns,
        }
    if total_turns <= 0:
        raise ValueError("至少需要在一个窗口填写一轮 query 或图片 URL")

    seed = body.get("seed")
    return {
        "id": suite_id,
        "name": str(body.get("name") or suite_id),
        "tenant_key": tenant_key,
        "initial_stage": stage,
        "wait_side_effects_s": wait_s,
        "seed": seed if isinstance(seed, dict) else {},
        "windows": windows,
    }


def _default_admin_session_key(agent: str, tenant_key: str) -> str:
    if agent == "main":
        return f"main:{tenant_key}"
    if agent == "skin_diary":
        return f"skin_diary:{tenant_key}"
    if agent == "deep_report":
        return f"deep_report:{tenant_key}"
    return f"{agent}:{tenant_key}"


def _short_admin_tenant_key() -> str:
    """Use short test IDs so external image/report services share exact IDs."""
    return f"test_{datetime.now().strftime('%H%M%S%f')[:12]}"


def _normalize_media(raw: object) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.replace(",", "\n").splitlines()
        return [p.strip() for p in parts if p.strip()]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item or "").strip()]
    return []


def make_admin_router(
    workspace: Path,
    subagent_prompt: Path,
    *,
    db=None,
    document_repo=None,
    topic_repo=None,
    runtime_task_repo=None,
    session_repo=None,
    tenant_state_repo=None,
    llm=None,
    main_agent=None,
    skin_diary_subagent=None,
    deep_report_subagent=None,
) -> APIRouter:
    """返回注册了所有 /admin/* 路由的 APIRouter。

    Args:
        workspace:            Mojing/workspace/ 目录
        subagent_prompt:      Mojing/subagent/prompt/ 目录
        db:                   Database 实例（用于 MySQLMemory）
        document_repo:        DocumentRepository（USER.md 读写）
        topic_repo:           TopicRepository（话题追踪状态）
        runtime_task_repo:    RuntimeTaskRepository（后台任务状态）
        session_repo:         SessionRepository（历史消息）
        tenant_state_repo:    TenantStateRepository（Journey stage）
        llm:                  LLMProvider（冷链路 / postprocess LLM 调用）
        main_agent:           MainAgent 实例（preview 用 fetch_dynamic_sections / fetch_reminder / make_tool_registry）
        skin_diary_subagent:  SkinDiarySubagent 实例（同上，肌肤日记视角）
        deep_report_subagent: DeepReportSubagent 实例（同上，深度报告视角）
    """
    _prompt_map = make_prompt_file_map(workspace, subagent_prompt)
    router = APIRouter(prefix="/admin", tags=["admin"])

    # ------------------------------------------------------------------
    # 懒加载 HTML 页面（避免循环 import）
    # ------------------------------------------------------------------

    _page_cache: list[str] = []

    def _get_page() -> str:
        if not _page_cache:
            from admin._page import HTML_PAGE
            _page_cache.append(HTML_PAGE)
        return _page_cache[0]

    # ================================================================
    # Prompt 文件管理
    # ================================================================

    @router.get("/editor", response_class=HTMLResponse)
    async def admin_editor():
        """返回 Admin UI 页面。"""
        return HTMLResponse(_get_page())

    @router.get("/scenario", response_class=HTMLResponse)
    async def scenario_lab():
        """返回多轮对话测试台页面。"""
        from admin.scenario_page import SCENARIO_HTML_PAGE
        return HTMLResponse(SCENARIO_HTML_PAGE)

    @router.get("/prompt")
    async def get_prompt(file: str = ""):
        """读取 prompt 文件内容。"""
        entry = _prompt_map.get(file)
        if entry is None:
            return JSONResponse({"error": f"unknown file key: {file!r}"}, status_code=404)
        try:
            content = entry.path.read_text(encoding="utf-8") if entry.path.exists() else ""
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse({
            "content":    content,
            "hot_reload": entry.hot_reload,
            "label":      entry.label,
            "path":       str(entry.path),
        })

    @router.put("/prompt")
    async def put_prompt(request: Request, file: str = ""):
        """保存 prompt 文件内容到磁盘。"""
        entry = _prompt_map.get(file)
        if entry is None:
            return Response(f"unknown file key: {file!r}", status_code=404)
        try:
            body = await request.body()
            content = body.decode("utf-8")
        except Exception as exc:
            return Response(f"bad request: {exc}", status_code=400)
        try:
            entry.path.parent.mkdir(parents=True, exist_ok=True)
            entry.path.write_text(content, encoding="utf-8")
            logger.info("admin: wrote {} ({} bytes)", entry.path, len(content))
        except Exception as exc:
            return Response(str(exc), status_code=500)
        return Response(status_code=204)

    @router.post("/restart")
    async def restart():
        """平滑重启服务（新进程启动后再自杀）。"""
        async def _do_restart():
            await asyncio.sleep(0.4)
            cmd = [sys.executable] + sys.argv
            subprocess.Popen(cmd, start_new_session=True,
                             stdout=open("/tmp/simpleclaw_restart.log", "w"),
                             stderr=subprocess.STDOUT)
            await asyncio.sleep(1.5)
            import os, signal
            os.kill(os.getpid(), signal.SIGTERM)

        asyncio.create_task(_do_restart())
        return Response(status_code=202)

    # ================================================================
    # Scenario Lab
    # ================================================================

    @router.post("/scenario/run")
    async def run_scenario_lab(request: Request):
        """运行前端提交的多轮对话场景，返回完整观测报告。"""
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"error": f"bad request: {exc}"}, status_code=400)

        try:
            scenario = _scenario_from_admin_payload(body)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        try:
            from script.runner.runner import run_scenario_dict
            container = getattr(request.app.state, "container", None)
            run_dir = Path("script/logs") / f"admin_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            result = await run_scenario_dict(
                scenario,
                run_dir=run_dir,
                source="admin/scenario",
                container=container,
            )
            return JSONResponse(result)
        except Exception as exc:
            logger.exception("admin scenario run failed")
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.post("/scenario/suite/run")
    async def run_scenario_suite_lab(request: Request):
        """运行三窗口 Agent 调试场景，返回主/子 Agent 分窗观测报告。"""
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"error": f"bad request: {exc}"}, status_code=400)

        try:
            suite = _scenario_suite_from_admin_payload(body)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        try:
            from script.runner.runner import run_scenario_dict, _session_messages
            container = getattr(request.app.state, "container", None)
            run_dir = Path("script/logs") / f"admin_suite_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            windows: dict[str, dict] = {}
            seed_consumed = False
            for agent in ("main", "skin_diary", "deep_report"):
                window = suite["windows"][agent]
                turns = window.get("turns") or []
                if not turns:
                    windows[agent] = {
                        "agent": agent,
                        "session_key": window["session_key"],
                        "turns": [],
                        "verdict": "SKIPPED",
                    }
                    continue
                scenario = {
                    "id": f"{suite['id']}_{agent}",
                    "name": f"{suite['name']} / {agent}",
                    "description": "Admin Scenario Suite window run",
                    "agent": agent,
                    "tenant_key": suite["tenant_key"],
                    "session_key": window["session_key"],
                    "initial_stage": suite["initial_stage"],
                    "wait_side_effects_s": suite["wait_side_effects_s"],
                    "turns": turns,
                }
                if not seed_consumed and suite.get("seed"):
                    scenario["seed"] = suite["seed"]
                    seed_consumed = True
                result = await run_scenario_dict(
                    scenario,
                    run_dir=run_dir,
                    source="admin/scenario-suite",
                    container=container,
                )
                windows[agent] = result

            sessions = {}
            if container is not None:
                for agent in ("main", "skin_diary", "deep_report"):
                    session_key = suite["windows"][agent]["session_key"]
                    sessions[agent] = await _session_messages(
                        container,
                        suite["tenant_key"],
                        session_key,
                    )

            verdicts = [
                item.get("verdict")
                for item in windows.values()
                if item.get("verdict") != "SKIPPED"
            ]
            return JSONResponse({
                "report_format": "scenario_suite_v1",
                "scenario": suite["id"],
                "tenant_key": suite["tenant_key"],
                "initial_stage": suite["initial_stage"],
                "verdict": "PASS" if verdicts and all(v == "PASS" for v in verdicts) else "FAIL",
                "windows": windows,
                "sessions": sessions,
                "run_dir": str(run_dir),
            })
        except Exception as exc:
            logger.exception("admin scenario suite run failed")
            return JSONResponse({"error": str(exc)}, status_code=500)

    # ================================================================
    # 租户数据
    # ================================================================

    @router.get("/tenants")
    async def list_tenants():
        """列出所有有历史消息记录的租户 key。"""
        if session_repo is None:
            return JSONResponse({"tenants": []})
        try:
            async with db.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT DISTINCT tenant_key FROM nb_session_messages ORDER BY tenant_key LIMIT 200"
                    )
                    rows = await cur.fetchall()
            return JSONResponse({"tenants": [r[0] for r in rows if r[0]]})
        except Exception as exc:
            logger.warning("admin list_tenants: {}", exc)
            return JSONResponse({"tenants": []})

    @router.get("/tenant/docs")
    async def tenant_docs(tenant_key: str = ""):
        """返回租户的 USER.md 内容 + 记忆索引 + Journey 阶段。"""
        if not tenant_key:
            return JSONResponse({"error": "missing tenant_key"}, status_code=400)
        result: dict = {"tenant_key": tenant_key, "user_md": "", "boundaries_md": "", "memory_index": [], "journey_stage": "novice"}
        try:
            if document_repo is not None:
                user_md = await document_repo.get(tenant_key, "USER.md")
                result["user_md"] = user_md or ""
                boundaries_md = await document_repo.get(tenant_key, "BOUNDARIES.md")
                result["boundaries_md"] = boundaries_md or ""
            if db is not None:
                from Mojing.storage.memory_repo import MySQLMemory
                memory = MySQLMemory(db=db, tenant_key=tenant_key, source="main")
                items = await memory.retrieve(top_k=20)
                result["memory_index"] = [
                    {"key": it.key, "description": it.description or it.content[:60]}
                    for it in items
                ]
            if tenant_state_repo is not None:
                stage = await tenant_state_repo.get_stage(tenant_key)
                result["journey_stage"] = stage
        except Exception as exc:
            logger.warning("admin tenant_docs: {}", exc)
            result["error"] = str(exc)
        return JSONResponse(result)

    @router.put("/tenant/doc")
    async def save_tenant_doc(request: Request):
        """保存租户的 USER.md 到数据库。"""
        try:
            body = await request.json()
        except Exception as exc:
            return Response(f"bad request: {exc}", status_code=400)
        tenant_key = str(body.get("tenant_key") or "").strip()
        doc_name = str(body.get("doc_name") or "").strip()
        content = str(body.get("content") or "")
        if not tenant_key or not doc_name:
            return Response("missing tenant_key or doc_name", status_code=400)
        if document_repo is None:
            return Response("document_repo not configured", status_code=503)
        try:
            await document_repo.set(tenant_key, doc_name, content)
            logger.info("admin: saved {}/{}", tenant_key, doc_name)
        except Exception as exc:
            return Response(str(exc), status_code=500)
        return Response(status_code=204)

    @router.get("/session/history")
    async def session_history(tenant_key: str = "", session_key: str = "", limit: int = 40):
        """返回会话历史消息（user + assistant 角色）。"""
        if not tenant_key or not session_key:
            return JSONResponse({"error": "missing tenant_key or session_key"}, status_code=400)
        if session_repo is None:
            return JSONResponse({"messages": []})
        try:
            stored, _ = await session_repo.load_messages(tenant_key, session_key)
        except Exception as exc:
            return JSONResponse({"messages": [], "error": str(exc)})
        msgs = []
        for m in stored:
            role = m.get("role", "")
            if role not in ("user", "assistant"):
                continue
            content = m.get("content", "") or ""
            if isinstance(content, list):
                content = " ".join(
                    p.get("text", "") for p in content
                    if isinstance(p, dict) and p.get("type") == "text"
                )
            if content:
                msgs.append({"role": role, "content": str(content)})
        return JSONResponse({"messages": msgs[-limit:]})

    @router.get("/tenant/dynamic_state")
    async def dynamic_state(tenant_key: str = "", topic_key: str = ""):
        """返回话题追踪状态 + reminder 文本。

        topic_key 默认等于 tenant_key（主 Agent 视角）；子 Agent 调用时传
        session_key 来读自己 namespace 下的话题状态。
        """
        if not tenant_key:
            return JSONResponse({"error": "missing tenant_key"}, status_code=400)
        actual_topic_key = (topic_key or "").strip() or tenant_key
        result: dict = {
            "tenant_key": tenant_key,
            "topic_key":  actual_topic_key,
            "topic_state": None,
            "reminder_text": "",
        }
        if topic_repo is not None:
            try:
                state = await topic_repo.get(actual_topic_key)
                if state:
                    result["topic_state"] = {
                        "topics":     state.get("topics", {}),
                        "mood":       state.get("mood"),
                        "total_turns": state.get("total_turns", 0),
                    }
                    from Mojing.agent.cold_path import build_reminder
                    result["reminder_text"] = build_reminder(state) or ""
            except Exception as exc:
                logger.warning("admin dynamic_state: {}", exc)
                result["error"] = str(exc)
        return JSONResponse(result)

    @router.get("/runtime/tasks")
    async def runtime_tasks(tenant_key: str = "", limit: int = 20):
        """返回最近的后台任务状态摘要。"""
        if runtime_task_repo is None:
            return JSONResponse({"tasks": [], "error": "runtime_task_repo not configured"})
        try:
            rows = await runtime_task_repo.list_recent(
                tenant_key=tenant_key.strip(),
                limit=limit,
            )
        except Exception as exc:
            logger.warning("admin runtime_tasks: {}", exc)
            return JSONResponse({"tasks": [], "error": str(exc)})
        return JSONResponse({
            "tenant_key": tenant_key.strip() or None,
            "tasks": rows,
        })

    # ================================================================
    # Prompt 预览（不调 LLM，只组装）
    # ================================================================

    @router.post("/preview/main_agent")
    async def preview_main_agent(request: Request):
        """预览主 Agent 运行时完整 Prompt：static + dynamic + sys reminder + tools。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        tenant_key = str(body.get("tenant_key") or "").strip()
        stage = str(body.get("stage") or "novice")
        try:
            from Mojing.config import load_stable_sections
            stable_parts = load_stable_sections(stage=stage)
            stable_prefix = "\n\n---\n\n".join(stable_parts)

            dynamic_parts: list[str] = []
            reminder_text = ""
            tool_schemas: list[dict] = []

            if tenant_key and main_agent is not None:
                dynamic_parts = await main_agent.fetch_dynamic_sections(tenant_key)
                reminder_text = (await main_agent.fetch_reminder(tenant_key)) or ""
                tool_schemas = main_agent.make_tool_registry(tenant_key, stage).schemas()
            elif tenant_key and document_repo is not None:
                # main_agent 未注入时的退化：至少把 USER.md 拿出来
                user_md = await document_repo.get(tenant_key, "USER.md")
                if user_md:
                    dynamic_parts = [user_md.strip()]

            full_prompt = _assemble_runtime_prompt(
                stable_prefix=stable_prefix,
                dynamic_parts=dynamic_parts,
                reminder=reminder_text,
                tool_schemas=tool_schemas,
            )
            return JSONResponse({
                "full_prompt":   full_prompt,
                "stage":         stage,
                "stable_parts":  len(stable_parts),
                "dynamic_parts": len(dynamic_parts),
                "has_reminder":  bool(reminder_text),
                "tools_count":   len(tool_schemas),
            })
        except Exception as exc:
            logger.exception("preview_main_agent")
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.post("/preview/skin_diary_agent")
    async def preview_skin_diary_agent(request: Request):
        """预览肌肤日记子 Agent 运行时完整 Prompt：static + dynamic + sys reminder + tools。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        tenant_key = str(body.get("tenant_key") or "").strip()
        try:
            stable_parts: list[str] = []
            dynamic_parts: list[str] = []
            reminder_text = ""
            tool_schemas: list[dict] = []

            if skin_diary_subagent is not None:
                # 子 Agent 的 stable section 就是 skin_diary.md（其 ContextBuilder 用 [self._prompt]）
                stable_parts = [skin_diary_subagent._prompt] if skin_diary_subagent._prompt else []
                if tenant_key:
                    dynamic_parts = await skin_diary_subagent.fetch_dynamic_sections(tenant_key)
                    reminder_text = (await skin_diary_subagent.fetch_reminder(tenant_key)) or ""
                    tool_schemas = skin_diary_subagent.make_tool_registry(tenant_key).schemas()
            else:
                # 退化路径：从文件读 prompt
                skin_diary_entry = _prompt_map.get("skin_diary")
                if skin_diary_entry:
                    stable_parts = [skin_diary_entry.path.read_text(encoding="utf-8").strip()]

            stable_prefix = "\n\n---\n\n".join(stable_parts)
            full_prompt = _assemble_runtime_prompt(
                stable_prefix=stable_prefix,
                dynamic_parts=dynamic_parts,
                reminder=reminder_text,
                tool_schemas=tool_schemas,
            )
            return JSONResponse({
                "full_prompt":   full_prompt,
                "stable_parts":  len(stable_parts),
                "dynamic_parts": len(dynamic_parts),
                "has_reminder":  bool(reminder_text),
                "tools_count":   len(tool_schemas),
            })
        except Exception as exc:
            logger.exception("preview_skin_diary_agent")
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.post("/preview/deep_report_agent")
    async def preview_deep_report_agent(request: Request):
        """预览深度报告子 Agent 运行时完整 Prompt：static + dynamic + reminder + tools。

        可选 body.report_id 走 V2 三层 fallback（命中 → 注入对应报告；不命中 → latest）。
        """
        try:
            body = await request.json()
        except Exception:
            body = {}
        tenant_key = str(body.get("tenant_key") or "").strip()
        report_id = (str(body.get("report_id") or body.get("reportId") or "").strip()) or None
        try:
            stable_parts: list[str] = []
            dynamic_parts: list[str] = []
            reminder_text = ""
            tool_schemas: list[dict] = []

            if deep_report_subagent is not None:
                stable_parts = [deep_report_subagent._prompt] if deep_report_subagent._prompt else []
                if tenant_key:
                    dynamic_parts = await deep_report_subagent.fetch_dynamic_sections(
                        tenant_key, report_id=report_id,
                    )
                    reminder_text = (await deep_report_subagent.fetch_reminder(tenant_key)) or ""
                    tool_schemas = deep_report_subagent.make_tool_registry(tenant_key).schemas()
            else:
                deep_report_entry = _prompt_map.get("deep_report")
                if deep_report_entry:
                    stable_parts = [deep_report_entry.path.read_text(encoding="utf-8").strip()]

            stable_prefix = "\n\n---\n\n".join(stable_parts)
            full_prompt = _assemble_runtime_prompt(
                stable_prefix=stable_prefix,
                dynamic_parts=dynamic_parts,
                reminder=reminder_text,
                tool_schemas=tool_schemas,
            )
            return JSONResponse({
                "full_prompt":   full_prompt,
                "stable_parts":  len(stable_parts),
                "dynamic_parts": len(dynamic_parts),
                "has_reminder":  bool(reminder_text),
                "tools_count":   len(tool_schemas),
            })
        except Exception as exc:
            logger.exception("preview_deep_report_agent")
            return JSONResponse({"error": str(exc)}, status_code=500)

    # ================================================================
    # LLM 调用
    # ================================================================

    @router.post("/run/cold_path")
    async def run_cold_path(request: Request):
        """实际调用冷链路 LLM（单轮话题追踪）。"""
        if llm is None:
            return JSONResponse({"error": "llm not configured"}, status_code=503)
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        user_message = str(body.get("user_message") or "")
        assistant_reply = str(body.get("assistant_reply") or "")
        current_topics = body.get("current_topics") or {}
        current_mood = body.get("current_mood") or None

        try:
            from Mojing.agent.cold_path import (
                _fill_user_template, _llm_complete_system_user, _parse_json_safe,
                _load_split_prompt, _COLD_PATH_PROMPT_PATH,
            )
            system_prompt, user_template = _load_split_prompt(_COLD_PATH_PROMPT_PATH)
            if not system_prompt or not user_template:
                return JSONResponse({"error": "cold_path.md missing or no SPLIT marker"}, status_code=500)

            user_content = _fill_user_template(
                template=user_template,
                current_topics=current_topics,
                current_mood=current_mood,
                user_message=user_message,
                assistant_reply=assistant_reply,
            )
            raw = await _llm_complete_system_user(
                llm, system=system_prompt, user=user_content, max_tokens=400,
            )
            parsed = _parse_json_safe(raw) if raw else None
            return JSONResponse({
                "raw": raw,
                "parsed": parsed,
                "system_len": len(system_prompt),
                "user_len": len(user_content),
            })
        except Exception as exc:
            logger.exception("admin run_cold_path")
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.post("/run/cold_path_chain")
    async def run_cold_path_chain(request: Request):
        """多轮顺序执行冷链路，内部维护 topics/mood 状态。"""
        if llm is None:
            return JSONResponse({"error": "llm not configured"}, status_code=503)
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        rounds = body.get("rounds") or []
        if not isinstance(rounds, list) or not rounds:
            return JSONResponse({"error": "rounds must be a non-empty list"}, status_code=400)

        initial_topics: dict = body.get("initial_topics") or {}
        current_topics: dict = dict(initial_topics)
        current_mood = None
        trace = []

        try:
            from Mojing.agent.cold_path import (
                _fill_user_template, _llm_complete_system_user, _parse_json_safe,
                _apply_topic_update, _apply_mood_update,
                _load_split_prompt, _COLD_PATH_PROMPT_PATH,
            )
            system_prompt, user_template = _load_split_prompt(_COLD_PATH_PROMPT_PATH)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

        for i, rd in enumerate(rounds):
            user_msg = str(rd.get("user_message") or "")
            asst_reply = str(rd.get("assistant_reply") or "")
            topics_before = dict(current_topics)
            user_content = _fill_user_template(
                template=user_template,
                current_topics=current_topics,
                current_mood=current_mood,
                user_message=user_msg,
                assistant_reply=asst_reply,
            )
            raw = await _llm_complete_system_user(
                llm, system=system_prompt, user=user_content, max_tokens=400,
            )
            parsed = _parse_json_safe(raw) if raw else None
            if parsed:
                _apply_topic_update(current_topics, parsed, i + 1)
                current_mood = _apply_mood_update(current_mood, parsed.get("mood"), i + 1)
            trace.append({
                "round": i + 1,
                "user_message":  user_msg,
                "topics_before": topics_before,
                "raw":    raw,
                "parsed": parsed,
                "topics_after": dict(current_topics),
                "mood":   current_mood,
            })

        return JSONResponse({"trace": trace, "final_topics": current_topics, "final_mood": current_mood})

    @router.post("/run/postprocess")
    async def run_postprocess(request: Request):
        """实际调用 Postprocess LLM（更新 USER.md）。"""
        if llm is None:
            return JSONResponse({"error": "llm not configured"}, status_code=503)
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        tenant_key = str(body.get("tenant_key") or "").strip()
        user_message = str(body.get("user_message") or "")
        assistant_reply = str(body.get("assistant_reply") or "")
        current_user_md = str(body.get("current_user_md") or "")

        # 从 DB 自动加载（如果前端没传）
        if tenant_key and not current_user_md and document_repo is not None:
            current_user_md = await document_repo.get(tenant_key, "USER.md") or ""

        try:
            from Mojing.agent.postprocess import (
                _render_input, _load_user_md_template, _load_postprocess_prompt,
                _UpdateDocTool,
            )
            from simpleclaw.core.loop import ReactLoop
            from simpleclaw.core.events import TextEvent, ToolResultEvent
            from simpleclaw.tools.base import ToolResult
            from simpleclaw.tools.registry import ToolRegistry

            system_prompt = _load_postprocess_prompt()
            user_md_template = _load_user_md_template()
            input_text = _render_input(
                user_message=user_message,
                assistant_reply=assistant_reply,
                user_md=current_user_md,
                user_md_template=user_md_template,
            )

            # Dry-run UpdateDoc：复用真实工具的 schema（让 LLM 参数名正确），
            # 但 execute 只记录调用，不写 DB。生产路径使用 _UpdateDocTool 真写。
            recorded_calls: list[dict] = []

            class _DryRunUpdateDocTool(_UpdateDocTool):
                def __init__(self) -> None:  # 绕过父类的 doc_repo 依赖
                    self._tenant_key = tenant_key
                    self.changed_docs = []

                async def execute(self, *, doc_key: str = "", content: str = "", **_) -> ToolResult:
                    recorded_calls.append({"doc_key": doc_key, "content": content})
                    return ToolResult(content=f"[dry-run] would update {doc_key}")

            registry = ToolRegistry()
            registry.register(_DryRunUpdateDocTool())

            loop = ReactLoop(llm=llm, tool_registry=registry, system_prompt=system_prompt, max_iterations=3)

            output_parts: list[str] = []
            async for event in loop.run(input_text):
                if isinstance(event, TextEvent):
                    output_parts.append(event.token)
                # ToolResultEvent 不展示（dry-run 结果无意义）

            # 把 LLM 实际收到的消息拼成一段可读文本，方便 admin 调试查看
            full_prompt = (
                "=== SYSTEM ===\n"
                + system_prompt
                + "\n\n=== USER ===\n"
                + input_text
            )

            return JSONResponse({
                "output": "".join(output_parts).strip(),
                "tool_calls": recorded_calls,       # ← 结构化展示 LLM 想写什么
                "full_prompt": full_prompt,         # ← system + user 完整 prompt
                "input_prompt": input_text,         # 保留供老 UI 兼容
                "system_prompt": system_prompt,
            })
        except Exception as exc:
            logger.exception("admin run_postprocess")
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.get("/tenant/skin_diary_result")
    async def tenant_skin_diary_result(tenant_key: str = "", diary_date: str = ""):
        """返回该租户肌肤日记分析结果，包含最新结果和指定业务日期历史。"""
        if not tenant_key:
            return JSONResponse({"error": "missing tenant_key"}, status_code=400)
        if db is None:
            return JSONResponse({"result": None})
        try:
            from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository
            from Mojing.subagent.skin_diary import _format_analysis, _format_analysis_history
            result_repo = SkinDiaryResultRepository(db)
            latest = await result_repo.get_latest(tenant_key)
            if latest is None:
                return JSONResponse({"result": None})
            results = []
            if diary_date:
                from datetime import datetime
                parsed_date = datetime.strptime(diary_date, "%Y-%m-%d").date()
                results = await result_repo.get_results_for_business_date(tenant_key, parsed_date)
            elif latest.get("diary_date"):
                from datetime import datetime
                parsed_date = datetime.strptime(str(latest["diary_date"]), "%Y-%m-%d").date()
                results = await result_repo.get_results_for_business_date(tenant_key, parsed_date)
            return JSONResponse({
                "result": latest,
                "results": results,
                "formatted": _format_analysis(latest),
                "formatted_history": _format_analysis_history(results),
            })
        except Exception as exc:
            logger.warning("admin tenant_skin_diary_result: {}", exc)
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.get("/tenant/deep_report_list")
    async def tenant_deep_report_list(tenant_key: str = "", limit: int = 20):
        """返回该租户所有 status=done 的报告列表（admin 测试用，仅 slow 表元信息）。"""
        if not tenant_key:
            return JSONResponse({"error": "missing tenant_key"}, status_code=400)
        if db is None:
            return JSONResponse({"results": []})
        try:
            limit = max(1, min(int(limit), 100))
            sql = (
                "SELECT report_id, status, summary, create_time "
                "FROM nb_slow_model_reports "
                "WHERE user_id=%s AND deleted=0 AND status='done' "
                "ORDER BY create_time DESC LIMIT %s"
            )
            async with db.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, (tenant_key, limit))
                    rows = await cur.fetchall()
            results = [
                {
                    "report_id": r[0],
                    "status": r[1],
                    "summary": r[2],
                    "create_time": r[3].strftime("%Y-%m-%d %H:%M:%S") if r[3] else None,
                }
                for r in rows
            ]
            return JSONResponse({"results": results})
        except Exception as exc:
            logger.warning("admin tenant_deep_report_list: {}", exc)
            return JSONResponse({"error": str(exc)}, status_code=500)

    @router.get("/tenant/deep_report")
    async def tenant_deep_report(tenant_key: str = "", report_id: str = ""):
        """返回该租户的深度分析报告（V2 三表 JOIN）。

        - 传了 report_id：按 reportId 命中（双校验 user_id + report_id）；不命中也不 fallback，
          直接返回 None 让前端能区分"找不到"vs"未传"。
        - 没传 report_id：返回该用户最新一条 status=done 报告。
        """
        if not tenant_key:
            return JSONResponse({"error": "missing tenant_key"}, status_code=400)
        if db is None:
            return JSONResponse({"result": None})
        try:
            from Mojing.storage.deep_report_repo import DeepReportRepository
            from Mojing.subagent.deep_report import _format_deep_report
            repo = DeepReportRepository(db)
            rid = (report_id or "").strip()
            if rid:
                row = await repo.find_by_report_id_full(tenant_key, rid)
                source = f"by_report_id={rid}"
            else:
                row = await repo.find_latest_full(tenant_key)
                source = "latest"
            if row is None:
                return JSONResponse({"result": None, "source": source})
            formatted = ""
            try:
                formatted = _format_deep_report(row)
            except Exception as exc:
                logger.warning("admin _format_deep_report failed: {}", exc)

            return JSONResponse({
                "result": row,
                "formatted": formatted,
                "source": source,
            })
        except Exception as exc:
            logger.warning("admin tenant_deep_report: {}", exc)
            return JSONResponse({"error": str(exc)}, status_code=500)

    return router
