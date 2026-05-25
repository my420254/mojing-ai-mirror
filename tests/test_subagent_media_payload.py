"""Tests for subagent post-turn media propagation."""

from __future__ import annotations

import sys
import types
import unittest

try:
    import loguru  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
        info=lambda *_, **__: None,
        debug=lambda *_, **__: None,
        warning=lambda *_, **__: None,
        error=lambda *_, **__: None,
    )))

try:
    import aiomysql  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault(
        "aiomysql",
        types.SimpleNamespace(
            create_pool=None,
            Pool=object,
            pool=types.SimpleNamespace(_PoolConnectionContextManager=object),
        ),
    )

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.harness.hooks import TurnContext
from simpleclaw.subagent.base import SubagentBase
from simpleclaw.tools.registry import ToolRegistry
from Mojing.storage.subagent_store import SubagentStore


class _FakeRuntime:
    def __init__(self) -> None:
        self.tasks = []

    async def submit_task(self, task):
        self.tasks.append(task)
        return f"q-{len(self.tasks)}"


class _FakeSubagent(SubagentBase):
    name = "fake_subagent"

    def session_key_for(self, tenant_key: str) -> str:
        return f"fake:{tenant_key}"

    def matches(self, session_key: str) -> bool:
        return session_key.startswith("fake:")

    async def make_context_builder(self, tenant_key: str) -> ContextBuilder:
        return ContextBuilder([], tenant_key=tenant_key)

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        del tenant_key
        return ToolRegistry()

    def make_postprocess_hook(self):
        return object()

    def make_cold_path_hook(self):
        return object()


class SubagentMediaPayloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_post_turn_tasks_include_original_media(self) -> None:
        runtime = _FakeRuntime()
        subagent = _FakeSubagent()
        store = SubagentStore(
            llm=None,  # type: ignore[arg-type]
            subagents=[subagent],
            session_repo=None,  # type: ignore[arg-type]
            session_store=None,  # type: ignore[arg-type]
            postprocess_runtime=runtime,  # type: ignore[arg-type]
        )

        await store._enqueue_post_turn_tasks(  # noqa: SLF001 - targeted regression test
            subagent,
            TurnContext(
                tenant_key="tenant-1",
                session_key="fake:tenant-1",
                user_message="我重拍了",
                assistant_reply="收到新照片",
                media=["image-url-1"],
            ),
        )

        self.assertEqual(len(runtime.tasks), 1)
        for task in runtime.tasks:
            self.assertEqual(task.payload["media"], ["image-url-1"])
        self.assertEqual(runtime.tasks[0].task_type, "fake_subagent_postprocess")


if __name__ == "__main__":
    unittest.main()
