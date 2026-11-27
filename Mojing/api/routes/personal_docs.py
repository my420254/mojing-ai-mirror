"""带租户鉴权的个人皮肤档案 RAG 文档上传、列表、状态查询与级联删除路由。"""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Header, HTTPException, Request, UploadFile
from loguru import logger

from Mojing.rag.ingest_worker import MAX_FILE_BYTES, PersonalDocIngestWorker
from Mojing.rag.personal_rag_store import PersonalRagStore

router = APIRouter(prefix="/agent/personal-docs", tags=["personal-docs"])

_ALLOWED_SUFFIXES = frozenset({".pdf", ".docx", ".md", ".markdown", ".txt", ".jpg", ".jpeg", ".png", ".webp"})
_UPLOAD_DIR = Path(
    os.getenv(
        "MOJING_PERSONAL_DOCS_DIR", Path(tempfile.gettempdir()) / "mojing_personal_docs"
    )
)


def _require_tenant(x_tenant_key: str | None) -> str:
    tkey = str(x_tenant_key or "").strip()
    if not tkey:
        raise HTTPException(status_code=401, detail="X-Tenant-Key header is required")
    return tkey


def _get_store_and_worker(
    request: Request,
) -> tuple[PersonalRagStore, PersonalDocIngestWorker]:
    container = getattr(request.app.state, "container", None)
    db = getattr(container, "db", None) if container is not None else None
    store: PersonalRagStore | None = getattr(
        request.app.state, "personal_rag_store", None
    )
    if store is None:
        store = PersonalRagStore(db)
        request.app.state.personal_rag_store = store
    worker: PersonalDocIngestWorker | None = getattr(
        request.app.state, "ingest_worker", None
    )
    if worker is None:
        from Mojing.storage.document_repo import DocumentRepository

        doc_repo = (
            getattr(container, "doc_repo", None)
            or getattr(container, "document_repo", None)
            if container is not None
            else None
        )
        if doc_repo is None and db is not None:
            doc_repo = DocumentRepository(
                db,
                redis_client=getattr(container, "redis_client", None)
                if container is not None
                else None,
            )
        worker = PersonalDocIngestWorker(
            store,
            document_repo=doc_repo,
            dream_wakeup=getattr(container, "dream_wakeup", None)
            if container is not None
            else None,
        )
        request.app.state.ingest_worker = worker
    return store, worker


@router.post("/upload", status_code=202)
async def upload_personal_doc(
    request: Request,
    file: UploadFile = File(...),
    x_tenant_key: str | None = Header(default=None, alias="X-Tenant-Key"),
) -> dict[str, Any]:
    """校验个人 PDF/DOCX/MD/TXT 文档体积与格式，并将其入队以异步执行切片向量化索引。"""
    tenant_key = _require_tenant(x_tenant_key)
    filename = Path(file.filename or "document.txt").name
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise HTTPException(status_code=400, detail=f"Unsupported file type '{suffix}'")

    raw_bytes = await file.read(MAX_FILE_BYTES + 1)
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)}MB limit",
        )
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty file")

    doc_id = uuid.uuid4().hex[:20]
    tenant_dir = _UPLOAD_DIR / tenant_key
    tenant_dir.mkdir(parents=True, exist_ok=True)
    dest_path = tenant_dir / f"{doc_id}_{filename}"
    dest_path.write_bytes(raw_bytes)

    _, worker = _get_store_and_worker(request)
    await worker.start()
    try:
        status = await worker.enqueue(
            tenant_key=tenant_key,
            doc_id=doc_id,
            file_path=dest_path,
            doc_name=filename,
            cleanup_file=True,
        )
    except ValueError as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info(
        "AUDIT personal_doc_upload tenant={} doc_id={} name={} size={}",
        tenant_key,
        doc_id,
        filename,
        len(raw_bytes),
    )
    return {
        "doc_id": status.doc_id,
        "doc_name": status.doc_name,
        "status": status.status,
    }


@router.get("")
async def list_personal_docs(
    request: Request,
    x_tenant_key: str | None = Header(default=None, alias="X-Tenant-Key"),
) -> dict[str, Any]:
    """查询当前 ''X-Tenant-Key'' 租户名下的全部个人文档及索引状态。"""
    tenant_key = _require_tenant(x_tenant_key)
    store, _ = _get_store_and_worker(request)
    docs = await store.list_tenant_docs(tenant_key=tenant_key)
    return {"tenant_key": tenant_key, "docs": docs}


@router.get("/{doc_id}/status")
async def get_personal_doc_status(
    doc_id: str,
    request: Request,
    x_tenant_key: str | None = Header(default=None, alias="X-Tenant-Key"),
) -> dict[str, Any]:
    """查询指定个人文档的异步解析入库进度与分块索引状态。"""
    tenant_key = _require_tenant(x_tenant_key)
    _, worker = _get_store_and_worker(request)
    status = worker.get_status(tenant_key=tenant_key, doc_id=doc_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Document ingestion job not found")
    return {
        "doc_id": status.doc_id,
        "doc_name": status.doc_name,
        "status": status.status,
        "chunk_count": status.chunk_count,
        "error": status.error,
        "updated_at": status.updated_at,
    }


@router.delete("/{doc_id}")
async def delete_personal_doc(
    doc_id: str,
    request: Request,
    x_tenant_key: str | None = Header(default=None, alias="X-Tenant-Key"),
) -> dict[str, Any]:
    """按 ''X-Tenant-Key'' 与 ''doc_id'' 严格隔离，级联删除个人文档的所有向量分块与本地上传文件。"""
    tenant_key = _require_tenant(x_tenant_key)
    _, worker = _get_store_and_worker(request)
    tenant_dir = _UPLOAD_DIR / tenant_key
    matched_file: Path | None = None
    if tenant_dir.exists():
        for candidate in tenant_dir.glob(f"{doc_id}_*"):
            matched_file = candidate
            break
    deleted = await worker.delete_doc(
        tenant_key=tenant_key, doc_id=doc_id, file_path=matched_file
    )
    return {"doc_id": doc_id, "deleted_chunks": deleted, "status": "deleted"}
