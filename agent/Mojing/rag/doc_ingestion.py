"""基于 Docling 与 LlamaIndex 父子分块（Parent-Child Chunking）的复杂文档解析入库模块。"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger


@dataclass(frozen=True)
class ParsedDocument:
    """Docling 文档转换后的结构化输出载体（正文 Markdown 与提取的表格列表）。"""

    doc_id: str
    doc_name: str
    markdown: str
    page_count: int = 1
    table_count: int = 0
    parse_ms: float = 0.0
    parser_backend: str = "docling"
    ocr_used: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParentChildChunk:
    """子索引分块单元（Child Chunk），关联至完整的父章节（Parent Section）或完整 Markdown 表格。"""

    chunk_id: str
    doc_id: str
    doc_name: str
    parent_id: str
    section_path: str
    chunk_type: str  # 分块类型："table"（表格）或 "text"（正文段落）
    child_content: str
    parent_content: str
    metadata: dict[str, Any] = field(default_factory=dict)


def _stable_id(*parts: str) -> str:
    raw = "|".join(str(p or "") for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _has_markdown_table(text: str) -> bool:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return any("|" in ln and "---" in ln for ln in lines)


def compute_file_sha256(file_path: str | Path) -> str:
    """按有界内存分块流式计算文件的 SHA-256 十六进制摘要，用于去重与完整性校验。"""
    path = Path(file_path).expanduser().resolve()
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _parse_docx_with_python_docx(path: Path) -> tuple[str, int]:
    """当 Docling 解析 DOCX 失败时，降级使用 python-docx 提取段落文本与 Markdown 表格。"""
    from docx import Document as DocxDocument

    doc = DocxDocument(str(path))
    parts: list[str] = []
    for p in doc.paragraphs:
        txt = (p.text or "").strip()
        if not txt:
            continue
        style_name = (getattr(p.style, "name", "") or "").lower()
        if style_name.startswith("heading"):
            level = 2
            for ch in style_name:
                if ch.isdigit():
                    level = max(1, min(int(ch), 6))
                    break
            parts.append(f"{'#' * level} {txt}")
        else:
            parts.append(txt)

    table_count = 0
    for tbl in doc.tables:
        rows_md: list[str] = []
        for r_idx, row in enumerate(tbl.rows):
            cells = [" ".join((c.text or "").split()).replace("|", "\\|") for c in row.cells]
            if not any(cells):
                continue
            rows_md.append("| " + " | ".join(cells) + " |")
            if r_idx == 0:
                rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
        if rows_md:
            table_count += 1
            parts.append("\n".join(rows_md))

    return "\n\n".join(parts).strip(), table_count


def _parse_image_with_vlm_or_ocr(path: Path) -> str:
    """校验上传图片清晰度，并通过 Docling OCR 或火山引擎视觉大模型（VLM）提取测肤报告文本与表格。"""
    import base64
    import os
    import httpx
    from PIL import Image

    with Image.open(path) as img:
        w, h = img.size
        if min(w, h) < 160:
            raise ValueError(f"上传图片分辨率过低（{w}x{h}），无法清晰辨认报告文字，请重新上传清晰图片")

    try:
        res = _get_docling_converter(True).convert(str(path))
        md = (res.document.export_to_markdown() or "").strip()
        if len(md) >= 60:
            return f"# 图片皮肤档案提取（{path.name}）\n\n{md}"
    except Exception as exc:
        logger.warning("docling image extraction failed file={}: {}", path.name, exc)

    api_key = (
        os.getenv("VOLCENGINE_HOOK_API_KEY")
        or os.getenv("VOLCENGINE_MAIN_API_KEY")
        or ""
    ).strip()
    api_base = (
        os.getenv("VOLCENGINE_API_BASE")
        or "https://ark.cn-beijing.volces.com/api/v3"
    ).strip().rstrip("/")
    model = (
        os.getenv("VOLCENGINE_HOOK_MODEL")
        or os.getenv("VOLCENGINE_MODEL")
        or "doubao-seed-2-0-lite-260428"
    ).strip()
    if not api_key:
        raise RuntimeError("未配置视觉识别密钥且本地 OCR 未提取到有效报告内容")

    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是面部皮肤档案与报告表格提取助手。请将用户上传的面部皮肤检测单、"
                    "化妆品斑贴过敏报告或护肤品成分表图片完整转换为结构化 Markdown（保留表头与表格行列）。"
                    "若图片中某处文字或数值模糊无法看清，必须标注 `[模糊无法辨认]`，严禁猜测或编造。"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"请提取文件 `{path.name}` 中的完整报告文字与表格："},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ],
        "temperature": 0.1,
        "max_tokens": 2048,
    }
    with httpx.Client(timeout=45.0, trust_env=False) as client:
        resp = client.post(
            f"{api_base}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"图片档案视觉提取失败: status={resp.status_code} {resp.text[:200]}")
        content = (
            ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content")
            or ""
        ).strip()
    if not content:
        raise RuntimeError("未能从图片中提取到有效的面部报告内容")
    return f"# 图片皮肤档案提取（{path.name}）\n\n{content}"


_CONVERTERS: dict[bool, Any] = {}


def _get_docling_converter(enable_ocr: bool):
    """按 OCR 模式缓存重量级的 Docling DocumentConverter 实例，避免重复加载模型权重。"""
    if enable_ocr not in _CONVERTERS:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        pdf_opts = PdfPipelineOptions(do_ocr=enable_ocr, do_table_structure=True)
        _CONVERTERS[enable_ocr] = DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_opts),
            }
        )
    return _CONVERTERS[enable_ocr]


def parse_document_sync(
    file_path: str | Path,
    *,
    doc_id: str | None = None,
    enable_ocr_fallback: bool = True,
) -> ParsedDocument:
    """使用 IBM Docling 解析 PDF/DOCX/Markdown，支持原生电子档快路径解析与 OCR 降级兜底。"""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Document not found: {path}")

    resolved_doc_id = doc_id or _stable_id(path.name, str(path.stat().st_size))
    t0 = time.perf_counter()

    if path.suffix.lower() in {".md", ".txt", ".markdown"}:
        md = path.read_text(encoding="utf-8")
        return ParsedDocument(
            doc_id=resolved_doc_id,
            doc_name=path.name,
            markdown=md,
            page_count=1,
            table_count=md.count("|---"),
            parse_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            parser_backend="markdown_direct",
            ocr_used=False,
        )

    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
        markdown = _parse_image_with_vlm_or_ocr(path)
        return ParsedDocument(
            doc_id=resolved_doc_id,
            doc_name=path.name,
            markdown=markdown,
            page_count=1,
            table_count=markdown.count("|---"),
            parse_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            parser_backend="image_vlm_ocr",
            ocr_used=True,
        )

    if path.suffix.lower() == ".docx":
        try:
            result = _get_docling_converter(False).convert(str(path))
            doc = result.document
            markdown = doc.export_to_markdown() or ""
            pages = getattr(doc, "pages", None)
            page_count = len(pages) if pages is not None else 1
            tables = getattr(doc, "tables", None)
            table_count = len(tables) if tables is not None else markdown.count("|---")
            return ParsedDocument(
                doc_id=resolved_doc_id,
                doc_name=path.name,
                markdown=markdown,
                page_count=max(1, int(page_count)),
                table_count=int(table_count),
                parse_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                parser_backend="docling",
                ocr_used=False,
            )
        except Exception as exc:
            from loguru import logger

            logger.warning("Docling DOCX parse failed for {}, using python-docx fallback: {}", path.name, exc)
            markdown, table_count = _parse_docx_with_python_docx(path)
            return ParsedDocument(
                doc_id=resolved_doc_id,
                doc_name=path.name,
                markdown=markdown,
                page_count=1,
                table_count=table_count,
                parse_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                parser_backend="python_docx_fallback",
                ocr_used=False,
            )

    result = _get_docling_converter(False).convert(str(path))
    doc = result.document
    markdown = doc.export_to_markdown() or ""
    ocr_used = False

    if (
        enable_ocr_fallback
        and path.suffix.lower() == ".pdf"
        and len(markdown.strip()) < 40
    ):
        result = _get_docling_converter(True).convert(str(path))
        doc = result.document
        markdown = doc.export_to_markdown() or ""
        ocr_used = True

    pages = getattr(doc, "pages", None)
    page_count = len(pages) if pages is not None else 1
    tables = getattr(doc, "tables", None)
    table_count = len(tables) if tables is not None else markdown.count("|---")

    return ParsedDocument(
        doc_id=resolved_doc_id,
        doc_name=path.name,
        markdown=markdown,
        page_count=max(1, int(page_count)),
        table_count=int(table_count),
        parse_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        parser_backend="docling",
        ocr_used=ocr_used,
    )


async def aparse_document(
    file_path: str | Path,
    *,
    doc_id: str | None = None,
    enable_ocr_fallback: bool = True,
) -> ParsedDocument:
    """异步包装器：将 CPU 密集型的 Docling 解析卸载到工作线程池执行，避免阻塞事件循环。"""
    return await asyncio.to_thread(
        parse_document_sync,
        file_path,
        doc_id=doc_id,
        enable_ocr_fallback=enable_ocr_fallback,
    )


def _extract_markdown_table_header(parent_text: str) -> str:
    """若 ``parent_text`` 包含 Markdown 表格，则提取其表头与分隔行（`| col | ...\\n| --- | ...`）。"""
    lines = [ln.rstrip() for ln in str(parent_text or "").splitlines()]
    for idx in range(len(lines) - 1):
        hdr = lines[idx].strip()
        sep = lines[idx + 1].strip()
        if "|" in hdr and "|" in sep and "---" in sep:
            return f"{hdr}\n{sep}"
    return ""


def _inject_contextual_header(
    text: str,
    *,
    doc_name: str,
    section_path: str,
    doc_date: str = "",
    table_header: str = "",
) -> str:
    body = str(text or "").strip()
    if table_header and not re.search(r"\|\s*:?-{3,}", body):
        if body.startswith("|\n"):
            body = body[2:].lstrip()
        body = f"{table_header}\n{body}"
    parts = [p for p in (doc_name.strip(), section_path.strip(), doc_date.strip()) if p]
    header = f"[{' | '.join(parts)}]" if parts else ""
    if header and not body.startswith(f"[{doc_name.strip()}"):
        return f"{header}\n{body}"
    return body


def chunk_document_parent_child(
    parsed: ParsedDocument,
    *,
    child_chunk_size: int = 360,
    child_chunk_overlap: int = 48,
    doc_type: str = "medical_report",
) -> list[ParentChildChunk]:
    """基于 LlamaIndex ``MarkdownNodeParser`` 与 ``SentenceSplitter`` 执行父子层级分块切分。"""
    from llama_index.core import Document
    from llama_index.core.node_parser import MarkdownNodeParser, SentenceSplitter

    if not parsed.markdown.strip():
        return []

    doc_date = str(
        (parsed.metadata or {}).get("report_date")
        or (parsed.metadata or {}).get("recorded_at")
        or (parsed.metadata or {}).get("date")
        or ""
    ).strip()

    base_doc = Document(
        text=parsed.markdown,
        metadata={
            "doc_id": parsed.doc_id,
            "doc_name": parsed.doc_name,
            "doc_type": doc_type,
            "page_count": parsed.page_count,
            "table_count": parsed.table_count,
            **(parsed.metadata or {}),
        },
    )
    md_parser = MarkdownNodeParser(include_metadata=True, include_prev_next_rel=True)
    parent_nodes = md_parser.get_nodes_from_documents([base_doc])
    if not parent_nodes:
        parent_nodes = [base_doc]

    splitter = SentenceSplitter(
        chunk_size=max(120, int(child_chunk_size)),
        chunk_overlap=max(0, int(child_chunk_overlap)),
    )

    chunks: list[ParentChildChunk] = []
    for p_idx, p_node in enumerate(parent_nodes):
        parent_text = (
            p_node.get_content() if hasattr(p_node, "get_content") else p_node.text
        ).strip()
        if not parent_text:
            continue

        node_meta = dict(getattr(p_node, "metadata", {}) or {})
        section_path = str(
            node_meta.get("header_path") or node_meta.get("Header_1") or parsed.doc_name
        ).strip("/") or parsed.doc_name
        parent_id = _stable_id(parsed.doc_id, f"p{p_idx}", section_path)
        is_table = _has_markdown_table(parent_text)
        table_header = _extract_markdown_table_header(parent_text) if is_table else ""

        if is_table and len(parent_text) <= child_chunk_size * 2:
            child_texts = [parent_text]
        else:
            raw_splits = splitter.split_text(parent_text)
            child_texts = [st.strip() for st in raw_splits if st.strip()]
            if not child_texts:
                child_texts = [parent_text]

        for c_idx, child_text in enumerate(child_texts):
            contextual_child = _inject_contextual_header(
                child_text,
                doc_name=parsed.doc_name,
                section_path=section_path,
                doc_date=doc_date,
                table_header=table_header if c_idx > 0 else "",
            )
            chunk_id = _stable_id(parent_id, f"c{c_idx}")
            chunks.append(
                ParentChildChunk(
                    chunk_id=chunk_id,
                    doc_id=parsed.doc_id,
                    doc_name=parsed.doc_name,
                    parent_id=parent_id,
                    section_path=section_path,
                    chunk_type="table" if is_table else "text",
                    child_content=contextual_child,
                    parent_content=parent_text,
                    metadata={
                        **node_meta,
                        "doc_id": parsed.doc_id,
                        "doc_name": parsed.doc_name,
                        "doc_type": doc_type,
                        "section_path": section_path,
                        "chunk_index": c_idx,
                        "parser_backend": parsed.parser_backend,
                        "parse_ms": parsed.parse_ms,
                    },
                )
            )

    return chunks
