import unittest

from simpleclaw.memory.base import MemoryItem

from Mojing.storage.memory_repo import AgentMemory, rank_memory_items


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows
        self.executed = []  # [(sql, params)]

    async def execute(self, sql, *params):
        self.executed.append((sql, params))

    async def fetch(self, sql, *params):
        self.executed.append((sql, params))
        return self._rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _FakeDB:
    def __init__(self, rows=None):
        self.conn = _FakeConn(rows or [])

    def acquire(self):
        return _FakeAcquire(self.conn)


class TestMemoryTypeColumn(unittest.IsolatedAsyncioTestCase):
    async def test_store_writes_memory_type(self) -> None:
        db = _FakeDB()
        mem = AgentMemory(db, tenant_key="t1", source="main")
        await mem.store("皮肤问题", "正文", description="描述", memory_type="skin")
        sql, params = db.conn.executed[-1]
        self.assertIn("memory_type", sql)
        self.assertEqual(params[3], "skin")

    async def test_store_defaults_memory_type_chitchat(self) -> None:
        db = _FakeDB()
        mem = AgentMemory(db, tenant_key="t1", source="main")
        await mem.store("工作受委屈", "正文", description="描述")
        sql, params = db.conn.executed[-1]
        self.assertIn("chitchat", params)

    async def test_retrieve_pins_skin_first(self) -> None:
        db = _FakeDB(rows=[{"topic": "皮肤问题", "description": "skin 描述", "content": "skin 正文"}])
        mem = AgentMemory(db, tenant_key="t1", source="main")
        await mem.retrieve(top_k=20)
        select_sql = next(sql for sql, _ in db.conn.executed if "LIMIT" in sql)
        # skin 条目必须在 ORDER BY 里被置顶（不被 LRU 挤出 top_k）
        self.assertIn("memory_type = 'skin'", select_sql)
        self.assertIn("memory_type <> 'record'", select_sql)
        self.assertLess(
            select_sql.index("memory_type = 'skin'"),
            select_sql.index("last_referenced_at"),
        )
        self.assertIn("LIMIT", select_sql)

    async def test_query_reads_the_whole_user_table(self) -> None:
        db = _FakeDB(rows=[{
            "topic": "酒精过敏",
            "description": "对变性乙醇过敏",
            "content": "涂到颧骨会发烫",
            "seen_at": None,
        }])
        mem = AgentMemory(db, tenant_key="t1", source="main")
        await mem.retrieve(query="酒精过敏", top_k=5)
        select_sql = next(sql for sql, _ in db.conn.executed if "COALESCE" in sql)
        self.assertNotIn("LIMIT", select_sql)
        self.assertNotIn("memory_type = 'skin'", select_sql)
        self.assertIn("memory_type <> 'record'", select_sql)

    def test_old_match_outranks_newer_unrelated_rows(self) -> None:
        old = MemoryItem(
            key="酒精过敏",
            description="对变性乙醇过敏",
            content="涂到颧骨五分钟内发烫泛红",
            metadata={"seen_at": "2024-01-01T00:00:00+00:00"},
        )
        noise = [
            MemoryItem(
                key=f"午饭{i}",
                description="今天午饭",
                content="今天午饭吃了面",
                metadata={"seen_at": "2026-11-01T00:00:00+00:00"},
            )
            for i in range(60)
        ]
        ranked = rank_memory_items("我之前对什么过敏", [*noise, old], top_k=3)
        self.assertEqual(ranked[0].key, "酒精过敏")


if __name__ == "__main__":
    unittest.main()
