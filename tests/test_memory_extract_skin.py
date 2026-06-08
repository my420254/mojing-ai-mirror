import unittest
from datetime import datetime

from Mojing.agent import memory_extract as me


class _Profile:
    def __init__(self, rows):
        self._rows = rows

    async def list_profiles_in_range(self, tenant_key, start, end):
        return self._rows


class _StubMemory:
    def __init__(self):
        self.stored = []  # [(key, content, description, memory_type)]
        self._items = []

    async def retrieve(self, top_k=20):
        return list(self._items)

    async def store(self, key, content, *, description="", metadata=None, memory_type="chitchat"):
        self.stored.append((key, content, description, memory_type))

    async def delete(self, key):
        pass


class TestExtractTrendInjection(unittest.IsolatedAsyncioTestCase):
    async def test_trend_facts_rendered_into_prompt(self) -> None:
        rows = [
            {"created_at": datetime(2026, 5, 20, 9), "signals_json": [
                {"signalCode": "黑头", "severity": "轻度", "locationText": "鼻翼"}]},
            {"created_at": datetime(2026, 6, 2, 9), "signals_json": [
                {"signalCode": "黑头", "severity": "重度", "locationText": "鼻翼"}]},
        ]
        block = me._build_skin_trend_block(_Profile(rows), tenant_key="t1")
        self.assertIn("黑头", await block)

    async def test_skin_action_persists_memory_type(self) -> None:
        mem = _StubMemory()
        action = {
            "action": "create",
            "topic": "皮肤问题",
            "memory_type": "skin",
            "description": "鼻翼黑头先加重后改善",
            "content": "黑头（鼻翼）：\n  5.20 轻度\n  6.2 重度",
        }
        await me._execute_memory_action(action, [], mem, skin_trends=[])
        self.assertEqual(mem.stored[-1][3], "skin")  # memory_type 落库


if __name__ == "__main__":
    unittest.main()
