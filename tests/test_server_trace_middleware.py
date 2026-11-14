"""Unit tests for FastAPI trace header middleware."""

from __future__ import annotations

import unittest
from starlette.testclient import TestClient

from Mojing.api.server import app


class ServerTraceMiddlewareTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_echoes_explicit_x_trace_id(self) -> None:
        resp = self.client.get("/health", headers={"X-Trace-Id": "req-trace-999"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Trace-Id"), "req-trace-999")

    def test_parses_and_echoes_w3c_traceparent(self) -> None:
        valid_parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
        resp = self.client.get("/health", headers={"traceparent": valid_parent})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Trace-Id"), "4bf92f3577b34da6a3ce929d0e0e4736")

    def test_generates_new_trace_id_when_omitted(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        tid = resp.headers.get("X-Trace-Id")
        self.assertIsNotNone(tid)
        self.assertEqual(len(tid or ""), 32)

    def test_rejects_all_zero_invalid_traceparent(self) -> None:
        invalid_parent = "00-00000000000000000000000000000000-00f067aa0ba902b7-01"
        resp = self.client.get("/health", headers={"traceparent": invalid_parent})
        self.assertEqual(resp.status_code, 200)
        tid = resp.headers.get("X-Trace-Id")
        self.assertIsNotNone(tid)
        self.assertNotEqual(tid, "0" * 32)
        self.assertEqual(len(tid or ""), 32)


if __name__ == "__main__":
    unittest.main()
