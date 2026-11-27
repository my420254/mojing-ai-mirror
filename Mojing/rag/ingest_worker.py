"""独立异步个人文档入库消费 Worker(''Mojing.rag.ingest_worker'')。

在有界后台工作协程池中完成 PDF/DOCX/Markdown/TXT 文档解析、父子分块切分与
''BAAI/bge-m3'' 向量编码，确保繁重的文档处理绝不阻塞 HTTP/WebSocket 实时对话回合。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger
from tenacity import AsyncRetrying, stop_after_attempt, wait_exponential

from Mojing.rag.doc_ingestion import aparse_document, chunk_document_parent_child
from Mojing.rag.personal_rag_store import PersonalRagStore

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 50
INGEST_TIMEOUT_S = 120.0


@dataclass
class IngestJobStatus:
    """单次异步个人文档解析入库任务的生命周期状态记录。"""

    doc_id: str
    tenant_key: str
    doc_name: str
    status: str
    chunk_count: int = 0
    error: str | None = None
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass(frozen=True)
class _IngestJob:
    doc_id: str
    tenant_key: str
    file_path: Path
    doc_name: str
    source_type: str = "personal_doc"
    cleanup_file: bool = False


class PersonalDocIngestWorker:
    """集成有界异步队列与工作协程池的文档入库管理器，支持 tenacity 重试、超时保护与级联删除。"""

    def __init__(
        self,
        store: PersonalRagStore,
        *,
        concurrency: int = 2,
        queue_maxsize: int = 128,
        max_file_bytes: int = MAX_FILE_BYTES,
        max_pages: int = MAX_PAGES,
        timeout_s: float = INGEST_TIMEOUT_S,
        document_repo: Any | None = None,
        dream_wakeup: Any | None = None,
    ) -> None:
        self._store = store
        self._document_repo = document_repo
        self._dream_wakeup = dream_wakeup
        self._concurrency = max(1, int(concurrency))
        self._queue: asyncio.Queue[_IngestJob] = asyncio.Queue(
            maxsize=max(1, int(queue_maxsize))
        )
        self._max_file_bytes = max_file_bytes
        self._max_pages = max_pages
        self._timeout_s = timeout_s
        self._statuses: dict[tuple[str, str], IngestJobStatus] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        for idx in range(self._concurrency):
            self._tasks.append(
                asyncio.create_task(self._worker_loop(), name=f"mojing-ingest-{idx}")
            )

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def validate_file(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            raise FileNotFoundError(f"Document not found: {file_path}")
        size = file_path.stat().st_size
        if size > self._max_file_bytes:
            raise ValueError(
                f"File exceeds {self._max_file_bytes // (1024 * 1024)}MB limit ({size} bytes)"
            )
        if file_path.suffix.lower() == ".pdf":
            try:
                import pypdf

                reader = pypdf.PdfReader(str(file_path))
                if len(reader.pages) > self._max_pages:
                    raise ValueError(
                        f"PDF exceeds {self._max_pages} pages limit ({len(reader.pages)} pages)"
                    )
            except ValueError:
                raise
            except Exception as exc:
                logger.warning("pdf page preflight skipped for {}: {}", file_path.name, exc)

    async def enqueue(
        self,
        *,
        tenant_key: str,
        doc_id: str,
        file_path: str | Path,
        doc_name: str | None = None,
        source_type: str = "personal_doc",
        cleanup_file: bool = True,
    ) -> IngestJobStatus:
        path = Path(file_path)
        self.validate_file(path)
        name = doc_name or path.name
        status = IngestJobStatus(
            doc_id=doc_id,
            tenant_key=tenant_key,
            doc_name=name,
            status="pending",
        )
        self._statuses[(tenant_key, doc_id)] = status
        await self._queue.put(
            _IngestJob(
                doc_id=doc_id,
                tenant_key=tenant_key,
                file_path=path,
                doc_name=name,
                source_type=source_type,
                cleanup_file=cleanup_file,
            )
        )
        return status

    def get_status(self, *, tenant_key: str, doc_id: str) -> IngestJobStatus | None:
        return self._statuses.get((tenant_key, doc_id))

    async def process_job(self, job: _IngestJob) -> IngestJobStatus:
        """带超时约束与 tenacity 自动重试的单个文档入库任务执行入口。"""
        key = (job.tenant_key, job.doc_id)
        self._statuses[key] = IngestJobStatus(
            doc_id=job.doc_id,
            tenant_key=job.tenant_key,
            doc_name=job.doc_name,
            status="processing",
        )
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=0.5, min=0.5, max=4.0),
                reraise=True,
            ):
                with attempt:
                    parsed = await asyncio.wait_for(
                        aparse_document(job.file_path, doc_id=job.doc_id),
                        timeout=self._timeout_s,
                    )
                    chunks = await asyncio.to_thread(
                        chunk_document_parent_child, parsed
                    )
                    count = await asyncio.wait_for(
                        self._store.upsert_document_chunks(
                            tenant_key=job.tenant_key,
                            chunks=chunks,
                            source_type=job.source_type,
                        ),
                        timeout=self._timeout_s,
                    )
                    if self._document_repo is not None and job.source_type == "personal_doc":
                        from Mojing.storage.document_repo import (
                            sync_personal_doc_to_user_md,
                        )

                        full_text = str(
                            getattr(parsed, "markdown", "")
                            or getattr(parsed, "text", "")
                            or ""
                        ) or "\n".join(
                            str(
                                getattr(c, "parent_content", "")
                                or getattr(c, "child_content", "")
                                or getattr(c, "text", "")
                                or ""
                            )
                            for c in chunks
                        )
                        existing_user_md = (
                            await self._document_repo.get(job.tenant_key, "USER.md")
                            or ""
                        )
                        updated_user_md = sync_personal_doc_to_user_md(
                            existing_user_md,
                            doc_id=job.doc_id,
                            doc_text=full_text,
                        )
                        if updated_user_md != existing_user_md:
                            await self._document_repo.set(
                                job.tenant_key,
                                "USER.md",
                                updated_user_md,
                                change_source="personal_doc_ingest",
                                source_task_id=job.doc_id,
                                change_summary=f"sync contraindications from {job.doc_name}",
                            )
                    if self._dream_wakeup is not None and hasattr(
                        self._dream_wakeup, "emit_business_signal"
                    ):
                        try:
                            await self._dream_wakeup.emit_business_signal(
                                tenant_key=job.tenant_key,
                                signal_type="personal_doc_ingested",
                                source_id=job.doc_id,
                                reason=f"personal doc ingested: {job.doc_name}",
                            )
                        except Exception as exc:
                            logger.warning(
                                "dream wakeup after personal_doc ingest failed doc_id={}: {}",
                                job.doc_id,
                                exc,
                            )
                    ready = IngestJobStatus(
                        doc_id=job.doc_id,
                        tenant_key=job.tenant_key,
                        doc_name=job.doc_name,
                        status="ready",
                        chunk_count=count,
                    )
                    self._statuses[key] = ready
                    return ready
        except Exception as exc:
            logger.error(
                "Personal doc ingest failed tenant={} doc_id={} err={}",
                job.tenant_key,
                job.doc_id,
                exc,
            )
            failed = IngestJobStatus(
                doc_id=job.doc_id,
                tenant_key=job.tenant_key,
                doc_name=job.doc_name,
                status="failed",
                error=str(exc),
            )
            self._statuses[key] = failed
            return failed
        finally:
            if job.cleanup_file and job.file_path.exists():
                try:
                    job.file_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(
                        "Failed to cleanup temp uploaded file doc_id={}: {}",
                        job.doc_id,
                        exc,
                    )
        return self._statuses[key]

    def purge_tenant(self, tenant_key: str) -> int:
        """清除指定租户在内存中的全部个人文档异步入库任务状态记录。"""
        clean = str(tenant_key or "").strip()
        if not clean:
            return 0
        keys = [k for k in self._statuses if k[0] == clean]
        for k in keys:
            self._statuses.pop(k, None)
        return len(keys)

    async def delete_doc(
        self, *, tenant_key: str, doc_id: str, file_path: Path | None = None
    ) -> int:
        """从 PostgreSQL 级联删除文档所有分块，清理临时上传文件并标记任务为已删除。"""
        deleted = await self._store.delete_tenant_data(
            tenant_key=tenant_key, doc_id=doc_id
        )
        if self._document_repo is not None:
            from Mojing.storage.document_repo import remove_personal_doc_from_user_md

            existing_user_md = (
                await self._document_repo.get(tenant_key, "USER.md") or ""
            )
            cleaned_user_md = remove_personal_doc_from_user_md(
                existing_user_md, doc_id=doc_id
            )
            if cleaned_user_md != existing_user_md:
                await self._document_repo.set(
                    tenant_key,
                    "USER.md",
                    cleaned_user_md,
                    change_source="personal_doc_delete",
                    source_task_id=doc_id,
                    change_summary=f"cascade remove personal_doc {doc_id}",
                )
        if file_path is not None and file_path.exists():
            try:
                file_path.unlink()
            except OSError as exc:
                logger.warning("Failed to remove uploaded file {}: {}", file_path, exc)
        self._statuses[(tenant_key, doc_id)] = IngestJobStatus(
            doc_id=doc_id,
            tenant_key=tenant_key,
            doc_name=self._statuses.get(
                (tenant_key, doc_id), IngestJobStatus(doc_id, tenant_key, "", "deleted")
            ).doc_name,
            status="deleted",
            chunk_count=0,
        )
        return deleted

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self.process_job(job)
            finally:
                self._queue.task_done()
