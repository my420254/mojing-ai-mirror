"""Step 1 verification tests: DOCX fallback, SHA-256, RRF weights, small-pool rerank skip & token cap."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from Mojing.infra.llm_obs import render_prometheus
from Mojing.rag.doc_ingestion import ParsedDocument, aparse_document, chunk_document_parent_child, compute_file_sha256
from Mojing.rag.personal_rag_store import PersonalRagHit, PersonalRagStore, _assess_confidence
from Mojing.rag.zh_tokenizer import SegmentedBM25, build_or_tsquery, tokenize_for_tsvector, tokenize_rag_terms

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_docx_docling_failure_falls_back_to_python_docx() -> None:
    fixture = ROOT / "eval" / "datasets" / "personal_reports_eval" / "hard" / "hard_07_pictures_docx.docx"
    assert fixture.exists(), f"Missing fixture: {fixture}"

    digest = compute_file_sha256(fixture)
    assert len(digest) == 64

    parsed = await aparse_document(fixture)
    assert parsed.parser_backend == "python_docx_fallback"
    assert len(parsed.markdown.strip()) > 0


def _make_fake_db(rows: list[dict]) -> MagicMock:
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetch = AsyncMock(return_value=rows)
    conn.fetchval = AsyncMock(return_value=bool(rows))
    acquire_cm = MagicMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=None)
    db = MagicMock()
    db.acquire = MagicMock(return_value=acquire_cm)
    return db


@pytest.mark.asyncio
async def test_personal_rag_skips_rerank_below_200_rows_and_enforces_char_budget() -> None:
    now = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    rows = [
        {
            "chunk_id": "c1",
            "source_type": "personal_doc",
            "doc_id": "d1",
            "doc_name": "体检报告2026.pdf",
            "parent_id": "p1",
            "section_path": "血脂",
            "chunk_type": "table",
            "child_content": "甘油三酯 2.3 mmol/L 参考区间 0.45-1.70",
            "parent_content": "A" * 1800,
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.91,
        },
        {
            "chunk_id": "c2",
            "source_type": "personal_doc",
            "doc_id": "d2",
            "doc_name": "体检报告2025.pdf",
            "parent_id": "p2",
            "section_path": "肝功能",
            "chunk_type": "table",
            "child_content": "谷丙转氨酶 22 U/L 参考区间 7-40",
            "parent_content": "B" * 1800,
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.72,
        },
    ]
    store = PersonalRagStore(_make_fake_db(rows))
    with (
        patch("Mojing.rag.personal_rag_store.aembed_query", new=AsyncMock(return_value=[0.1] * 1024)),
        patch("Mojing.rag.personal_rag_store.arerank_texts", new=AsyncMock(return_value=[0.9, 0.8])) as mock_rerank,
    ):
        res = await store.search(tenant_key="u1", query="甘油三酯是多少", top_k=3, max_total_chars=3000)

    # < 200 rows -> must skip Cross-Encoder rerank
    mock_rerank.assert_not_awaited()
    # 1800 + 1800 > 3000 -> second hit trimmed by char budget, top-1 preserved with updated_at
    assert len(res.hits) == 1
    assert res.hits[0].doc_name == "体检报告2026.pdf"
    assert res.hits[0].metadata["updated_at"] == now.isoformat()


@pytest.mark.asyncio
async def test_personal_rag_runs_rerank_when_pool_reaches_200_rows() -> None:
    now = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    rows = [
        {
            "chunk_id": f"c{i}",
            "source_type": "personal_doc",
            "doc_id": f"d{i}",
            "doc_name": f"doc_{i}.pdf",
            "parent_id": f"p{i}",
            "section_path": "sec",
            "chunk_type": "text",
            "child_content": f"甘油三酯指标段落 {i}",
            "parent_content": f"完整报告内容 {i}",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.5 + (i * 0.001),
        }
        for i in range(200)
    ]
    store = PersonalRagStore(_make_fake_db(rows))
    with (
        patch("Mojing.rag.personal_rag_store.aembed_query", new=AsyncMock(return_value=[0.1] * 1024)),
        patch("Mojing.rag.personal_rag_store.arerank_texts", new=AsyncMock(return_value=[0.9] * 8)) as mock_rerank,
    ):
        res = await store.search(tenant_key="u1", query="甘油三酯", top_k=3)

    mock_rerank.assert_awaited_once()
    assert len(res.hits) == 3


def test_zh_tokenizer_segments_clinical_terms_and_builds_safe_tsquery() -> None:
    terms = tokenize_rag_terms("谷丙转氨酶 ALT=68 U/L 明显偏高，斑贴检测 MIT(+++)")
    assert "谷丙转氨酶" in terms
    assert "alt" in terms
    assert "68" in terms
    assert "mit" in terms
    ts_str = tokenize_for_tsvector("2026体检.pdf 肝功能 ALT=68")
    assert "alt" in ts_str and "68" in ts_str
    tsq = build_or_tsquery("我今年体检 ALT=68.5, 血压 142/88!")
    # Must contain only PostgreSQL to_tsquery-safe tokens joined by |
    assert "|" in tsq
    for ch in ("/", ".", "!", ",", "(", ")"):
        assert ch not in tsq

    docs = [
        "肝功能指标 谷丙转氨酶 ALT 68 U/L",
        "眼周护理配方 水杨酸与烟酰胺",
    ]
    scores = SegmentedBM25(docs).scores("谷丙转氨酶是多少")
    assert scores[0] > scores[1]

    mixed = tokenize_rag_terms("备孕期严禁口服异维A酸与全脸使用0.5%维A醇，注意补充25-羟基维生素D")
    assert "异维a酸" in mixed
    assert "维a醇" in mixed
    assert "25羟基维生素d" in mixed


def test_contextual_header_and_multiline_table_header_preservation() -> None:
    rows_md = "\n".join(f"| 项目{i} | {i * 10} mg | 参考<{i * 5} |" for i in range(1, 25))
    md = f"## 化验汇总表\n\n| 检测项目 | 结果 | 参考区间 |\n| --- | --- | --- |\n{rows_md}\n"
    parsed = ParsedDocument(
        doc_id="doc-tbl-1",
        doc_name="体检2026.pdf",
        markdown=md,
        metadata={"report_date": "2026-11-01"},
    )
    chunks = chunk_document_parent_child(parsed, child_chunk_size=140, child_chunk_overlap=20)
    assert len(chunks) >= 2
    for ch in chunks:
        assert ch.child_content.startswith("[体检2026.pdf |")
        assert "2026-11-01" in ch.child_content
        assert "| 检测项目 | 结果 | 参考区间 |" in ch.child_content


def test_calibrated_crag_confidence_rejects_out_of_scope_moderate_cosine() -> None:
    ecg_hit = PersonalRagHit(
        chunk_id="c_alt",
        parent_id="p_alt",
        source_type="personal_doc",
        doc_id="d1",
        doc_name="2026年度综合体检报告.pdf",
        section_path="肝功能",
        chunk_type="table",
        content="谷丙转氨酶 ALT 68 U/L，谷草转氨酶 AST 52 U/L",
        matched_child="谷丙转氨酶 ALT 68",
        rrf_score=0.04,
        vec_score=0.4524,
        bm25_score=0.0,
    )
    assert _assess_confidence([ecg_hit], query="心电图窦性心律ST段压低多少毫伏") == "low"

    creatinine_hit = PersonalRagHit(
        chunk_id="c_other",
        parent_id="p_other",
        source_type="personal_doc",
        doc_id="d2",
        doc_name="2026年度综合体检报告.pdf",
        section_path="性激素六项",
        chunk_type="table",
        content="睾酮 2.45 nmol/L，泌乳素 18.2",
        matched_child="睾酮 2.45",
        rrf_score=0.045,
        vec_score=0.5778,
        bm25_score=0.0,
    )
    assert _assess_confidence([creatinine_hit], query="血清肌酐 320 严重肾功能异常") == "low"

    dxa_hit = PersonalRagHit(
        chunk_id="c_dxa_miss",
        parent_id="p_dxa_miss",
        source_type="personal_doc",
        doc_id="d3",
        doc_name="stress_2024_2026_三年体检汇总.pdf",
        section_path="常规检查",
        chunk_type="table",
        content="眼科眼底正常，口腔牙科检查与心电图窦性心律正常",
        matched_child="检测结果与报告摘要",
        rrf_score=0.042,
        vec_score=0.5463,
        bm25_score=0.0,
    )
    assert _assess_confidence([dxa_hit], query="我双能X线骨密度 DXA 腰椎 T 值检测结果是多少？") == "low"

    valid_hit = PersonalRagHit(
        chunk_id="c_alt_ok",
        parent_id="p_alt_ok",
        source_type="personal_doc",
        doc_id="d1",
        doc_name="2026年度综合体检报告.pdf",
        section_path="肝功能",
        chunk_type="table",
        content="谷丙转氨酶 ALT 68 U/L，谷草转氨酶 AST 52 U/L",
        matched_child="谷丙转氨酶 ALT 68 U/L",
        rrf_score=0.06,
        vec_score=0.6584,
        bm25_score=1.4,
    )
    assert _assess_confidence([valid_hit], query="体检报告里谷丙转氨酶ALT数值是多少") == "high"


@pytest.mark.asyncio
async def test_adaptive_rerank_skips_clear_high_confidence_winner() -> None:
    now = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    rows = [
        {
            "chunk_id": "c_win",
            "source_type": "personal_doc",
            "doc_id": "d_win",
            "doc_name": "2026体检.pdf",
            "parent_id": "p_win",
            "section_path": "肝功能",
            "chunk_type": "table",
            "child_content": "谷丙转氨酶 ALT 68 U/L 谷草转氨酶 AST 52 U/L",
            "parent_content": "谷丙转氨酶 ALT 68 U/L 谷草转氨酶 AST 52 U/L",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.94,
            "fts_score": 2.5,
            "trgm_score": 0.9,
        }
    ] + [
        {
            "chunk_id": f"c_{i}",
            "source_type": "personal_doc",
            "doc_id": f"d_{i}",
            "doc_name": f"other_{i}.pdf",
            "parent_id": f"p_{i}",
            "section_path": "其他",
            "chunk_type": "text",
            "child_content": f"常规说明段落 {i}",
            "parent_content": f"常规说明段落 {i}",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.25 + i * 0.0001,
            "fts_score": 0.0,
            "trgm_score": 0.0,
        }
        for i in range(200)
    ]
    store = PersonalRagStore(_make_fake_db(rows))
    with (
        patch("Mojing.rag.personal_rag_store.aembed_query", new=AsyncMock(return_value=[0.1] * 1024)),
        patch("Mojing.rag.personal_rag_store.arerank_texts", new=AsyncMock(return_value=[0.5] * 8)) as mock_rerank,
    ):
        res = await store.search(tenant_key="u1", query="谷丙转氨酶 ALT 68", top_k=3)

    mock_rerank.assert_not_awaited()
    assert res.hits[0].chunk_id == "c_win"
    assert res.confidence == "high"
    assert 'outcome="skipped_high_confidence"' in render_prometheus()


def test_cloud_embedder_reuses_per_loop_client_and_lru_cache_across_loops() -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from Mojing.rag import embedder

    embedder.clear_embed_caches()
    vec_a = [0.01] * 1024
    calls = {"count": 0}

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"data": [{"index": 0, "embedding": vec_a}]}

    fake_client = MagicMock()
    fake_client.is_closed = False

    async def _fake_post(*args, **kwargs):
        calls["count"] += 1
        return _FakeResp()

    fake_client.post = AsyncMock(side_effect=_fake_post)

    with (
        patch("httpx.AsyncClient", return_value=fake_client),
        patch.dict("os.environ", {"SILICONFLOW_API_KEY": "sf-test-key"}),
    ):
        # First event loop: cold miss -> 1 HTTP call
        out1 = asyncio.run(embedder.aembed_query("皮肤保湿问题"))
        # Same text in a brand-new event loop -> hits LRU cache cleanly, 0 HTTP calls, no closed-loop error
        out2 = asyncio.run(embedder.aembed_query("皮肤保湿问题"))

    assert out1 == vec_a
    assert out2 == vec_a
    assert calls["count"] == 1
    embedder.clear_embed_caches()


def test_self_query_temporal_facet_extraction_and_evidence_router() -> None:
    from Mojing.evidence.router import route_evidence_query
    from Mojing.rag.query_expander import extract_self_query_constraints, score_self_query_match

    sq_aug = extract_self_query_constraints("温雅琴孕期检测基线和8月日记主要关注什么肤况问题？")
    assert "2026-08" in sq_aug.must_date_tokens
    assert "每日肌肤日记" in sq_aug.facet_tokens
    adj_aug, ok_aug = score_self_query_match(sq_aug, "温雅琴_每日肌肤日记_2026-08-01.md")
    adj_nov, ok_nov = score_self_query_match(sq_aug, "温雅琴_面部皮肤检测_2026-11-16.md")
    assert ok_aug is True and ok_nov is False
    assert adj_aug > adj_nov

    sq_sib = extract_self_query_constraints("杨小镜11月14日下午两点前那份10项深度测肤报告（轻熟肌那次）")
    assert "2026-11-14" in sq_sib.must_date_tokens
    assert "t13:" in sq_sib.time_prefix_tokens
    assert "轻熟肌" in sq_sib.facet_tokens
    adj_m1, _ = score_self_query_match(
        sq_sib,
        "medium_01_skinprocessor_meas_1114_detail.pdf 2026-11-14T13:51:31 轻熟肌 10项面部发现",
    )
    adj_e4, _ = score_self_query_match(
        sq_sib,
        "easy_04_skinprocessor_meas_1114_first.pdf 2026-11-14T13:35:45 年轻肌 首次基线",
    )
    adj_m2, _ = score_self_query_match(
        sq_sib,
        "medium_02_skinprocessor_meas_1116_afternoon.pdf 2026-11-16T17:16:11 年轻肌",
    )
    assert adj_m1 > adj_e4 > adj_m2

    # EvidenceRouter must route lab/diary queries cleanly without hijacking deep_report status queries
    r_lab = route_evidence_query("我去年体检报告里甘油三酯和TSH是多少？")
    assert r_lab.kind == "text_memory"
    assert r_lab.reason == "personal_doc_or_lab_cue"
    r_diary = route_evidence_query("温雅琴8月肌肤日记写了什么？")
    assert r_diary.kind == "text_memory"
    r_deep = route_evidence_query("我的深度报告做好了吗？进度多少？")
    assert r_deep.kind == "none"


@pytest.mark.asyncio
async def test_self_query_sibling_disambiguation_outranks_higher_cosine_distractor() -> None:
    now = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    rows = [
        {
            "chunk_id": "c_1116",
            "source_type": "personal_doc",
            "doc_id": "d_1116",
            "doc_name": "medium_02_skinprocessor_meas_1116_afternoon.pdf",
            "parent_id": "p_1116",
            "section_path": "面部维度",
            "chunk_type": "table",
            "child_content": "检测时间：2026-11-16T17:16:11 年轻肌 Health=85 / Texture=85",
            "parent_content": "2026-11-16T17:16:11 Health=85 Texture=85",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.89,
            "fts_score": 0.6,
            "trgm_score": 0.3,
        },
        {
            "chunk_id": "c_1114_detail",
            "source_type": "personal_doc",
            "doc_id": "d_1114",
            "doc_name": "medium_01_skinprocessor_meas_1114_detail.pdf",
            "parent_id": "p_1114",
            "section_path": "面部维度",
            "chunk_type": "table",
            "child_content": "10项面部发现 检测时间：2026-11-14T13:51:31 轻熟肌 Health=85 / Texture=75",
            "parent_content": "10项面部发现 2026-11-14T13:51:31 轻熟肌 Health=85 Texture=75",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.83,
            "fts_score": 0.8,
            "trgm_score": 0.4,
        },
    ]
    store = PersonalRagStore(_make_fake_db(rows))
    with (
        patch("Mojing.rag.personal_rag_store.aembed_query", new=AsyncMock(return_value=[0.1] * 1024)),
        patch("Mojing.rag.personal_rag_store.arerank_texts", new=AsyncMock(return_value=[0.5, 0.5])),
    ):
        res = await store.search(
            tenant_key="u1",
            query="杨小镜11月14日下午两点前那份10项深度测肤报告（轻熟肌那次）Texture是多少",
            top_k=3,
        )
    assert res.hits[0].doc_name == "medium_01_skinprocessor_meas_1114_detail.pdf"
    assert res.confidence == "high"
