"""Mojing API Server — V3 兼容 V2 接口规范

Endpoints:
  POST /agent/chat          — 小程序后端，魔镜自定义 SSE 格式
  POST /v1/chat/completions — 火山硬件设备，OpenAI 兼容 SSE 格式
  GET  /admin               — Dev 调试页面
  GET  /health              — 健康检查
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from loguru import logger

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from simpleclaw.core.timing import elapsed_ms, mark_turn_start
from simpleclaw.llm.volcengine import VolcengineLLM
from simpleclaw.runtime.scope_lock import ScopeLockRegistry
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.tools.registry import ToolRegistry

from Mojing.agent.cold_path import ColdPathHook
from Mojing.agent.main_agent import MainAgent
from Mojing.agent.postprocess import PostprocessHook
from Mojing.api.event_hub import EventHub
from Mojing.api.request_utils import resolve_agent_chat_context, resolve_volcano_context
from Mojing.config import (
    make_db_kwargs,
    make_deep_research_url,
    make_device_command_timeout_s,
    make_device_command_url,
    make_hook_llm_config,
    make_image_analysis_url,
    make_llm_config,
    make_task_queue,
)
from Mojing.runtime.streams import MojingTaskStream
from Mojing.storage.session_store import SessionStore
from Mojing.storage.subagent_store import SubagentStore
from Mojing.storage.tenant_state_repo import TenantStateRepository
from simpleclaw.harness.hooks import PostrunHook, TurnContext
from Mojing.storage.database import Database
from Mojing.storage.cron_repo import CronRepository
from Mojing.storage.deep_report_repo import DeepReportRepository
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository
from Mojing.storage.skin_profile_repo import SkinProfileRepository
from Mojing.storage.topic_repo import TopicRepository
from Mojing.storage.memory_repo import MySQLMemory
from Mojing.tools.image_tools import build_image_analysis_envelope
from Mojing.tools.recall_memory import RecallMemoryTool, needs_memory_recall

# ---------------------------------------------------------------------------
# 应用实例
# ---------------------------------------------------------------------------

app = FastAPI(title="Mojing Agent V3")

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}

# 单例对象 — 在应用生命周期钩子中初始化
_db: Database | None = None
_main_agent: MainAgent | None = None
_sessions: SessionStore | None = None
_subagent_store: SubagentStore | None = None
_image_repo: ImageRepository | None = None
_skin_profile_repo: SkinProfileRepository | None = None
_tenant_state_repo: TenantStateRepository | None = None
_cron_scheduler = None  # CronScheduler | None
_event_hub = EventHub()
_postrun_hooks: list[PostrunHook] = []
_task_queue = None       # InMemoryTaskQueue | RedisTaskQueue
_runtime: RuntimeServices | None = None
_task_scope_locks: ScopeLockRegistry | None = None
_worker_tasks: list[asyncio.Task] = []


@app.on_event("startup")
async def startup() -> None:
    global _db, _main_agent, _sessions, _subagent_store, _image_repo, _skin_profile_repo, _tenant_state_repo, _cron_scheduler, _postrun_hooks, _task_queue, _runtime, _task_scope_locks, _worker_tasks

    from Mojing.storage.database import ensure_schema
    _db = Database(**make_db_kwargs())
    await _db.connect()
    await ensure_schema(_db)
    logger.info("MySQL 已连接，Schema 确认完毕")

    llm                 = VolcengineLLM(make_llm_config())         # 用户侧：pro + prefix cache
    hook_llm            = VolcengineLLM(make_hook_llm_config())   # 后台任务：lite，独立 caching
    registry            = ToolRegistry()
    repo                = SessionRepository(_db)
    doc_repo            = DocumentRepository(_db)
    topic_repo          = TopicRepository(_db)
    _image_repo         = ImageRepository(_db)
    skin_diary_result_repo = SkinDiaryResultRepository(_db)
    deep_report_repo    = DeepReportRepository(_db)
    _skin_profile_repo  = SkinProfileRepository(_db)
    _tenant_state_repo  = TenantStateRepository(_db)

    from Mojing.agent.cron_scheduler import CronScheduler
    from Mojing.subagent.deep_report import DeepReportSubagent
    from Mojing.subagent.skin_diary import SkinDiarySubagent
    from Mojing.tools.cron_tools import (
        CronAddCronTool,
        CronAddIntervalTool,
        CronAddOnceTool,
        CronListTool,
        CronRemoveTool,
    )
    from Mojing.tools.deep_report_chat import DeepReportChatTool
    from Mojing.tools.device_command import DeviceCommandTool
    from Mojing.tools.image_tools import AnalyzeImageTool
    from Mojing.tools.notify_skin_diary import NotifySkinDiaryChatTool

    _image_analysis_url = make_image_analysis_url()
    _deep_research_url  = make_deep_research_url()
    _device_command_url = make_device_command_url()
    _device_command_timeout_s = make_device_command_timeout_s()

    cron_repo      = CronRepository(_db)
    task_repo      = RuntimeTaskRepository(_db)
    _task_queue    = make_task_queue()
    _runtime = RuntimeServices(
        task_queue=_task_queue,
        task_state_store=task_repo,
    )
    registry.set_runtime_services(_runtime)
    _task_scope_locks = ScopeLockRegistry()

    # 子 Agent 注册
    skin_diary_subagent = SkinDiarySubagent(
        db=_db,
        document_repo=doc_repo,
        llm=llm,               # 子 Agent 对话用 pro
        hook_llm=hook_llm,     # 子 Agent 的后台 hook 用 lite
        topic_repo=topic_repo,
        session_repo=repo,
        image_repo=_image_repo,
    )
    deep_report_subagent = DeepReportSubagent(
        db=_db,
        document_repo=doc_repo,
        llm=llm,
        hook_llm=hook_llm,
        topic_repo=topic_repo,
        session_repo=repo,
        endpoint_url=_deep_research_url,
        runtime_task_repo=task_repo,
    )
    subagents = [skin_diary_subagent, deep_report_subagent]

    def _make_notify_tool(_: str) -> NotifySkinDiaryChatTool:
        return NotifySkinDiaryChatTool()

    def _make_deep_report_tool(_: str) -> DeepReportChatTool:
        return DeepReportChatTool()

    _EXPLORE_AND_ABOVE = frozenset({"explore", "mature"})

    _main_agent = MainAgent(
        db=_db,
        document_repo=doc_repo,
        image_repo=_image_repo,
        topic_repo=topic_repo,
        base_registry=registry,
        runtime_task_repo=task_repo,
        deep_report_repo=deep_report_repo,
        tenant_state_repo=_tenant_state_repo,
        tool_factories=[
            lambda tenant_key: RecallMemoryTool(
                llm=llm,
                memory=MySQLMemory(_db, tenant_key=tenant_key, source="main"),
            ),
            lambda _: AnalyzeImageTool(
                image_repo=_image_repo,
            ),
            lambda _: CronAddOnceTool(cron_repo),
            lambda _: CronAddIntervalTool(cron_repo),
            lambda _: CronAddCronTool(cron_repo),
            lambda _: CronListTool(cron_repo),
            lambda _: CronRemoveTool(cron_repo),
            lambda _: DeviceCommandTool(
                api_url=_device_command_url,
                timeout_s=_device_command_timeout_s,
            ),
            _make_deep_report_tool,
        ],
        staged_tool_factories=[
            # notify_skin_diary_chat 只在探索期及以后暴露给主 Agent
            (_EXPLORE_AND_ABOVE, _make_notify_tool),
        ],
    )
    logger.info("MainAgent 就绪")

    # 历史压缩：主 Agent 同步触发（LLM 调用前），找边界 + 推指针 + 落 DB。
    # 被丢弃消息的长期记忆提取改走 durable task queue。
    from simpleclaw.context.compressor import ContextCompressor
    from Mojing.agent.memory_extract import (
        make_memory_extract_executor,
        make_memory_extract_submitter,
    )
    _main_compressor = ContextCompressor(
        max_tokens=2200,
        target_tokens=1000,
        min_keep_tokens=600,
    )
    _main_memory_extractor = make_memory_extract_submitter(
        runtime=_runtime,
        source="main",
    )
    _subagent_compressor = ContextCompressor(
        max_tokens=2200,
        target_tokens=1000,
        min_keep_tokens=600,
    )
    _subagent_memory_extractors = {
        sub.memory_source(): make_memory_extract_submitter(
            runtime=_runtime,
            source=sub.memory_source(),
        )
        for sub in subagents
    }

    _sessions = SessionStore(
        llm=llm,
        main_agent=_main_agent,
        session_repo=repo,
        tenant_state_repo=_tenant_state_repo,
        compressor=_main_compressor,
        memory_extractor=_main_memory_extractor,
    )
    logger.info("SessionStore 就绪")

    _subagent_store = SubagentStore(
        llm=llm,
        subagents=subagents,
        session_repo=repo,
        session_store=_sessions,
        postprocess_runtime=_runtime,
        compressor=_subagent_compressor,
        memory_extractors=_subagent_memory_extractors,
        publish_fn=_event_hub.publish,
    )
    logger.info("SubagentStore 就绪：subagents={}", [a.name for a in subagents])

    _cron_scheduler = CronScheduler(
        cron_repo=cron_repo,
        session_store=_sessions,
        publish_fn=_event_hub.publish,
    )
    _cron_scheduler.start()

    postprocess_hook = PostprocessHook(llm=hook_llm, document_repo=doc_repo)

    # 主 Agent 的 cold_path 在 topic state 为空时（新用户）会调用 initial_state_fn
    # 拿一份 seed（含 journey pending），让 cold_path LLM 看到初始引导聊点，
    # 后续 turn 累积变化后由 upsert 落库。
    async def _seed_main_topic_state(tenant_key: str):
        from Mojing.agent.cold_path import _initial_topic_state
        try:
            stage = await _tenant_state_repo.get_stage(tenant_key) if _tenant_state_repo else "novice"
        except Exception:
            stage = "novice"
        return _initial_topic_state(stage)

    cold_path_hook   = ColdPathHook(
        llm=hook_llm,
        topic_repo=topic_repo,
        initial_state_fn=_seed_main_topic_state,
    )
    # postrun_hooks 保留以兼容旧接口，但不再直接 create_task 调用，
    # 由 server.py 内部通过 task_queue 入队，worker 消费执行
    _postrun_hooks = []
    logger.info("PostrunHooks 初始化完成（postprocess / structured_memory 已转为队列驱动）")

    # ------------------------------------------------------------------
    # 启动后台 Worker
    # ------------------------------------------------------------------
    from Mojing.runtime.executors import (
        make_deep_research_executor,
        make_image_analysis_executor,
        make_postprocess_executor,
        make_skin_profile_sync_executor,
        make_structured_memory_executor,
        make_subagent_dispatch_executor,
    )
    from Mojing.runtime.triggered_monitor import TriggeredTaskMonitor
    from Mojing.runtime.worker import TaskWorker

    postprocess_executors = {
        "postprocess": make_postprocess_executor(postprocess_hook),
        "skin_profile_sync": make_skin_profile_sync_executor(
            skin_repo=_skin_profile_repo,
            document_repo=doc_repo,
            tenant_state_repo=_tenant_state_repo,
            skin_diary_result_repo=skin_diary_result_repo,
            runtime=_runtime,
        ),
    }
    topic_tracking_executors = {
        "structured_memory": make_structured_memory_executor(cold_path_hook),
    }
    for sub in subagents:
        sub_postprocess_hook = sub.make_postprocess_hook()
        if sub_postprocess_hook is not None:
            postprocess_executors[f"{sub.name}_postprocess"] = make_postprocess_executor(
                sub_postprocess_hook
            )
        sub_cold_path_hook = sub.make_cold_path_hook()
        if sub_cold_path_hook is not None:
            topic_tracking_executors[f"{sub.name}_structured_memory"] = make_structured_memory_executor(
                sub_cold_path_hook
            )

    # 兼容旧 postprocess stream 中尚未消费的 structured_memory 任务；
    # 新任务已改走 topic_tracking stream。
    legacy_postprocess_executors = {
        **postprocess_executors,
        **topic_tracking_executors,
    }

    postprocess_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.POSTPROCESS,
        consumer_group="mojing",
        executors=legacy_postprocess_executors,
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    topic_tracking_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.TOPIC_TRACKING,
        consumer_group="mojing",
        executors=topic_tracking_executors,
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    image_analysis_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.IMAGE_ANALYSIS,
        consumer_group="mojing",
        executors={
            "image_analysis": make_image_analysis_executor(
                endpoint_url=_image_analysis_url,
            ),
        },
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    memory_extract_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.MEMORY_EXTRACT,
        consumer_group="mojing",
        executors={
            "memory_extract": make_memory_extract_executor(
                llm=hook_llm,
                db=_db,
            ),
        },
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    deep_research_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.DEEP_RESEARCH,
        consumer_group="mojing",
        executors={
            "deep_research":     make_deep_research_executor(
                endpoint_url=_deep_research_url,
            ),
        },
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    subagent_dispatch_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.SUBAGENT_DISPATCH,
        consumer_group="mojing",
        executors={
            "subagent_dispatch": make_subagent_dispatch_executor(_subagent_store),
        },
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    # 兼容旧 background stream 中尚未消费的任务；新任务已不再写入该流。
    background_worker = TaskWorker(
        _task_queue,
        MojingTaskStream.BACKGROUND,
        consumer_group="mojing",
        executors={
            "deep_research": make_deep_research_executor(
                endpoint_url=_deep_research_url,
            ),
            "subagent_dispatch": make_subagent_dispatch_executor(_subagent_store),
        },
        task_state_store=task_repo,
        scope_locks=_task_scope_locks,
    )
    triggered_task_monitor = TriggeredTaskMonitor(
        runtime_task_repo=task_repo,
        deep_report_repo=deep_report_repo,
        skin_profile_repo=_skin_profile_repo,
    )
    _worker_tasks = [
        asyncio.create_task(postprocess_worker.run(), name="worker-postprocess"),
        asyncio.create_task(topic_tracking_worker.run(), name="worker-topic-tracking"),
        asyncio.create_task(image_analysis_worker.run(), name="worker-image-analysis"),
        asyncio.create_task(memory_extract_worker.run(), name="worker-memory-extract"),
        asyncio.create_task(deep_research_worker.run(), name="worker-deep-research"),
        asyncio.create_task(subagent_dispatch_worker.run(), name="worker-subagent-dispatch"),
        asyncio.create_task(background_worker.run(), name="worker-background-legacy"),
        asyncio.create_task(triggered_task_monitor.run(), name="worker-triggered-monitor"),
    ]
    logger.info(
        "TaskWorkers 已启动：postprocess / topic_tracking / image_analysis / memory_extract / "
        "deep_research / subagent_dispatch / triggered-monitor / background(legacy)"
    )

    # ------------------------------------------------------------------
    # Admin 路由注册（需在所有 repo 就绪后动态挂载）
    # ------------------------------------------------------------------
    from admin.routes import make_admin_router
    from Mojing.config import _WORKSPACE

    _subagent_prompt_dir = Path(__file__).parent.parent / "subagent" / "prompt"
    app.include_router(make_admin_router(
        workspace=_WORKSPACE,
        subagent_prompt=_subagent_prompt_dir,
        db=_db,
        document_repo=doc_repo,
        topic_repo=topic_repo,
        session_repo=repo,
        tenant_state_repo=_tenant_state_repo,
        runtime_task_repo=task_repo,
        llm=llm,
        main_agent=_main_agent,
        skin_diary_subagent=skin_diary_subagent,
        deep_report_subagent=deep_report_subagent,
    ))
    logger.info("Admin 路由已挂载：/admin/editor")


@app.on_event("shutdown")
async def shutdown() -> None:
    for t in _worker_tasks:
        t.cancel()
    if _worker_tasks:
        await asyncio.gather(*_worker_tasks, return_exceptions=True)
        logger.info("TaskWorkers 已停止")
    if _cron_scheduler:
        await _cron_scheduler.stop()
    if _db:
        await _db.close()
        logger.info("MySQL 已断开")


# ---------------------------------------------------------------------------
# 副作用：用户上传图片时立即派发分析任务
# ---------------------------------------------------------------------------

async def _ingest_uploaded_images(
    *,
    tenant_key: str,
    session_key: str,
    media: list[str],
    message_id: str | None,
    query: str,
) -> None:
    """① 把上传的图片 URL 落 nb_image_analysis_jobs；② 立即派发 image_analysis 任务。

    LLM 不需要主动调用 analyze_image 工具——上传即触发，结果通过
    nb_tenant_skin_profiles → skin_profile_sync → USER.md 间接生效。
    """
    if not media or _image_repo is None:
        return
    for image_ref in media:
        if not isinstance(image_ref, str) or not image_ref.strip():
            continue
        try:
            await _image_repo.store(tenant_key, session_key, image_ref)
        except Exception as exc:
            logger.warning("image_repo.store 失败：{}", exc)
            continue
        if _runtime is None:
            continue
        try:
            envelope = build_image_analysis_envelope(
                tenant_key=tenant_key,
                session_key=session_key,
                image_ref=image_ref,
                message_id=message_id,
                query=query or "",
                source="upload",
            )
            queue_id = await _runtime.submit_task(envelope)
            logger.info(
                "image_analysis auto-triggered on upload: tenant={} image_ref={} queue_id={}",
                tenant_key, image_ref, queue_id,
            )
        except Exception as exc:
            logger.warning("image_analysis 自动派发失败：{}", exc)


# ---------------------------------------------------------------------------
# 副作用：主轮结束后将 postprocess / structured_memory 入队
# ---------------------------------------------------------------------------

async def _enqueue_post_turn_tasks(
    *,
    runtime: "RuntimeServices",
    tenant_key: str,
    session_key: str,
    user_message: str,
    assistant_reply: str,
    media: list[str] | None = None,
) -> None:
    """主轮结束后以 fire-and-forget 方式入队两条后台任务。

    与 SSE 主流解耦：Redis xadd 即使慢也不会让用户感知到 done 事件延迟。
    失败只记日志，不回写前端。

    media 是本轮用户上传的图片 URL 列表——cold_path 需要它来判断
    "上传正脸自拍" 这类 pending hook 是否应被 resolved。
    """
    from simpleclaw.runtime.task_protocol import TaskEnvelope

    payload = {
        "tenant_key":      tenant_key,
        "session_key":     session_key,
        "user_message":    user_message,
        "assistant_reply": assistant_reply,
        "media":           list(media or []),
    }
    tasks = [
        TaskEnvelope(
            task_type="postprocess",
            payload=payload,
            stream=MojingTaskStream.POSTPROCESS,
            tenant_key=tenant_key,
            session_key=session_key,
            scope_key=f"postprocess:{tenant_key}:USER.md",
            service_role="mojing:post-turn",
        ),
        TaskEnvelope(
            task_type="structured_memory",
            payload=payload,
            stream=MojingTaskStream.TOPIC_TRACKING,
            tenant_key=tenant_key,
            session_key=session_key,
            scope_key=f"topic_tracking:{tenant_key}",
            service_role="mojing:post-turn",
        ),
    ]

    if _skin_profile_repo is not None:
        try:
            pending_profile = await _skin_profile_repo.find_pending(tenant_key)
        except Exception as exc:
            logger.warning(
                "skin_profile_sync pending check failed: tenant={} err={}",
                tenant_key, exc,
            )
            pending_profile = None

        if pending_profile is not None:
            profile_id = int(pending_profile["profile_id"])
            tasks.append(
                TaskEnvelope(
                    task_type="skin_profile_sync",
                    payload={
                        "tenant_key": tenant_key,
                        "session_key": session_key,
                        "profile_id": profile_id,
                    },
                    stream=MojingTaskStream.POSTPROCESS,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    scope_key=f"postprocess:{tenant_key}:USER.md",
                    service_role="mojing:skin-profile-sync",
                )
            )
            logger.info(
                "skin_profile_sync pending found: tenant={} profile_id={}",
                tenant_key, profile_id,
            )

    results = await asyncio.gather(
        *[runtime.submit_task(t) for t in tasks],
        return_exceptions=True,
    )
    for task, result in zip(tasks, results):
        if isinstance(result, Exception):
            logger.warning(
                "post-turn enqueue failed: type={} tenant={} session={} err={}",
                task.task_type, tenant_key, session_key, result,
            )
        else:
            logger.info(
                "post-turn queued: type={} tenant={} session={} queue_id={}",
                task.task_type, tenant_key, session_key, result,
            )


# ---------------------------------------------------------------------------
# 核心：运行 ReactLoop 并保存到数据库
# ---------------------------------------------------------------------------

async def _run_turn(
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text: callable,
    on_done: callable,
    on_error: callable,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
) -> None:
    # ------------------------------------------------------------------
    # 子 Agent 路由：session_key 有已注册前缀时直接转发给 SubagentStore
    # ------------------------------------------------------------------
    if _subagent_store is not None and _subagent_store.find_subagent(session_key) is not None:
        try:
            async def _on_token(token: str) -> None:
                await queue.put(on_text(token))

            reply = await _subagent_store.run_turn(
                session_key=session_key,
                tenant_key=tenant_key,
                message=message,
                on_token=_on_token,
                media=media,
                message_id=message_id,
            )
            await queue.put(on_done())
        except Exception as exc:
            logger.error("SubagentStore.run_turn failed: {}", exc)
            await queue.put(on_error(str(exc)))
        finally:
            await queue.put(None)
        return

    # ------------------------------------------------------------------
    # 主 Agent 正常路由
    # ------------------------------------------------------------------
    # 同一 session 同一时刻只允许一轮对话，防止消息列表并发写入错乱
    session_lock = _sessions.get_lock(session_key)
    async with session_lock:
        await _run_main_turn(
            session_key, tenant_key, message, queue,
            on_text=on_text, on_done=on_done, on_error=on_error,
            media=media, message_id=message_id,
            device_id=device_id, device_code=device_code,
        )


async def _run_main_turn(
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text: callable,
    on_done: callable,
    on_error: callable,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
) -> None:
    mark_turn_start()
    is_cold = session_key not in _sessions.active_sessions
    logger.info("⏱ ttft turn.start session={} tenant={} cold={} msg_len={}",
                session_key, tenant_key, is_cold, len(message))

    loop = await _sessions.get_or_create(session_key, tenant_key)
    messages_before = len(loop.messages)
    logger.info("⏱ ttft session.ready +{}ms history_n={}", elapsed_ms(), messages_before)

    # 本地压缩检查（本地 <10ms），超阈值时推 consolidated_from 指针并在后台提取记忆
    await _sessions.maybe_compress(session_key, tenant_key)

    dynamic_sections = await _main_agent.fetch_dynamic_sections(
        tenant_key,
        image_just_uploaded=bool(media),
    )
    reminder         = await _main_agent.fetch_reminder(tenant_key)
    logger.info("⏱ ttft context.fetched +{}ms dyn_n={} dyn_bytes={} reminder_bytes={}",
                elapsed_ms(), len(dynamic_sections),
                sum(len(s) for s in dynamic_sections),
                len(reminder or ""))

    if needs_memory_recall(message):
        recall_hint = (
            "【需要回忆历史】用户在询问过去发生的事。"
            "请先用一句温暖简短的话告知用户稍等（如「嗯，让我想想～」），"
            "再调用 recall_memory 工具。"
        )
        reminder = f"{reminder}\n\n{recall_hint}" if reminder else recall_hint

    # 为工具注入本轮上下文（query、media、tenant_key 等）
    _sessions.set_turn_context(
        session_key,
        tenant_key=tenant_key,
        query=message,
        media=media,
        message_id=message_id,
        device_id=device_id,
        device_code=device_code,
    )

    reply_parts: list[str] = []
    first_token_logged = False

    try:
        async for event in loop.run(
            message,
            dynamic_sections=dynamic_sections,
            reminder=reminder,
            media=media,
        ):
            if isinstance(event, TextEvent):
                if not first_token_logged:
                    logger.info("⏱ ttft first_token +{}ms", elapsed_ms())
                    first_token_logged = True
                reply_parts.append(event.token)
                await queue.put(on_text(event.token))
            elif isinstance(event, ToolResultEvent):
                pass
            elif isinstance(event, DoneEvent):
                logger.info("⏱ ttft stream.done +{}ms reply_chars={}",
                            elapsed_ms(), sum(len(p) for p in reply_parts))
                await queue.put(on_done())
            elif isinstance(event, ErrorEvent):
                await queue.put(on_error(event.message))
    except Exception as exc:
        await queue.put(on_error(str(exc)))
    finally:
        # 持久化本轮新增消息
        try:
            await _sessions.save_turn(session_key, tenant_key, messages_before)
        except Exception as e:
            logger.warning("save_turn 失败：{}", e)

        # 将 postprocess / structured_memory / skin_profile_sync 等 post-turn 任务入队。
        # 这里等待到任务已写入 runtime queue / nb_runtime_tasks，避免裸 create_task 导致入队意图丢失。
        if reply_parts and _runtime is not None:
            await _enqueue_post_turn_tasks(
                runtime=_runtime,
                tenant_key=tenant_key,
                session_key=session_key,
                user_message=message,
                assistant_reply="".join(reply_parts),
                media=media,
            )

        await queue.put(None)  # 哨兵值，标志流结束


# ---------------------------------------------------------------------------
# POST /agent/chat
# （小程序后端接口）
# ---------------------------------------------------------------------------

@app.get("/events/stream")
async def event_stream(tenant_key: str = "", session_key: str = "") -> StreamingResponse:
    """在线事件推送通道（cron 等后台触发的主 Agent 输出）。"""
    tenant_key = tenant_key.strip()
    session_key = session_key.strip()
    logger.info("events.stream connect tenant={} session={}", tenant_key, session_key)
    if not tenant_key or not session_key:
        async def _bad_request():
            data = json.dumps({"type": "error", "error": "missing tenant_key or session_key"}, ensure_ascii=False)
            yield f"data: {data}\n\n".encode()
        return StreamingResponse(_bad_request(), media_type="text/event-stream", headers=_SSE_HEADERS)

    async def _events():
        async for event in _event_hub.subscribe(tenant_key, session_key):
            data = json.dumps(event, ensure_ascii=False)
            yield f"data: {data}\n\n".encode()

    return StreamingResponse(_events(), media_type="text/event-stream", headers=_SSE_HEADERS)


@app.post("/agent/chat", response_model=None)
async def agent_chat(request: Request) -> StreamingResponse | JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Request body must be valid JSON"}, status_code=400)

    ctx     = resolve_agent_chat_context(payload)
    message = ctx["message"]
    if not message and not ctx["media"]:
        return JSONResponse({"ok": False, "error": "Missing required field: message"}, status_code=400)

    session_key = ctx["session_key"]
    tenant_key  = ctx["tenant_key"]

    # 上传的图片：① 落库 ② 立刻派发分析任务（不依赖 LLM 决策）
    await _ingest_uploaded_images(
        tenant_key=tenant_key,
        session_key=session_key,
        media=ctx["media"],
        message_id=ctx.get("message_id"),
        query=message,
    )

    def on_text(token: str) -> str:
        data = json.dumps({"type": "chunk", "node": "expert", "data": {"text": token}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_done() -> str:
        data = json.dumps({"type": "done", "node": None, "data": {"current_state": "expert"}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_error(msg: str) -> str:
        data = json.dumps({"type": "error", "node": None, "data": {"error": msg}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=128)

    async def event_stream():
        task = asyncio.create_task(
            _run_turn(session_key, tenant_key, message, queue,
                      on_text=on_text, on_done=on_done, on_error=on_error,
                      media=ctx["media"], message_id=ctx.get("message_id"),
                      device_id=ctx.get("device_id"), device_code=ctx.get("device_code"))
        )
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item.encode()
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)


# ---------------------------------------------------------------------------
# POST /v1/chat/completions
# （火山硬件设备，OpenAI 兼容接口）
# ---------------------------------------------------------------------------

@app.post("/v1/chat/completions", response_model=None)
async def volcano_chat(request: Request) -> StreamingResponse:
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    ctx         = resolve_volcano_context(payload, dict(request.headers))
    message     = ctx["message"]
    session_key = ctx["session_key"]
    tenant_key  = ctx["tenant_key"]
    model_name  = ctx["model"] or "doubao-seed-2-0-pro-260215"

    # 上传的图片：① 落库 ② 立刻派发分析任务（不依赖 LLM 决策）
    await _ingest_uploaded_images(
        tenant_key=tenant_key,
        session_key=session_key,
        media=ctx["media"],
        message_id=None,
        query=message,
    )
    chat_id     = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created_ts  = int(time.time())

    def _chunk(delta: dict, finish_reason=None) -> str:
        obj = {
            "id": chat_id,
            "object": "chat.completion.chunk",
            "created": created_ts,
            "model": model_name,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    def on_text(token: str) -> str:
        return _chunk({"content": token})

    def on_done() -> str:
        return _chunk({}, finish_reason="stop") + "data: [DONE]\n\n"

    def on_error(msg: str) -> str:
        return _chunk({"content": f"[Error: {msg}]"}, finish_reason="stop") + "data: [DONE]\n\n"

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=128)

    async def event_stream():
        yield _chunk({"role": "assistant"}).encode()
        task = asyncio.create_task(
            _run_turn(session_key, tenant_key, message, queue,
                      on_text=on_text, on_done=on_done, on_error=on_error,
                      media=ctx["media"],
                      device_id=ctx.get("device_id"), device_code=ctx.get("device_code"))
        )
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item.encode()
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)


# ---------------------------------------------------------------------------
# POST /journey/event
# 前端触发 journey 阶段跳转（如用户点击进入肌肤日记）
# ---------------------------------------------------------------------------

@app.post("/journey/event")
async def journey_event(request: Request) -> JSONResponse:
    """记录 journey 事件，必要时推进阶段，并清除内存中的主 Agent 会话。

    Request body:
        {"tenant_key": "...", "event": "skin_diary_entered"}

    Response:
        {"ok": true, "stage_before": "novice", "stage_after": "explore", "promoted": true}
    """
    from Mojing.journey.rules import record_journey_event

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)

    tenant_key = (payload.get("tenant_key") or "").strip()
    event      = (payload.get("event") or "").strip()

    if not tenant_key or not event:
        return JSONResponse({"ok": False, "error": "tenant_key and event are required"}, status_code=400)

    if _tenant_state_repo is None:
        return JSONResponse({"ok": False, "error": "tenant_state_repo not initialized"}, status_code=503)

    stage_before, stage_after = await record_journey_event(
        _tenant_state_repo, tenant_key, event
    )
    promoted = stage_after != stage_before

    # 阶段发生跳转时，清除该租户的内存会话，下一轮冷启动用新 stage overlay
    if promoted and _sessions is not None:
        _sessions.clear_tenant_sessions(tenant_key)
        logger.info(
            "journey: tenant={} {} → {} (sessions cleared)",
            tenant_key, stage_before, stage_after,
        )
    else:
        logger.info(
            "journey: tenant={} event={} stage={} (no change)",
            tenant_key, event, stage_after,
        )

    return JSONResponse({
        "ok":           True,
        "stage_before": stage_before,
        "stage_after":  stage_after,
        "promoted":     promoted,
    })


# ---------------------------------------------------------------------------
# 管理页面与健康检查
# ---------------------------------------------------------------------------

@app.get("/admin")
async def admin_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/admin/editor")


@app.get("/health")
async def health():
    return {
        "ok": True,
        "active_sessions": _sessions.active_sessions if _sessions else [],
    }
