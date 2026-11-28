from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.infra import llm_obs, pii_redactor  # noqa: E402
from Mojing.infra.json_utils import extract_json_object, normalize_status  # noqa: E402
from Mojing.runtime import timing  # noqa: E402


class TestPIIRedactorAndContextVarsRound2(unittest.IsolatedAsyncioTestCase):
    def test_sanitize_outbound_text_and_json_preserve_valid_json_with_diagnosis(self) -> None:
        raw_obj = {
            "note": "临床诊断：玫瑰痤疮；建议修护",
            "phone": "13812345678",
            "latitude": 31.2304,
            "longitude": 121.4737,
            "city": "上海",
        }
        raw_json = json.dumps(raw_obj, ensure_ascii=False)
        sanitized = pii_redactor.sanitize_outbound_json_str(raw_json)
        parsed = json.loads(sanitized)
        self.assertEqual(parsed["city"], "上海")
        self.assertNotIn("13812345678", sanitized)
        self.assertNotIn("玫瑰痤疮", sanitized)
        self.assertNotEqual(parsed["latitude"], 31.2304)
        self.assertNotEqual(parsed["longitude"], 121.4737)

    async def test_contextvars_reset_across_concurrent_tasks_and_exceptions(self) -> None:
        # Clean baseline in current context
        self.assertEqual(timing.elapsed_ms(), -1)
        self.assertEqual(llm_obs.drain_turn(), [])

        async def worker(idx: int, fail: bool) -> None:
            t_tok = timing.mark_turn_start()
            obs_toks = llm_obs.open_turn()
            try:
                llm_obs.record_turn_span(name=f"span-{idx}", duration_ms=1.0)
                await asyncio.sleep(0.005)
                if fail:
                    raise RuntimeError("boom")
            finally:
                llm_obs.close_turn(obs_toks)
                timing.reset_turn_start(t_tok)

        results = await asyncio.gather(
            worker(1, False),
            worker(2, True),
            return_exceptions=True,
        )
        self.assertIsNone(results[0])
        self.assertIsInstance(results[1], RuntimeError)
        # Outer context MUST remain clean (not polluted by inner tasks)
        self.assertEqual(timing.elapsed_ms(), -1)
        self.assertEqual(llm_obs.drain_turn_spans(), [])


@given(
    city=st.text(min_size=1, max_size=20),
    mobile=st.from_regex(r"1[3-9]\d{9}", fullmatch=True),
    diag=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\n;；。"),
        min_size=1,
        max_size=20,
    ),
    lat=st.floats(min_value=-90.0, max_value=90.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=40)
def test_property_sanitize_outbound_json_always_valid(
    city: str, mobile: str, diag: str, lat: float
) -> None:
    payload = {
        "city": city,
        "summary": f"临床诊断：{diag} 手机{mobile}",
        "latitude": round(lat, 5),
    }
    raw = json.dumps(payload, ensure_ascii=False)
    cleaned = pii_redactor.sanitize_outbound_json_str(raw)
    parsed = json.loads(cleaned)
    assert set(parsed.keys()) == {"city", "summary", "latitude"}
    assert mobile not in cleaned


@given(status=st.text(min_size=0, max_size=30))
@settings(max_examples=40)
def test_property_normalize_status_idempotent(status: str) -> None:
    once = normalize_status(status, default="queued")
    twice = normalize_status(once, default="queued")
    assert once == twice


@given(
    prefix=st.text(alphabet="abc\n ", min_size=0, max_size=10),
    k=st.text(alphabet="abcdef", min_size=1, max_size=8),
    v=st.integers(min_value=-1000, max_value=1000),
    suffix=st.text(alphabet="xyz\n ", min_size=0, max_size=10),
)
@settings(max_examples=40)
def test_property_extract_json_object_roundtrip(
    prefix: str, k: str, v: int, suffix: str
) -> None:
    raw = f"{prefix}{json.dumps({k: v})}{suffix}"
    assert extract_json_object(raw) == {k: v}
