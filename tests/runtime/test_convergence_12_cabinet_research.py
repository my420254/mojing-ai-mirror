"""工单 12 TDD：护肤柜调研环境变量对齐、识图 /api/v2/cabinet/recognize 与本地 RAG 兜底。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from Mojing.runtime.executors.skincare_cabinet import make_cabinet_product_research_executor
from Mojing.runtime.task_protocol import TaskEnvelope


def _make_task(*, brand: str, product_name: str, image_url: str = "") -> TaskEnvelope:
    return TaskEnvelope(
        task_id="task-cab-12",
        task_type="cabinet_product_research",
        stream="cabinet_product_research",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        scope_key="cab:s1",
        payload={
            "brand": brand,
            "product_name": product_name,
            "image_url": image_url,
        },
    )


@pytest.mark.asyncio
async def test_cabinet_research_uses_service_env_and_recognize_for_image(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKINVAULT_BASE_URL", raising=False)
    monkeypatch.setenv("SKINVAULT_SERVICE_BASE_URL", "https://skinvault-test.example.com")

    called_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, *, content: bytes = b"", json_data: dict | None = None):
            self.status_code = status_code
            self.content = content
            self._json = json_data or {}

        def json(self) -> dict:
            return self._json

    class _FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, **kwargs):
            called_urls.append(f"GET {url}")
            assert "/products/search" not in url
            return _FakeResp(200, content=b"fake-jpg-bytes")

        async def post(self, url: str, **kwargs):
            called_urls.append(f"POST {url}")
            return _FakeResp(
                200,
                content=b"{}",
                json_data={
                    "data": {
                        "brand": "INTO YOU",
                        "productName": "女主角唇泥",
                        "category": "唇釉",
                        "efficacyTags": ["显色", "雾面"],
                        "coreIngredients": ["聚二甲基硅氧烷", "二氧化钛"],
                    }
                },
            )

    svc = MagicMock()
    svc._db = None
    svc.save_researched_product = AsyncMock(return_value="prod_123")

    with patch("Mojing.runtime.executors.skincare_cabinet.httpx.AsyncClient", _FakeClient):
        execute = make_cabinet_product_research_executor(skincare_cabinet_service=svc)
        res = await execute(
            _make_task(
                brand="INTO YOU",
                product_name="唇泥",
                image_url="https://cdn.example.com/lip.jpg",
            )
        )

    assert res.status == "succeeded"
    assert any(u == "POST https://skinvault-test.example.com/api/v2/cabinet/recognize" for u in called_urls)
    assert not any("/products/search" in u for u in called_urls)
    svc.save_researched_product.assert_awaited_once()
    kwargs = svc.save_researched_product.call_args.kwargs
    assert kwargs["core_ingredients"] == ["聚二甲基硅氧烷", "二氧化钛"]


@pytest.mark.asyncio
async def test_cabinet_research_text_only_uses_local_rag_when_matched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKINVAULT_BASE_URL", raising=False)
    monkeypatch.delenv("SKINVAULT_SERVICE_BASE_URL", raising=False)

    fake_chunk = SimpleNamespace(
        doc_id="kb_pharm_06",
        category="ingredient_pharmacology",
        title="玻色因（羟丙基四氢吡喃三醇）抗老面霜机制",
        content="核心抗老成分玻色因促进胶原蛋白生成。",
        metadata={"ingredients": ["玻色因", "羟丙基四氢吡喃三醇"], "risk": "low"},
        score=4.5,
    )

    svc = MagicMock()
    svc._db = object()
    svc.save_researched_product = AsyncMock(return_value="prod_456")

    with patch(
        "Mojing.rag.skinvault_retriever.SkinVaultRetriever.search",
        AsyncMock(return_value=[fake_chunk]),
    ):
        execute = make_cabinet_product_research_executor(skincare_cabinet_service=svc)
        res = await execute(_make_task(brand="赫莲娜", product_name="黑绷带玻色因面霜"))

    assert res.status == "succeeded"
    svc.save_researched_product.assert_awaited_once()
    assert "玻色因" in svc.save_researched_product.call_args.kwargs["core_ingredients"]


@pytest.mark.asyncio
async def test_cabinet_research_text_only_fails_honestly_when_unmatched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKINVAULT_BASE_URL", raising=False)
    monkeypatch.delenv("SKINVAULT_SERVICE_BASE_URL", raising=False)

    svc = MagicMock()
    svc._db = object()
    svc.save_researched_product = AsyncMock(return_value="prod_999")

    with patch(
        "Mojing.rag.skinvault_retriever.SkinVaultRetriever.search",
        AsyncMock(return_value=[]),
    ):
        execute = make_cabinet_product_research_executor(skincare_cabinet_service=svc)
        res = await execute(_make_task(brand="香奈儿", product_name="口红"))

    assert res.status == "failed"
    assert res.error == "product_not_found"
    svc.save_researched_product.assert_not_awaited()
