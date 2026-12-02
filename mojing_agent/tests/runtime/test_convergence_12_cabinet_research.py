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
    monkeypatch.delenv("SKINCARE_CABINET_SERVICE_BASE_URL", raising=False)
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
    monkeypatch.delenv("SKINCARE_CABINET_SERVICE_BASE_URL", raising=False)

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
    monkeypatch.delenv("SKINCARE_CABINET_SERVICE_BASE_URL", raising=False)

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


@pytest.mark.asyncio
async def test_research_skincare_product_ignores_consumed_selfie_and_picks_unconsumed_session_image() -> None:
    from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool

    image_repo = MagicMock()
    image_repo.get_latest = AsyncMock(return_value="https://cdn.example.com/selfie.jpg")
    image_repo.get_latest_unconsumed_for_session = AsyncMock(return_value=None)
    submitted_envs: list[object] = []

    async def _submit(env):
        submitted_envs.append(env)
        return "q-1"

    tool = MutateSkincareCabinetTool(
        cabinet_repo=MagicMock(),
        image_repo=image_repo,
        runtime_services=MagicMock(submit_task=_submit),
    )
    res_no_img = await tool.execute(
        action="research_and_add",
        brand="理肤泉",
        product_name="新B5多效修复霜",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        media=None,
    )
    assert res_no_img.ok is True
    assert submitted_envs[0].payload["imageUrl"] == ""
    image_repo.get_latest.assert_not_called()
    image_repo.get_latest_unconsumed_for_session.assert_awaited_once()

    image_repo.get_latest_unconsumed_for_session = AsyncMock(
        return_value="data:image/jpeg;base64,/9j/4AAQ"
    )
    res_with_unconsumed = await tool.execute(
        action="research_and_add",
        brand="理肤泉",
        product_name="新B5多效修复霜",
        tenant_key="11111111-1111-4111-8111-111111111111",
        session_key="main:s1",
        media=None,
    )
    assert res_with_unconsumed.ok is True
    assert submitted_envs[1].payload["imageUrl"] == "data:image/jpeg;base64,/9j/4AAQ"


@pytest.mark.asyncio
async def test_cabinet_research_decodes_base64_image_saves_full_fields_and_cleans_remote_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    monkeypatch.setenv("SKINVAULT_SERVICE_BASE_URL", "https://skinvault-test.example.com")
    raw_b64 = base64.b64encode(b"\xff\xd8\xff\xe0fake-jpeg-data").decode("ascii")
    data_url = f"data:image/jpeg;base64,{raw_b64}"

    posted_files = []
    deleted_urls = []

    class _FakeResp:
        def __init__(self, status_code: int, *, content: bytes = b"{}", json_data: dict | None = None):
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

        async def post(self, url: str, **kwargs):
            posted_files.append((url, kwargs.get("files")))
            return _FakeResp(
                200,
                json_data={
                    "ok": True,
                    "data": {
                        "id": "9988",
                        "brand": "珂润",
                        "product_name": "润浸保湿洁颜泡沫",
                        "category": "洁面",
                        "specifications": "150ml",
                        "commercial_image": "https://img.example.com/curel.jpg",
                        "core_efficacy": ["保湿", "舒缓"],
                        "core_ingredients": ["神经酰胺", "甘草酸二钾"],
                        "risk_ingredients": [{"name": "香精", "desc": "低风险"}],
                    },
                },
            )

        async def delete(self, url: str, **kwargs):
            deleted_urls.append((url, kwargs.get("params")))
            return _FakeResp(200, json_data={"ok": True, "deleted": True})

    svc = MagicMock()
    svc._db = None
    svc.save_researched_product = AsyncMock(return_value="local_prod_1")
    coordinator = MagicMock()
    coordinator.handle_completed = AsyncMock(return_value=None)

    with patch("Mojing.runtime.executors.skincare_cabinet.httpx.AsyncClient", _FakeClient):
        execute = make_cabinet_product_research_executor(
            skincare_cabinet_service=svc,
            completion_coordinator=coordinator,
        )
        res = await execute(
            _make_task(brand="珂润", product_name="润浸保湿洁颜泡沫", image_url=data_url)
        )

    assert res.status == "succeeded"
    assert len(posted_files) == 1
    assert posted_files[0][0] == "https://skinvault-test.example.com/api/v2/cabinet/recognize"
    assert posted_files[0][1]["image"][1] == b"\xff\xd8\xff\xe0fake-jpeg-data"
    save_kw = svc.save_researched_product.call_args.kwargs
    assert save_kw["commercial_image"] == "https://img.example.com/curel.jpg"
    assert save_kw["specifications"] == "150ml"
    assert save_kw["core_ingredients"] == ["神经酰胺", "甘草酸二钾"]
    assert deleted_urls == [
        ("https://skinvault-test.example.com/api/cabinet/products/9988", {"user_id": "11111111-1111-4111-8111-111111111111"})
    ]
    coordinator.handle_completed.assert_awaited_once()


@pytest.mark.asyncio
async def test_cabinet_research_text_only_renders_cjk_card_and_rejects_unrecognized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKINVAULT_SERVICE_BASE_URL", "https://skinvault-test.example.com")
    captured_bytes: list[bytes] = []

    class _FakeResp:
        def __init__(self, status_code: int, json_data: dict):
            self.status_code = status_code
            self.content = b"{}"
            self._json = json_data

        def json(self) -> dict:
            return self._json

    class _FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            captured_bytes.append(kwargs["files"]["image"][1])
            return _FakeResp(200, {"ok": True, "data": {"recognitionStatus": "unrecognized"}})

    svc = MagicMock()
    svc._db = None
    svc.save_researched_product = AsyncMock(return_value="never_saved")

    with patch("Mojing.runtime.executors.skincare_cabinet.httpx.AsyncClient", _FakeClient):
        execute = make_cabinet_product_research_executor(skincare_cabinet_service=svc)
        res = await execute(_make_task(brand="理肤泉", product_name="新B5多效修复霜", image_url=""))

    assert len(captured_bytes) == 1
    assert captured_bytes[0].startswith(b"\xff\xd8\xff")
    assert res.status == "failed"
    assert res.error == "product_not_found"
    svc.save_researched_product.assert_not_awaited()
