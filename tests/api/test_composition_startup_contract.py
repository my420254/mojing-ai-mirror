from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _FakeConn:
    async def fetch(self, *args, **kwargs):
        del args, kwargs
        return []

    async def fetchrow(self, *args, **kwargs):
        del args, kwargs
        return None

    async def execute(self, *args, **kwargs):
        del args, kwargs
        return "OK"


class _Acquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *_exc):
        return False


class _FakePG:
    def __init__(self, **_kwargs):
        self._conn = _FakeConn()

    async def open(self):
        return None

    async def connect(self):
        return None

    async def close(self):
        return None

    async def disconnect(self):
        return None

    def acquire(self):
        return _Acquire(self._conn)


class TestCompositionStartupContract(unittest.IsolatedAsyncioTestCase):
    async def test_build_container_wires_mcp_hub_cron_schedule_and_single_writer_skin_diary(self) -> None:
        from Mojing.api.composition.container import build_container

        with (
            patch.dict(os.environ, {"VOLCENGINE_API_KEY": "test-key", "MOJING_EXTERNAL_MCP_URL": ""}, clear=False),
            patch("Mojing.api.composition.infrastructure.PostgresDatabase", _FakePG),
            patch("Mojing.api.composition.infrastructure.ensure_agent_schema", new=AsyncMock(return_value=None)),
        ):
            container = await build_container()
            try:
                reg = container.main_agent.make_tool_registry(tenant_key="u_boot")
                tool_names = set(reg.tool_names)
                self.assertIn("cron_schedule", tool_names)
                self.assertNotIn("cron_add_once", tool_names)
                self.assertIsNotNone(container.mcp_hub)
                from Mojing.services.deep_research import compact_deep_research_content

                compact = compact_deep_research_content({"content_json": {"overview": "ok"}})
                self.assertIn("selected_content_preview", compact)
            finally:
                await container.stop()
                if container.redis_client is not None and hasattr(container.redis_client, "aclose"):
                    await container.redis_client.aclose()


if __name__ == "__main__":
    unittest.main()
