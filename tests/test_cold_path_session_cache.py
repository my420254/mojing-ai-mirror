from types import SimpleNamespace

import pytest

from Mojing.agent.cold_path import _llm_complete_cold_path_session
from Mojing.storage.llm_cache_repo import SessionCacheRecord


class _FakeSessionLLM:
    def __init__(self):
        self.config = SimpleNamespace(model="test-lite", thinking=False)
        self.calls = []
        self._n = 0

    async def complete_session(self, **kwargs):
        self.calls.append(kwargs)
        self._n += 1
        return SimpleNamespace(response_id=f"resp_{self._n}", output_text='{"ok": true}')


class _FakeCacheRepo:
    def __init__(self, record=None):
        self.record = record
        self.upserts = []

    async def get_session_cache(self, **kwargs):
        return self.record

    async def upsert_session_cache(self, **kwargs):
        self.upserts.append(kwargs)


@pytest.mark.asyncio
async def test_cold_path_session_cache_starts_new_window():
    llm = _FakeSessionLLM()
    repo = _FakeCacheRepo()

    result = await _llm_complete_cold_path_session(
        llm,
        cache_repo=repo,
        system="system prompt",
        user="dynamic payload",
        prompt_fingerprint="p",
        tenant_key="tenant",
        session_key="main:tenant",
        max_tokens=300,
        window_turns=10,
    )

    assert result == '{"ok": true}'
    assert llm.calls[0]["previous_response_id"] is None
    assert [item["role"] for item in llm.calls[0]["input_items"]] == ["system", "user"]
    assert repo.upserts[0]["response_id"] == "resp_1"
    assert repo.upserts[0]["base_response_id"] == "resp_1"
    assert repo.upserts[0]["turn_count"] == 1


@pytest.mark.asyncio
async def test_cold_path_session_cache_reuses_open_window():
    record = SessionCacheRecord(
        id=1,
        response_id="resp_old",
        base_response_id="resp_base",
        turn_count=2,
        expire_at=None,
        main_consolidated_from=0,
        context_fingerprint=None,
        metadata={},
    )
    llm = _FakeSessionLLM()
    repo = _FakeCacheRepo(record)

    await _llm_complete_cold_path_session(
        llm,
        cache_repo=repo,
        system="system prompt",
        user="dynamic payload",
        prompt_fingerprint="p",
        tenant_key="tenant",
        session_key="main:tenant",
        max_tokens=300,
        window_turns=10,
    )

    assert llm.calls[0]["previous_response_id"] == "resp_old"
    assert [item["role"] for item in llm.calls[0]["input_items"]] == ["user"]
    assert repo.upserts[0]["base_response_id"] == "resp_base"
    assert repo.upserts[0]["turn_count"] == 3


@pytest.mark.asyncio
async def test_cold_path_session_cache_resets_full_window():
    record = SessionCacheRecord(
        id=1,
        response_id="resp_old",
        base_response_id="resp_base",
        turn_count=10,
        expire_at=None,
        main_consolidated_from=0,
        context_fingerprint=None,
        metadata={},
    )
    llm = _FakeSessionLLM()
    repo = _FakeCacheRepo(record)

    await _llm_complete_cold_path_session(
        llm,
        cache_repo=repo,
        system="system prompt",
        user="dynamic payload",
        prompt_fingerprint="p",
        tenant_key="tenant",
        session_key="main:tenant",
        max_tokens=300,
        window_turns=10,
    )

    assert llm.calls[0]["previous_response_id"] is None
    assert [item["role"] for item in llm.calls[0]["input_items"]] == ["system", "user"]
    assert repo.upserts[0]["base_response_id"] == "resp_1"
    assert repo.upserts[0]["turn_count"] == 1
    assert repo.upserts[0]["metadata"]["window_reset"] is True
