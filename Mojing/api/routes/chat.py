"""Chat 路由：/events/stream, /agent/chat, /v1/chat/completions"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from simpleclaw.core.messages import AssistantMessage, UserMessage
from simpleclaw.core.timing import elapsed_ms, mark_turn_start

from Mojing.agent.first_token import join_first_token_reply
from Mojing.api.request_utils import normalize_session_key, resolve_agent_chat_context, resolve_volcano_context
from Mojing.tools.image_tools import build_image_analysis_envelope
from Mojing.tools.recall_memory import needs_memory_recall

router = APIRouter()

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _get_container(request: Request):
    return request.app.state.container


# ---------------------------------------------------------------------------
# 副作用：用户上传图片时立即派发分析任务
# ---------------------------------------------------------------------------

async def _ingest_uploaded_images(
    c,
    *,
    tenant_key: str,
    session_key: str,
    origin_session_key: str | None = None,
    media: list[str],
    message_id: str | None,
    query: str,
) -> None:
    if not media or c.image_repo is None:
        return
    for image_ref in media:
        if not isinstance(image_ref, str) or not image_ref.strip():
            continue
        job = None
        try:
            job = await c.image_repo.create_job(
                tenant_key=tenant_key,
                session_key=session_key,
                image_ref=image_ref,
                message_id=message_id,
            )
        except Exception as exc:
            logger.warning("image_repo.create_job 失败：{}", exc)
            continue
        try:
            envelope = build_image_analysis_envelope(
                tenant_key=tenant_key,
                session_key=session_key,
                origin_session_key=origin_session_key,
                image_ref=image_ref,
                job_id=str(job["job_id"]),
                image_id=str(job["image_id"]),
                message_id=message_id,
                query=query or "",
                source="upload",
            )
            queue_id = await c.runtime.submit_task(envelope)
            await c.image_repo.mark_queued(
                str(job["job_id"]),
                task_id=envelope.task_id,
                queue_id=queue_id,
                payload=envelope.payload,
            )
            logger.info(
                "image_analysis auto-triggered on upload: tenant={} image_ref={} queue_id={}",
                tenant_key, image_ref, queue_id,
            )
        except Exception as exc:
            try:
                if job:
                    await c.image_repo.mark_failed(str(job["job_id"]), error=str(exc))
            except Exception as mark_exc:
                logger.warning("image_analysis 自动派发失败后 mark_failed 失败：{}", mark_exc)
            logger.warning("image_analysis 自动派发失败：{}", exc)


# ---------------------------------------------------------------------------
# 副作用：主轮结束后将 postprocess / structured_memory 入队
# ---------------------------------------------------------------------------

async def _enqueue_post_turn_tasks(
    c,
    *,
    tenant_key: str,
    session_key: str,
    user_message: str,
    assistant_reply: str,
    first_token_reply: str = "",
    main_assistant_reply: str = "",
    media: list[str] | None = None,
) -> None:
    from simpleclaw.runtime.task_protocol import TaskEnvelope
    from Mojing.runtime.streams import MojingTaskStream

    payload = {
        "tenant_key":      tenant_key,
        "session_key":     session_key,
        "user_message":    user_message,
        "assistant_reply": assistant_reply,
        "first_token_reply": first_token_reply,
        "main_assistant_reply": main_assistant_reply or assistant_reply,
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

    if c.skin_profile_repo is not None:
        try:
            pending_profile = await c.skin_profile_repo.find_pending(tenant_key)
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
        *[c.runtime.submit_task(t) for t in tasks],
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
    c,
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text,
    on_done,
    on_error,
    on_first_token_text=None,
    on_first_token_status=None,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
    report_id: str | None = None,
    origin_session_key: str | None = None,
) -> None:
    if c.subagent_store is not None and c.subagent_store.find_subagent(session_key) is not None:
        try:
            async def _on_token(token: str) -> None:
                await queue.put(on_text(token))

            async def _on_first_token(token: str) -> None:
                formatter = on_first_token_text or on_text
                await queue.put(formatter(token))

            async def _on_first_token_status(status: str, **extra) -> None:
                if on_first_token_status is not None:
                    await queue.put(on_first_token_status(status, **extra))

            first_token_agent = (
                getattr(c, "first_token_agent", None)
                if on_first_token_text is not None or on_first_token_status is not None
                else None
            )

            await c.subagent_store.run_turn(
                session_key=session_key,
                tenant_key=tenant_key,
                message=message,
                on_token=_on_token,
                media=media,
                message_id=message_id,
                report_id=report_id,
                origin_session_key=origin_session_key,
                first_token_agent=first_token_agent,
                on_first_token=_on_first_token if first_token_agent is not None else None,
                on_first_token_status=(
                    _on_first_token_status
                    if on_first_token_status is not None
                    else None
                ),
            )
            await queue.put(on_done())
        except Exception as exc:
            logger.error("SubagentStore.run_turn failed: {}", exc)
            await queue.put(on_error(str(exc)))
        finally:
            await queue.put(None)
        return

    session_lock = c.sessions.get_lock(session_key)
    async with session_lock:
        await _run_main_turn(
            c, session_key, tenant_key, message, queue,
            on_text=on_text, on_done=on_done, on_error=on_error,
            on_first_token_text=on_first_token_text,
            on_first_token_status=on_first_token_status,
            media=media, message_id=message_id,
            device_id=device_id, device_code=device_code,
            origin_session_key=origin_session_key,
        )


async def _run_main_turn(
    c,
    session_key: str,
    tenant_key: str,
    message: str,
    queue: asyncio.Queue,
    *,
    on_text,
    on_done,
    on_error,
    on_first_token_text=None,
    on_first_token_status=None,
    media: list[str] | None = None,
    message_id: str | None = None,
    device_id: int | str | None = None,
    device_code: str | None = None,
    origin_session_key: str | None = None,
) -> None:
    mark_turn_start()
    is_cold = session_key not in c.sessions.active_sessions
    logger.info("⏱ ttft turn.start session={} tenant={} cold={} msg_len={}",
                session_key, tenant_key, is_cold, len(message))

    loop = await c.sessions.get_or_create(session_key, tenant_key)
    messages_before = len(loop.messages)
    logger.info("⏱ ttft session.ready +{}ms history_n={}", elapsed_ms(), messages_before)

    await c.sessions.maybe_compress(session_key, tenant_key)

    opener_task: asyncio.Task | None = None
    opener_buffer: list[str] = []
    if getattr(c, "first_token_agent", None) is not None and message.strip():
        if on_first_token_status is not None:
            await queue.put(on_first_token_status(
                "started",
                model=c.first_token_agent.config.model,
                timeout_ms=int(c.first_token_agent.timeout_s * 1000),
            ))

        async def _on_opener_token(token: str) -> None:
            opener_buffer.append(token)
            formatter = on_first_token_text or on_text
            await queue.put(formatter(token))

        opener_task = asyncio.create_task(
            c.first_token_agent.generate_stream(
                tenant_key=tenant_key,
                session_key=session_key,
                user_message=message,
                history=loop.messages,
                consolidated_from=loop.consolidated_from,
                on_token=_on_opener_token,
            )
        )
    elif on_first_token_status is not None:
        await queue.put(on_first_token_status("disabled"))

    dynamic_task = asyncio.create_task(c.main_agent.fetch_dynamic_sections(
        tenant_key,
        image_just_uploaded=bool(media),
    ))
    reminder_task = asyncio.create_task(c.main_agent.fetch_reminder(tenant_key))
    dynamic_sections, reminder = await asyncio.gather(dynamic_task, reminder_task)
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

    c.sessions.set_turn_context(
        session_key,
        tenant_key=tenant_key,
        query=message,
        media=media,
        message_id=message_id,
        device_id=device_id,
        device_code=device_code,
        origin_session_key=origin_session_key,
    )

    reply_parts: list[str] = []
    first_token_logged = False
    opener_text, opener_status, opener_detail = await _resolve_opener_text(opener_task, c, opener_buffer)
    if on_first_token_status is not None and opener_task is not None:
        await queue.put(on_first_token_status(
            opener_status,
            chars=len(opener_text),
            detail=opener_detail,
        ))
    if opener_text:
        logger.info("⏱ ttft opener.sent +{}ms chars={}", elapsed_ms(), len(opener_text))
        first_token_logged = True
    pending_main_prefix = "\n" if opener_text else ""

    tail_system_messages = []
    if opener_text:
        tail_system_messages.append(
            "【本轮已经发送给用户的开场白】\n"
            f"{opener_text}\n\n"
            "请把它视为已经说过，不要重复这句话；从它后面继续完成真正回答。"
        )

    try:
        async for event in loop.run(
            message,
            dynamic_sections=dynamic_sections,
            reminder=reminder,
            media=media,
            tail_system_messages=tail_system_messages,
        ):
            if isinstance(event, TextEvent):
                if not first_token_logged:
                    logger.info("⏱ ttft first_token +{}ms", elapsed_ms())
                    first_token_logged = True
                reply_parts.append(event.token)
                token = event.token
                if pending_main_prefix:
                    token = pending_main_prefix + token
                    pending_main_prefix = ""
                await queue.put(on_text(token))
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
        if opener_text:
            _insert_opener_message(loop, messages_before, opener_text)
        try:
            await c.sessions.save_turn(session_key, tenant_key, messages_before)
        except Exception as e:
            logger.warning("save_turn 失败：{}", e)

        main_reply = "".join(reply_parts)
        visible_reply = join_first_token_reply(opener_text, main_reply)
        if visible_reply and c.runtime is not None:
            await _enqueue_post_turn_tasks(
                c,
                tenant_key=tenant_key,
                session_key=session_key,
                user_message=message,
                assistant_reply=visible_reply,
                first_token_reply=opener_text,
                main_assistant_reply=main_reply,
                media=media,
            )

        await queue.put(None)


async def _resolve_opener_text(
    opener_task: asyncio.Task | None,
    c,
    opener_buffer: list[str],
) -> tuple[str, str, str]:
    if opener_task is None:
        return "", "disabled", ""
    try:
        result = await asyncio.wait_for(opener_task, timeout=c.first_token_agent.timeout_s)
    except asyncio.TimeoutError:
        opener_task.cancel()
        logger.info("first_token opener timeout after {}s", c.first_token_agent.timeout_s)
        return "".join(opener_buffer).strip(), "timeout", f"timeout after {c.first_token_agent.timeout_s}s"
    except Exception as exc:
        logger.warning("first_token opener failed: {}", exc)
        return "".join(opener_buffer).strip(), "failed", str(exc)
    text = str(getattr(result, "text", "") or "").strip() if result is not None else ""
    return text, "done" if text else "empty", ""


def _insert_opener_message(loop, messages_before: int, opener_text: str) -> None:
    """Persist the user-visible opener as part of the business transcript."""
    if not opener_text.strip():
        return
    if len(loop.messages) <= messages_before:
        return
    if not isinstance(loop.messages[messages_before], UserMessage):
        return
    insert_at = min(messages_before + 1, len(loop.messages))
    if insert_at < len(loop.messages):
        existing = loop.messages[insert_at]
        if isinstance(existing, AssistantMessage) and existing.content == opener_text:
            return
    loop.messages.insert(insert_at, AssistantMessage(opener_text))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/events/stream")
async def event_stream(request: Request, tenant_key: str = "", session_key: str = "") -> StreamingResponse:
    c = _get_container(request)
    tenant_key = tenant_key.strip()
    raw_session_key = session_key.strip()
    if not tenant_key or not raw_session_key:
        async def _bad_request():
            data = json.dumps({"type": "error", "error": "missing tenant_key or session_key"}, ensure_ascii=False)
            yield f"data: {data}\n\n".encode()
        return StreamingResponse(_bad_request(), media_type="text/event-stream", headers=_SSE_HEADERS)
    session_key = normalize_session_key(raw_session_key, tenant_key)
    logger.info(
        "events.stream connect tenant={} session={} raw_session={}",
        tenant_key, session_key, raw_session_key,
    )

    async def _events():
        async for event in c.event_hub.subscribe(tenant_key, session_key):
            data = json.dumps(event, ensure_ascii=False)
            yield f"data: {data}\n\n".encode()

    return StreamingResponse(_events(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.post("/agent/chat", response_model=None)
async def agent_chat(request: Request) -> StreamingResponse | JSONResponse:
    c = _get_container(request)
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

    await _ingest_uploaded_images(
        c,
        tenant_key=tenant_key,
        session_key=session_key,
        origin_session_key=ctx.get("origin_session_key"),
        media=ctx["media"],
        message_id=ctx.get("message_id"),
        query=message,
    )

    def on_text(token: str) -> str:
        data = json.dumps({"type": "chunk", "node": "expert", "data": {"text": token, "source": "main_agent"}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_first_token_text(token: str) -> str:
        data = json.dumps({
            "type": "chunk",
            "node": "first_token_llm",
            "data": {"text": token, "source": "first_token_llm"},
        }, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_first_token_status(status: str, **extra) -> str:
        data = json.dumps({
            "type": "first_token_status",
            "node": "first_token_llm",
            "data": {"status": status, **extra},
        }, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_done() -> str:
        data = json.dumps({"type": "done", "node": None, "data": {"current_state": "expert"}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    def on_error(msg: str) -> str:
        data = json.dumps({"type": "error", "node": None, "data": {"error": msg}}, ensure_ascii=False)
        return f"data: {data}\n\n"

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=128)

    async def _event_stream():
        task = asyncio.create_task(
            _run_turn(c, session_key, tenant_key, message, queue,
                      on_text=on_text, on_done=on_done, on_error=on_error,
                      on_first_token_text=on_first_token_text,
                      on_first_token_status=on_first_token_status,
                      media=ctx["media"], message_id=ctx.get("message_id"),
                      device_id=ctx.get("device_id"), device_code=ctx.get("device_code"),
                      report_id=ctx.get("report_id"),
                      origin_session_key=ctx.get("origin_session_key"))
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

    return StreamingResponse(_event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.post("/v1/chat/completions", response_model=None)
async def volcano_chat(request: Request) -> StreamingResponse:
    c = _get_container(request)
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    ctx         = resolve_volcano_context(payload, dict(request.headers))
    message     = ctx["message"]
    session_key = ctx["session_key"]
    tenant_key  = ctx["tenant_key"]
    model_name  = ctx["model"] or "doubao-seed-2-0-pro-260215"

    await _ingest_uploaded_images(
        c,
        tenant_key=tenant_key,
        session_key=session_key,
        origin_session_key=ctx.get("origin_session_key"),
        media=ctx["media"],
        message_id=None,
        query=message,
    )

    chat_id    = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created_ts = int(time.time())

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

    async def _event_stream():
        yield _chunk({"role": "assistant"}).encode()
        task = asyncio.create_task(
            _run_turn(c, session_key, tenant_key, message, queue,
                      on_text=on_text, on_done=on_done, on_error=on_error,
                      media=ctx["media"],
                      device_id=ctx.get("device_id"), device_code=ctx.get("device_code"),
                      origin_session_key=ctx.get("origin_session_key"))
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

    return StreamingResponse(_event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)
