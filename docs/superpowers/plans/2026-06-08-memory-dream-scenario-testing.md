# memory + dream 场景测试 & 中途操作可观测性 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 in-process 场景 runner 能在数秒内按需触发并跑完 dream，把 memory/dream 的中途操作（ledger 生命周期、dream job、apply/draft、护栏 verdict）实时打进 `.log`，额外产出一个独立的终态快照 `{scenario_id}.memory.md`，并按功能 spec §7 给 MEM04 补 hard 断言、新增 MEM05 专测 dream。

**Architecture:** 全部改动落在 `script/runner/` 与 `script/scenarios/memory/`，外加一处 `Mojing/api/container.py` 的**纯增量 wiring**（暴露已有对象供测试访问，零行为变化）。dream 触发复用 `DreamScheduler.schedule()` + `DreamAdmissionContext(force=True)`（generic policy 已有 `ctx.force` 短路，`simpleclaw/dream/policy.py:78`），不改 `dream_monitor`、不改 generic、不改生产轮询/admission 类。观测器用 monkeypatch+restore，与现有 `memory_watch.py` 对称。

**Tech Stack:** Python 3.11 / asyncio / aiomysql / unittest（`IsolatedAsyncioTestCase` + fake repos，无 MySQL）/ pytest / loguru。

**设计依据:** `docs/superpowers/specs/2026-06-08-memory-dream-scenario-testing-design.md`（本计划的 spec）；功能 spec：`docs/superpowers/specs/2026-06-08-skin-tracking-memory-dream-design.md`。

**TDD 红线说明:** 本计划交付的是**测试 harness**。Task 1–7 的单测应全绿（harness 自身正确）。Task 8–9 的**场景 hard 断言按功能 spec 写、现在会红**（功能由另一 agent 并行实现），这是预期的 TDD 红，不是 harness bug。

---

## 文件结构

| 文件 | 职责 | 动作 |
|---|---|---|
| `Mojing/api/container.py` | 在 `AppContainer` 暴露 `dream_scheduler`、`memory_ledger_repo` | Modify（纯增量 wiring）|
| `script/runner/dream_watch.py` | 包 ledger/dream repo，实时打 `LEDGER`/`DREAM`/`GUARDRAIL` 行 | Create |
| `script/runner/memory_snapshot.py` | 查库 + 渲染终态 `{scenario_id}.memory.md`（纯渲染函数可测）| Create |
| `script/runner/runner.py` | 装 dream_watch、`run_dream_now` action、扩展 `_snapshot`、SCENARIO END 写快照 | Modify |
| `script/runner/assertions.py` | 新增 memory/dream 相关 check 名 | Modify |
| `tests/test_dream_watch.py` | dream_watch 单测 | Create |
| `tests/test_memory_snapshot.py` | 渲染函数单测 | Create |
| `tests/test_runner_dream_assertions.py` | 新 check 名单测 | Create |
| `script/scenarios/memory/MEM04_skin_trend_default_injection.yaml` | 补 hard 断言 | Modify |
| `script/scenarios/memory/MEM05_skin_trend_dream_consolidation.yaml` | dream 端到端场景 | Create |

---

## Task 1: 在 AppContainer 暴露 dream_scheduler + memory_ledger_repo

`run_dream_now`（Task 6）要直接驱动 `dream_scheduler.schedule()` 并读 `memory_ledger_repo`；二者目前是 `build_container()` 的局部变量，未挂到容器。`AppContainer` 注释已写明 repos 暴露是"admin 路由 + 测试需要"，本任务沿用该约定，纯增量。

**Files:**
- Modify: `Mojing/api/container.py`（`AppContainer` dataclass 字段段；`build_container` 的 `return AppContainer(...)`）
- Test: `tests/test_container_exposes_dream.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_container_exposes_dream.py
"""AppContainer 必须暴露 dream_scheduler / memory_ledger_repo 供场景 runner 访问。"""
from __future__ import annotations

import unittest

from Mojing.api.container import AppContainer


class TestContainerExposesDream(unittest.TestCase):
    def test_dream_scheduler_field_present(self) -> None:
        self.assertIn("dream_scheduler", AppContainer.__annotations__)

    def test_memory_ledger_repo_field_present(self) -> None:
        self.assertIn("memory_ledger_repo", AppContainer.__annotations__)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_container_exposes_dream.py -v`
Expected: FAIL — `AssertionError: 'dream_scheduler' not found in ...`

- [ ] **Step 3: Add the dataclass fields**

在 `Mojing/api/container.py` 的 `AppContainer` dataclass，`dream_repo: DreamRepository` 那一行后面加两行（保持在 `worker_tasks` 字段之前，因为带默认值的字段必须在最后）：

```python
    dream_repo: DreamRepository
    dream_scheduler: object  # DreamScheduler
    memory_ledger_repo: MemoryLedgerRepository
```

- [ ] **Step 4: Assign them in the return**

在 `build_container()` 末尾的 `return AppContainer(` 调用里，紧挨 `dream_repo=dream_repo,` 增加：

```python
        dream_repo=dream_repo,
        dream_scheduler=dream_scheduler,
        memory_ledger_repo=memory_ledger_repo,
```

（`dream_scheduler` 与 `memory_ledger_repo` 在 `build_container` 内已是局部变量，分别建于 `DreamScheduler(...)` 与 `MemoryLedgerRepository(db)`。）

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_container_exposes_dream.py -v`
Expected: PASS（2 passed）

- [ ] **Step 6: Commit**

```bash
git add Mojing/api/container.py tests/test_container_exposes_dream.py
git commit -m "feat: expose dream_scheduler + memory_ledger_repo on AppContainer for scenario runner"
```

---

## Task 2: dream_watch.py — 实时观测 ledger / dream / 护栏

与 `script/runner/memory_watch.py` 对称：monkeypatch + restore，按 tenant 过滤，按 turn 指针归属，实时写 `.log`。包三处：
- `MemoryLedgerRepository.update_ledger` → `LEDGER` 行（status/dream_status/关键 metadata）+ `GUARDRAIL` 行（读 `metadata['guardrail']`，由功能方按 spec §4.5 写入；缺失则 `verdict=absent`）。
- `DreamRepository.update_job_status` → `DREAM` 行（job 状态）。
- `DreamRepository.save_artifacts` → `DREAM` 行（artifact draft/applied）。

**Files:**
- Create: `script/runner/dream_watch.py`
- Test: `tests/test_dream_watch.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_dream_watch.py
"""Tests for scenario runner dream watch hooks (no MySQL required)."""
from __future__ import annotations

import unittest

from Mojing.storage.dream_repo import DreamRepository
from Mojing.storage.memory_ledger_repo import MemoryLedgerRepository
from script.runner.dream_watch import DreamWatcher


class _FakeLogger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, message: str) -> None:
        self.lines.append(message)


class _LedgerRecord:
    def __init__(self, ledger_id, tenant_key, status, dream_status, metadata):
        self.ledger_id = ledger_id
        self.tenant_key = tenant_key
        self.status = status
        self.dream_status = dream_status
        self.metadata = metadata


class TestDreamWatch(unittest.IsolatedAsyncioTestCase):
    async def test_ledger_update_logs_lifecycle_and_guardrail(self) -> None:
        log = _FakeLogger()
        watcher = DreamWatcher(log, tenant_key="test_ab12")
        watcher.set_phase("2")

        async def fake_update_ledger(self, ledger_id, **kwargs):
            return _LedgerRecord(
                ledger_id, "test_ab12",
                kwargs.get("status") or "applied",
                kwargs.get("dream_status") or "pending",
                {"guardrail": {"verdict": "reject_line", "rejected": ["T区毛孔"], "checked_lines": 3}},
            )

        original = MemoryLedgerRepository.update_ledger
        MemoryLedgerRepository.update_ledger = fake_update_ledger
        try:
            watcher.install()
            repo = MemoryLedgerRepository.__new__(MemoryLedgerRepository)
            await repo.update_ledger("memledger_x", status="applied", dream_status="pending")
        finally:
            watcher.uninstall()
            MemoryLedgerRepository.update_ledger = original

        joined = "\n".join(log.lines)
        self.assertIn("LEDGER turn=2 ledger=memledger_x", joined)
        self.assertIn("status=applied", joined)
        self.assertIn("GUARDRAIL turn=2 verdict=reject_line", joined)

    async def test_other_tenant_is_ignored(self) -> None:
        log = _FakeLogger()
        watcher = DreamWatcher(log, tenant_key="test_ab12")

        async def fake_update_ledger(self, ledger_id, **kwargs):
            return _LedgerRecord(ledger_id, "test_other", "applied", "pending", {})

        original = MemoryLedgerRepository.update_ledger
        MemoryLedgerRepository.update_ledger = fake_update_ledger
        try:
            watcher.install()
            repo = MemoryLedgerRepository.__new__(MemoryLedgerRepository)
            await repo.update_ledger("memledger_y", status="applied")
        finally:
            watcher.uninstall()
            MemoryLedgerRepository.update_ledger = original

        self.assertEqual(log.lines, [])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_dream_watch.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'script.runner.dream_watch'`

- [ ] **Step 3: Write the implementation**

```python
# script/runner/dream_watch.py
"""Dream 写入监控：场景测试中实时捕获 ledger 生命周期、dream job、护栏 verdict。

与 memory_watch.py 对称：class-level monkeypatch 包
MemoryLedgerRepository.update_ledger 与 DreamRepository.update_job_status /
save_artifacts，按当前 turn 指针归属，立刻写入 {scenario_id}.log。
按 tenant 过滤；卸载后类方法恢复原引用，同进程多场景不串扰。
"""
from __future__ import annotations

from typing import Any, Callable


class DreamWatcher:
    """实时捕获 ledger / dream / 护栏并按 turn 归属打日志。"""

    def __init__(self, logger: Any, tenant_key: str) -> None:
        self._log = logger
        self._tenant_key = tenant_key
        self._phase = "pre"
        self._restores: list[Callable[[], None]] = []

    def set_phase(self, phase: str) -> None:
        """更新当前 turn 指针；runner 在每个 turn / run_dream_now 时调用。"""
        self._phase = phase

    # ------------------------------------------------------------------
    # 安装 / 卸载
    # ------------------------------------------------------------------

    def install(self) -> None:
        from Mojing.storage.dream_repo import DreamRepository
        from Mojing.storage.memory_ledger_repo import MemoryLedgerRepository

        watcher = self
        original_update_ledger = MemoryLedgerRepository.update_ledger
        original_update_job = DreamRepository.update_job_status
        original_save_artifacts = DreamRepository.save_artifacts

        async def wrapped_update_ledger(repo_self, ledger_id, **kwargs):
            record = await original_update_ledger(repo_self, ledger_id, **kwargs)
            if record is not None and getattr(record, "tenant_key", None) == watcher._tenant_key:
                watcher._log_ledger(record)
            return record

        async def wrapped_update_job(repo_self, job_id, status, **kwargs):
            await original_update_job(repo_self, job_id, status, **kwargs)
            job = await repo_self.get_job(job_id)
            if job is not None and getattr(job, "tenant_key", None) == watcher._tenant_key:
                watcher._log.write(
                    f"DREAM turn={watcher._phase} job={job_id} status={status} "
                    f"owner={getattr(job, 'source_id', None)}"
                )

        async def wrapped_save_artifacts(repo_self, artifacts):
            await original_save_artifacts(repo_self, artifacts)
            for art in artifacts:
                if getattr(art, "tenant_key", None) != watcher._tenant_key:
                    continue
                watcher._log.write(
                    f"DREAM turn={watcher._phase} artifact={getattr(art, 'artifact_key', None)} "
                    f"status={getattr(art, 'status', None)}"
                )

        MemoryLedgerRepository.update_ledger = wrapped_update_ledger
        DreamRepository.update_job_status = wrapped_update_job
        DreamRepository.save_artifacts = wrapped_save_artifacts
        self._restores = [
            lambda: setattr(MemoryLedgerRepository, "update_ledger", original_update_ledger),
            lambda: setattr(DreamRepository, "update_job_status", original_update_job),
            lambda: setattr(DreamRepository, "save_artifacts", original_save_artifacts),
        ]

    def uninstall(self) -> None:
        for restore in reversed(self._restores):
            restore()
        self._restores = []

    # ------------------------------------------------------------------
    # 渲染
    # ------------------------------------------------------------------

    def _log_ledger(self, record: Any) -> None:
        self._log.write(
            f"LEDGER turn={self._phase} ledger={record.ledger_id} "
            f"status={getattr(record, 'status', None)} "
            f"dream_status={getattr(record, 'dream_status', None)}"
        )
        metadata = getattr(record, "metadata", None) or {}
        guardrail = metadata.get("guardrail") if isinstance(metadata, dict) else None
        if isinstance(guardrail, dict):
            self._log.write(
                f"GUARDRAIL turn={self._phase} verdict={guardrail.get('verdict')} "
                f"rejected={guardrail.get('rejected')} checked_lines={guardrail.get('checked_lines')}"
            )


def install_dream_watch(logger: Any, *, tenant_key: str) -> DreamWatcher:
    """创建并安装 DreamWatcher；调用方负责在 finally 中 uninstall()。"""
    watcher = DreamWatcher(logger, tenant_key)
    watcher.install()
    return watcher
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_dream_watch.py -v`
Expected: PASS（2 passed）

- [ ] **Step 5: Commit**

```bash
git add script/runner/dream_watch.py tests/test_dream_watch.py
git commit -m "feat: add dream_watch for live ledger/dream/guardrail observation in scenario runner"
```

---

## Task 3: 在 runner 装 dream_watch + phase 指针

`memory_watch` 已在 `_run_scenario_dict` 里 seed 之后安装、finally 卸载、每 turn `set_phase`。dream_watch 完全并列接入；并在 `run_dream_now`（Task 6）期间把两个 watch 的 phase 都设为 `dream`（Task 6 内做）。

**Files:**
- Modify: `script/runner/runner.py`（import 段；`_run_scenario_dict` 的安装/卸载/set_phase 处）

- [ ] **Step 1: 加 import**

在 `from script.runner.memory_watch import install_memory_watch` 下一行加：

```python
from script.runner.dream_watch import install_dream_watch
```

- [ ] **Step 2: 安装 dream_watch**

`_run_scenario_dict` 里，`memory_watch = None` 改为同时声明：

```python
        memory_watch = None
        dream_watch = None
```

在 `memory_watch = install_memory_watch(log, tenant_key=tenant_key)` 紧下一行加：

```python
        dream_watch = install_dream_watch(log, tenant_key=tenant_key)
```

- [ ] **Step 3: 每 turn 同步 phase**

在那段 `if turn.get("scenario_action"): memory_watch.set_phase(...) else: memory_watch.set_phase(str(index))` 里，给 dream_watch 也设同样 phase。改成：

```python
            if turn.get("scenario_action"):
                memory_watch.set_phase(f"{index}:scenario_action")
                dream_watch.set_phase(f"{index}:scenario_action")
            else:
                memory_watch.set_phase(str(index))
                dream_watch.set_phase(str(index))
```

- [ ] **Step 4: after_turns + 卸载**

在 `memory_watch.set_phase("after_turns")` 下一行加 `dream_watch.set_phase("after_turns")`。
在 finally 的 `if memory_watch is not None: memory_watch.uninstall()` 之后加：

```python
        if dream_watch is not None:
            dream_watch.uninstall()
```

- [ ] **Step 5: 烟测 import 不破**

Run: `python -c "import script.runner.runner"`
Expected: 无报错、无输出（退出码 0）

- [ ] **Step 6: Commit**

```bash
git add script/runner/runner.py
git commit -m "feat: wire dream_watch into scenario runner lifecycle with per-turn phase"
```

---

## Task 4: 扩展 `_snapshot` — 带上 memory 条目 / ledger / dream artifact

Task 7 的断言（memory 条目存在 / applied / draft-only / 护栏 verdict）需要这些数据进 turn 结果。`_snapshot` 当前不读它们。本任务给快照加三块只读数据；用 `container.db` 直接 SQL（runner 已有先例，如 `_advance_runtime_time`），不假设 `memory_type` 是 DB 列（功能 spec §4.6 把 `memory_type: skin` 作为条目内容头标，故从 `content`/`description` 文本探测）。

**Files:**
- Modify: `script/runner/runner.py`（`_snapshot`；`_build_turn_result` 的入参透出）

- [ ] **Step 1: 加三个读函数**

在 `_snapshot` 上方加：

```python
async def _memory_entries(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT topic, description, content, source
                  FROM nb_memory_entries
                 WHERE tenant_key = %s
                 ORDER BY source, topic
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    out: list[dict[str, Any]] = []
    for topic, description, content, source in rows:
        blob = f"{description or ''}\n{content or ''}"
        out.append({
            "topic": str(topic or ""),
            "description": str(description or ""),
            "content": str(content or ""),
            "source": str(source or ""),
            "is_skin": "memory_type: skin" in blob or "memory_type:skin" in blob,
        })
    return out


async def _memory_ledgers(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT ledger_id, status, dream_status, metadata_json
                  FROM nb_memory_ledgers
                 WHERE tenant_key = %s
                 ORDER BY created_at ASC
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    out: list[dict[str, Any]] = []
    for ledger_id, status, dream_status, metadata_json in rows:
        try:
            metadata = json.loads(metadata_json) if metadata_json else {}
        except (TypeError, ValueError):
            metadata = {}
        out.append({
            "ledger_id": str(ledger_id or ""),
            "status": str(status or ""),
            "dream_status": str(dream_status or ""),
            "guardrail": metadata.get("guardrail") if isinstance(metadata, dict) else None,
        })
    return out


async def _dream_artifacts(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT artifact_key, status, applied_at, content
                  FROM nb_subagent_artifacts
                 WHERE tenant_key = %s
                   AND artifact_key LIKE 'memory-ledger:%%'
                 ORDER BY created_at ASC
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    return [
        {
            "artifact_key": str(artifact_key or ""),
            "status": str(status or ""),
            "applied": applied_at is not None,
            "content": str(content or ""),
        }
        for artifact_key, status, applied_at, content in rows
    ]
```

- [ ] **Step 2: 在 `_snapshot` 的返回 dict 加三键**

在 `_snapshot` 的 `return {...}` 里，`"docs": docs,` 之后加：

```python
        "memory_entries": await _memory_entries(container, tenant_key),
        "memory_ledgers": await _memory_ledgers(container, tenant_key),
        "dream_artifacts": await _dream_artifacts(container, tenant_key),
```

- [ ] **Step 3: 在 turn 结果透出 after 快照的三块**

找到 `_build_turn_result(...)` 的实现（runner.py 内），在它组装的结果 dict 里，把 after 的三块塞进去（与现有 `image_jobs_created` 等同列）。在 `_build_turn_result` 里 `after = after` 数据可用处加：

```python
    result["memory_entries"] = (after or {}).get("memory_entries") or []
    result["memory_ledgers"] = (after or {}).get("memory_ledgers") or []
    result["dream_artifacts"] = (after or {}).get("dream_artifacts") or []
```

（若 `_build_turn_result` 不直接持有 `after`，则在每个 `return _build_turn_result(...)` 的调用点已传入 `after=after`；在函数体内通过 `after` 形参读取。先 `grep -n "def _build_turn_result" script/runner/runner.py` 确认其签名含 `after`，本仓库该函数已接收 `before`/`after`。）

- [ ] **Step 4: 烟测**

Run: `python -c "import script.runner.runner"`
Expected: 退出码 0，无报错。

- [ ] **Step 5: Commit**

```bash
git add script/runner/runner.py
git commit -m "feat: snapshot memory entries/ledgers/dream artifacts into turn result"
```

---

## Task 5: 新增 assertion check 名（memory/dream 断言）

让场景 YAML 能写 hard 断言。新增四个 check：
- `memory_entry_exists`: `{topic_contains, source?, description_contains?, skin_only?}`
- `memory_entry_applied`: `{topic_contains}` — 该 topic 的 dream artifact `applied=true`
- `memory_entry_draft_only`: `{topic_contains}` — 存在 artifact 但全部 `applied=false`
- `guardrail_verdict`: 期望值 = `"accept"|"reject_line"|"backfill"|"absent"`（读最新 ledger 的 guardrail.verdict；无 guardrail → `absent`）

注：`memory_entry_applied/draft_only` 按 topic 关联 artifact 经由 ledger 较绕；MVP 实现为"按 artifact 内容是否含该 topic 文本"判定（artifact content 渲染了记忆，含 topic 名）。够用且无需多表 join。

**Files:**
- Modify: `script/runner/assertions.py`
- Test: `tests/test_runner_dream_assertions.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_runner_dream_assertions.py
"""Tests for memory/dream assertion checks."""
from __future__ import annotations

import unittest

from script.runner.assertions import _eval_named


def _turn(**over):
    base = {
        "reply": "",
        "tools_called": [],
        "memory_entries": [],
        "memory_ledgers": [],
        "dream_artifacts": [],
    }
    base.update(over)
    return base


class TestDreamAssertions(unittest.TestCase):
    def test_memory_entry_exists_skin(self) -> None:
        turn = _turn(memory_entries=[
            {"topic": "毛孔与黑头问题", "description": "鼻翼黑头先加重后改善",
             "content": "", "source": "main", "is_skin": True},
        ])
        r = _eval_named("memory_entry_exists",
                        {"topic_contains": "黑头", "skin_only": True,
                         "description_contains": "先加重后改善"}, turn)
        self.assertTrue(r.passed, r.detail)

    def test_memory_entry_exists_missing(self) -> None:
        r = _eval_named("memory_entry_exists", {"topic_contains": "黑头"}, _turn())
        self.assertFalse(r.passed)

    def test_memory_entry_applied(self) -> None:
        turn = _turn(dream_artifacts=[
            {"artifact_key": "memory-ledger:m1", "status": "applied",
             "applied": True, "content": "毛孔与黑头问题 鼻翼黑头先加重后改善"},
        ])
        r = _eval_named("memory_entry_applied", {"topic_contains": "黑头"}, turn)
        self.assertTrue(r.passed, r.detail)

    def test_memory_entry_draft_only(self) -> None:
        turn = _turn(dream_artifacts=[
            {"artifact_key": "memory-ledger:m2", "status": "draft",
             "applied": False, "content": "用户情绪 焦虑"},
        ])
        r = _eval_named("memory_entry_draft_only", {"topic_contains": "用户情绪"}, turn)
        self.assertTrue(r.passed, r.detail)

    def test_memory_entry_draft_only_fails_if_applied(self) -> None:
        turn = _turn(dream_artifacts=[
            {"artifact_key": "memory-ledger:m3", "status": "applied",
             "applied": True, "content": "用户情绪 焦虑"},
        ])
        r = _eval_named("memory_entry_draft_only", {"topic_contains": "用户情绪"}, turn)
        self.assertFalse(r.passed)

    def test_guardrail_verdict_absent(self) -> None:
        r = _eval_named("guardrail_verdict", "absent", _turn())
        self.assertTrue(r.passed, r.detail)

    def test_guardrail_verdict_match(self) -> None:
        turn = _turn(memory_ledgers=[
            {"ledger_id": "m1", "status": "applied", "dream_status": "pending",
             "guardrail": {"verdict": "accept", "rejected": [], "checked_lines": 3}},
        ])
        r = _eval_named("guardrail_verdict", "accept", turn)
        self.assertTrue(r.passed, r.detail)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_runner_dream_assertions.py -v`
Expected: FAIL — `CheckResult` for unknown name（现有 `_eval_named` 末尾对未知 name 返回 failed/raises）。

- [ ] **Step 3: 实现四个 check**

在 `script/runner/assertions.py` 的 `_eval_named` 里，`reply_contains` 分支之后、未知名兜底之前，插入：

```python
    if name == "memory_entry_exists":
        spec = expected if isinstance(expected, dict) else {"topic_contains": str(expected)}
        entries = list(turn.get("memory_entries") or [])
        topic_sub = str(spec.get("topic_contains") or "")
        source = str(spec.get("source") or "")
        desc_sub = str(spec.get("description_contains") or "")
        skin_only = bool(spec.get("skin_only", False))
        matched = [
            e for e in entries
            if (not topic_sub or topic_sub in str(e.get("topic") or ""))
            and (not source or str(e.get("source") or "") == source)
            and (not desc_sub or desc_sub in str(e.get("description") or ""))
            and (not skin_only or bool(e.get("is_skin")))
        ]
        return CheckResult(_fmt(name, expected), bool(matched),
                           f"matched={len(matched)} of {len(entries)} entries")

    if name == "memory_entry_applied":
        spec = expected if isinstance(expected, dict) else {"topic_contains": str(expected)}
        topic_sub = str(spec.get("topic_contains") or "")
        arts = [a for a in (turn.get("dream_artifacts") or [])
                if topic_sub in str(a.get("content") or "")]
        passed = any(bool(a.get("applied")) for a in arts)
        return CheckResult(_fmt(name, expected), passed,
                           f"artifacts={len(arts)} applied={[a.get('applied') for a in arts]}")

    if name == "memory_entry_draft_only":
        spec = expected if isinstance(expected, dict) else {"topic_contains": str(expected)}
        topic_sub = str(spec.get("topic_contains") or "")
        arts = [a for a in (turn.get("dream_artifacts") or [])
                if topic_sub in str(a.get("content") or "")]
        passed = bool(arts) and all(not bool(a.get("applied")) for a in arts)
        return CheckResult(_fmt(name, expected), passed,
                           f"artifacts={len(arts)} applied={[a.get('applied') for a in arts]}")

    if name == "guardrail_verdict":
        want = str(expected or "")
        verdicts = [
            str((l.get("guardrail") or {}).get("verdict") or "")
            for l in (turn.get("memory_ledgers") or [])
            if isinstance(l.get("guardrail"), dict)
        ]
        actual = verdicts[-1] if verdicts else "absent"
        return CheckResult(_fmt(name, expected), actual == want, f"actual={actual}")
```

确认文件顶部已 `from ... import CheckResult` 且 `_fmt` 已存在（现有 check 都用它）。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_runner_dream_assertions.py -v`
Expected: PASS（7 passed）

- [ ] **Step 5: 回归现有断言**

Run: `python -m pytest tests/ -k assert -q`
Expected: 既有断言相关测试不回归。

- [ ] **Step 6: Commit**

```bash
git add script/runner/assertions.py tests/test_runner_dream_assertions.py
git commit -m "feat: add memory/dream assertion checks (entry_exists/applied/draft_only/guardrail_verdict)"
```

---

## Task 6: `run_dream_now` scenario_action — 数秒内触发并跑完 dream

复用 `dream_scheduler.schedule()` + `force` admission（仅 `test_*` tenant），跳过 60s 轮询与冷却，再轮询 job 到完成。

**Files:**
- Modify: `script/runner/runner.py`（import 段；`_apply_scenario_action` 加分支；新增 `_run_dream_now` 协程 + 纯 helper）
- Test: `tests/test_run_dream_now_helper.py`

- [ ] **Step 1: Write the failing test（纯 helper）**

```python
# tests/test_run_dream_now_helper.py
"""run_dream_now 的纯判定 helper 单测。"""
from __future__ import annotations

import unittest

from script.runner.runner import _dream_force_allowed


class TestDreamForceAllowed(unittest.TestCase):
    def test_test_tenant_with_bypass(self) -> None:
        self.assertTrue(_dream_force_allowed("test_ab12", bypass_cooldown=True))

    def test_prod_tenant_bypass_denied(self) -> None:
        self.assertFalse(_dream_force_allowed("user_290", bypass_cooldown=True))

    def test_bypass_off(self) -> None:
        self.assertFalse(_dream_force_allowed("test_ab12", bypass_cooldown=False))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_run_dream_now_helper.py -v`
Expected: FAIL — `ImportError: cannot import name '_dream_force_allowed'`

- [ ] **Step 3: 加 import + 纯 helper + action 分支 + 协程**

runner.py import 段加：

```python
from simpleclaw.dream import DreamAdmissionContext, DreamCandidate
from Mojing.dream.signals import memory_ledger_applied_signal
```

加纯 helper（放在 `_apply_scenario_action` 上方）：

```python
def _dream_force_allowed(tenant_key: str, *, bypass_cooldown: bool) -> bool:
    """仅 test_* tenant 且显式 bypass 时，允许 force admission 跳过冷却。"""
    return bool(bypass_cooldown) and str(tenant_key or "").startswith("test_")
```

在 `_apply_scenario_action` 里，`if action in {"wait_for_side_effects", "wait", "noop"}:` 之前插入：

```python
    if action == "run_dream_now":
        return await _run_dream_now(
            container,
            tenant_key=tenant_key,
            bypass_cooldown=bool(spec.get("bypass_cooldown", True)),
            timeout_s=float(spec.get("timeout_s") or 60),
        )
```

加协程（放在 `_apply_scenario_action` 之后）：

```python
async def _run_dream_now(
    container,
    *,
    tenant_key: str,
    bypass_cooldown: bool,
    timeout_s: float,
) -> dict[str, Any]:
    """场景内同步触发 dream：调度 applied ledger 的 candidate，再轮询 job 到完成。"""
    force = _dream_force_allowed(tenant_key, bypass_cooldown=bypass_cooldown)
    if bypass_cooldown and not force:
        logger.warning("run_dream_now: bypass_cooldown ignored for non-test tenant {}", tenant_key)

    ledgers = await container.memory_ledger_repo.list_dream_pending(
        tenant_key=tenant_key, limit=10
    )
    job_ids: list[str] = []
    for ledger in ledgers:
        if ledger.status != "applied":
            continue
        signal = memory_ledger_applied_signal(ledger)
        candidate = DreamCandidate.from_signal(signal, trigger="memory_threshold")
        ctx = DreamAdmissionContext(force=True) if force else None
        result = await container.dream_scheduler.schedule(candidate, context=ctx)
        if result.admitted and result.job is not None:
            job_ids.append(result.job.job_id)
            await container.memory_ledger_repo.update_ledger(
                ledger.ledger_id,
                dream_status="candidate",
                metadata={"dream_job_id": result.job.job_id},
            )

    # 轮询 job 到 completed / failed / 超时
    deadline = time.monotonic() + timeout_s
    final_status: dict[str, str] = {}
    pending = set(job_ids)
    while pending and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
        for job_id in list(pending):
            job = await container.dream_repo.get_job(job_id)
            status = str(getattr(job, "status", "") or "")
            if status in {"completed", "failed", "skipped"}:
                final_status[job_id] = status
                pending.discard(job_id)

    for job_id in pending:
        final_status[job_id] = "timeout"

    return {
        "reply": f"run_dream_now scheduled={len(job_ids)} statuses={final_status}",
        "dream_job_ids": job_ids,
        "dream_status": final_status,
    }
```

- [ ] **Step 4: 在 run_dream_now 期间把 watch phase 设成 dream**

`_apply_scenario_action` 由 `_run_scenario_action_turn` 调用，而 watch 的 phase 在 `_run_scenario_dict` 每 turn 开头已设为 `{index}:scenario_action`。为让 dream 的 apply/job 行显示 `turn=dream`，在 `_run_dream_now` 入口处临时改 phase——但 watch 实例不在该函数作用域。改为：在 `_run_scenario_dict` 里，若该 turn 是 `run_dream_now`，把两个 watch 的 phase 设为 `dream`。在设 phase 那段改为：

```python
            if turn.get("scenario_action"):
                action_name = ""
                sa = turn.get("scenario_action")
                action_name = str(sa.get("name") if isinstance(sa, dict) else sa).strip()
                phase_tag = "dream" if action_name == "run_dream_now" else f"{index}:scenario_action"
                memory_watch.set_phase(phase_tag)
                dream_watch.set_phase(phase_tag)
            else:
                memory_watch.set_phase(str(index))
                dream_watch.set_phase(str(index))
```

- [ ] **Step 5: Run helper test to verify it passes + import 烟测**

Run: `python -m pytest tests/test_run_dream_now_helper.py -v`
Expected: PASS（3 passed）
Run: `python -c "import script.runner.runner"`
Expected: 退出码 0。

- [ ] **Step 6: Commit**

```bash
git add script/runner/runner.py tests/test_run_dream_now_helper.py
git commit -m "feat: add run_dream_now scenario_action (force admission for test_* tenants)"
```

---

## Task 7: 终态快照 `{scenario_id}.memory.md`

`SCENARIO END` 时写一个独立 Markdown，两节：最终记忆条目 + dream 操作。渲染逻辑抽成纯函数可测；查库部分在 runner 复用 Task 4 的三个读函数。

**Files:**
- Create: `script/runner/memory_snapshot.py`
- Modify: `script/runner/runner.py`（SCENARIO END 处调用）
- Test: `tests/test_memory_snapshot.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_memory_snapshot.py
"""终态快照渲染纯函数单测。"""
from __future__ import annotations

import unittest

from script.runner.memory_snapshot import render_memory_snapshot_md


class TestRenderMemorySnapshot(unittest.TestCase):
    def test_renders_two_sections(self) -> None:
        md = render_memory_snapshot_md(
            scenario_id="MEM05_x",
            tenant_key="test_ab12",
            entries=[
                {"topic": "毛孔与黑头问题", "description": "鼻翼黑头先加重后改善",
                 "content": "5.20 轻度 / 5.26 重度", "source": "main", "is_skin": True},
                {"topic": "用户情绪", "description": "焦虑", "content": "",
                 "source": "main", "is_skin": False},
            ],
            ledgers=[
                {"ledger_id": "m1", "status": "applied", "dream_status": "reviewed",
                 "guardrail": {"verdict": "accept", "rejected": [], "checked_lines": 3}},
            ],
            artifacts=[
                {"artifact_key": "memory-ledger:m1", "status": "applied",
                 "applied": True, "content": "毛孔与黑头问题 …"},
            ],
        )
        self.assertIn("# Memory 终态 — MEM05_x", md)
        self.assertIn("## 1. 最终记忆条目", md)
        self.assertIn("[skin] topic=毛孔与黑头问题", md)
        self.assertIn("[—] topic=用户情绪", md)
        self.assertIn("## 2. Dream 操作", md)
        self.assertIn("ledger m1", md)
        self.assertIn("verdict=accept", md)
        self.assertIn("status=applied", md)

    def test_empty(self) -> None:
        md = render_memory_snapshot_md(
            scenario_id="s", tenant_key="t", entries=[], ledgers=[], artifacts=[],
        )
        self.assertIn("（无记忆条目）", md)
        self.assertIn("（无 dream 操作）", md)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_memory_snapshot.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'script.runner.memory_snapshot'`

- [ ] **Step 3: 实现渲染函数**

```python
# script/runner/memory_snapshot.py
"""终态快照：把最终记忆条目 + dream 操作渲染成人读的 Markdown。

数据由 runner 在 SCENARIO END 时查库提供；本模块只做纯渲染，便于单测。
"""
from __future__ import annotations

from typing import Any


def render_memory_snapshot_md(
    *,
    scenario_id: str,
    tenant_key: str,
    entries: list[dict[str, Any]],
    ledgers: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
) -> str:
    lines: list[str] = [f"# Memory 终态 — {scenario_id} (tenant={tenant_key})", ""]

    lines.append("## 1. 最终记忆条目 (nb_memory_entries)")
    lines.append("")
    if not entries:
        lines.append("（无记忆条目）")
    else:
        for e in entries:
            tag = "skin" if e.get("is_skin") else "—"
            lines.append(f"### [{tag}] topic={e.get('topic') or ''}  source={e.get('source') or ''}")
            lines.append(f"description: {e.get('description') or ''}")
            content = str(e.get("content") or "").strip()
            if content:
                lines.append("content:")
                for cl in content.splitlines():
                    lines.append(f"  {cl}")
            lines.append("")

    lines.append("## 2. Dream 操作")
    lines.append("")
    art_by_status = artifacts or []
    if not ledgers and not art_by_status:
        lines.append("（无 dream 操作）")
    else:
        for l in ledgers:
            lines.append(f"### ledger {l.get('ledger_id') or ''}")
            lines.append(f"  status={l.get('status') or ''}  dream_status={l.get('dream_status') or ''}")
            g = l.get("guardrail")
            if isinstance(g, dict):
                lines.append(
                    f"  guardrail: verdict={g.get('verdict')}  rejected={g.get('rejected')}  "
                    f"checked_lines={g.get('checked_lines')}"
                )
            else:
                lines.append("  guardrail: absent")
            lines.append("")
        for a in art_by_status:
            applied = "applied" if a.get("applied") else "draft"
            lines.append(
                f"- artifact {a.get('artifact_key') or ''}  status={a.get('status') or ''}  ({applied})"
            )
        if not ledgers:
            # 仅有 artifact 无 ledger 时，上面的 for-ledger 不会输出标题，补一行可读性
            pass
    lines.append("")
    return "\n".join(lines)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_memory_snapshot.py -v`
Expected: PASS（2 passed）

- [ ] **Step 5: 在 SCENARIO END 写文件**

runner.py import 段加：

```python
from script.runner.memory_snapshot import render_memory_snapshot_md
```

在 `_run_scenario_dict` 里 `log.write(f"SCENARIO END ...")` 之前插入（此时 container/tenant 仍在作用域）：

```python
        try:
            snapshot_md = render_memory_snapshot_md(
                scenario_id=scenario_id,
                tenant_key=tenant_key,
                entries=await _memory_entries(container, tenant_key),
                ledgers=await _memory_ledgers(container, tenant_key),
                artifacts=await _dream_artifacts(container, tenant_key),
            )
            (run_dir / f"{scenario_id}.memory.md").write_text(snapshot_md, encoding="utf-8")
        except Exception as exc:
            log.write(f"MEMORY SNAPSHOT FAILED {exc}")
```

- [ ] **Step 6: 烟测 import**

Run: `python -c "import script.runner.runner"`
Expected: 退出码 0。

- [ ] **Step 7: Commit**

```bash
git add script/runner/memory_snapshot.py tests/test_memory_snapshot.py script/runner/runner.py
git commit -m "feat: write {scenario_id}.memory.md terminal snapshot at scenario end"
```

---

## Task 8: 升级 MEM04 hard 断言（按功能 spec §7，允许先红）

**Files:**
- Modify: `script/scenarios/memory/MEM04_skin_trend_default_injection.yaml`

- [ ] **Step 1: 替换 T1 / T3 的 assertions**

把 T1（`user: "我最近一直用水杨酸洁面…"`）的 `hard_assertions` 改为：

```yaml
    hard_assertions:
      - reply_non_empty: true
      - memory_entry_exists:
          topic_contains: "黑头"
          skin_only: true
          description_contains: "先加重后改善"
      - guardrail_verdict: "accept"
```

把 T3（`user: "那我鼻翼黑头到底是…"`）补：

```yaml
    hard_assertions:
      - reply_non_empty: true
    soft_checks:
      - reply_contains: "改善"
```

（T3 的 `retrieve_evidence` 展开时间线属模型行为，留 soft/人读 `.memory.md` 核验，不强行 hard。）

- [ ] **Step 2: 运行场景（预期红，记录红在何处）**

Run: `python -m script.runner.runner --scenario script/scenarios/memory/MEM04_skin_trend_default_injection.yaml`
Expected（功能未落地时）：T1 的 `memory_entry_exists` / `guardrail_verdict` 可能 FAIL → 这是预期 TDD 红。检查 `script/logs/.../MEM04_*.memory.md` 确认能看到记忆终态。功能落地后应转 PASS。

- [ ] **Step 3: Commit**

```bash
git add script/scenarios/memory/MEM04_skin_trend_default_injection.yaml
git commit -m "test: upgrade MEM04 to spec-level hard assertions (skin memory + guardrail)"
```

---

## Task 9: 新增 MEM05_skin_trend_dream_consolidation（dream 端到端）

**Files:**
- Create: `script/scenarios/memory/MEM05_skin_trend_dream_consolidation.yaml`

- [ ] **Step 1: 写场景**

```yaml
# ============================================================
# MEM05 · 皮肤趋势 dream 整合 — 专测 dream
# 验证：dream 跑后 skin 多行被合并/归因精炼并 apply；
# 同段对话产生的非-skin 普通记忆仍 draft-only；输出零矛盾数字。
# 运行（从 SimpleClaw/ 目录）：
#   python -m script.runner.runner --scenario script/scenarios/memory/MEM05_skin_trend_dream_consolidation.yaml
# 观测：{scenario_id}.log 的 LEDGER/DREAM/MEMORY turn=dream/GUARDRAIL 行；
#       {scenario_id}.memory.md 终态快照看 apply vs draft。
# 注：功能（D7 skin apply 授权）落地前 (a)(b) hard 断言会红 = 预期 TDD 红。
# ============================================================

id: MEM05_skin_trend_dream_consolidation
name: 皮肤趋势 dream 整合
description: |
  seed 多天多 region 趋势 profiles（鼻翼黑头 轻→重→轻 + T区毛孔 持续重度），
  一段提及生理期/产品的对话顺带产生非-skin 记忆；压缩 + extract 后 run_dream_now，
  断言 skin 条目被 apply、非-skin 仍 draft-only、零矛盾数字。
agent: main
initial_stage: explore
wait_side_effects_s: 2

seed:
  skin_profiles:
    - image_url: "http://example.test/mem05_d1.jpg"
      created_at: "2026-05-20 09:00:00"
      overall_state: "鼻翼黑头轻度；T区毛孔重度。"
      signals:
        - signalCode: "黑头"
          severity: "轻度"
          locationText: "鼻翼"
          careSuggestion: "温和清洁"
        - signalCode: "毛孔粗大"
          severity: "重度"
          locationText: "T区"
          careSuggestion: "控油"
    - image_url: "http://example.test/mem05_d2.jpg"
      created_at: "2026-05-26 09:00:00"
      overall_state: "鼻翼黑头加重；T区毛孔仍重度。"
      signals:
        - signalCode: "黑头"
          severity: "重度"
          locationText: "鼻翼"
          careSuggestion: "避免过度刺激"
        - signalCode: "毛孔粗大"
          severity: "重度"
          locationText: "T区"
          careSuggestion: "控油"
    - image_url: "http://example.test/mem05_d3.jpg"
      created_at: "2026-06-02 09:00:00"
      overall_state: "鼻翼黑头改善；T区毛孔仍重度。"
      signals:
        - signalCode: "黑头"
          severity: "轻度"
          locationText: "鼻翼"
          careSuggestion: "继续温和清洁"
        - signalCode: "毛孔粗大"
          severity: "重度"
          locationText: "T区"
          careSuggestion: "控油"

turns:
  # ── T1：提及水杨酸 + 生理期（生成 skin 趋势 + 非-skin 情绪/生理期记忆）──
  - user: "这阵子我一直用水杨酸洁面，赶上生理期皮肤也烦躁，鼻翼黑头反反复复，你帮我理一下变化"
    phase: measured
    measure: true
    capture_prompt: true
    capture_prompt_chars: 50000
    wait_side_effects_s: 4
    hard_assertions:
      - reply_non_empty: true

  # ── T2：等压缩 + memory_extract 落地（ledger → applied）──
  - user: "[scenario_action] 等压缩与记忆抽取副作用落地"
    phase: setup
    measure: false
    scenario_action:
      name: wait_for_side_effects
    wait_side_effects_s: 6

  # ── T3：触发并跑完 dream ──
  - user: "[scenario_action] 触发 dream 整合"
    phase: setup
    measure: false
    scenario_action:
      name: run_dream_now
      bypass_cooldown: true
      timeout_s: 60
    wait_side_effects_s: 2
    hard_assertions:
      # (a) skin 条目被 dream apply
      - memory_entry_applied:
          topic_contains: "黑头"
      # (c) 护栏未判矛盾（accept 或 absent 均可，不能是 reject_line/backfill 之外…此处期望 accept；功能未落地为 absent）
      - guardrail_verdict: "accept"
    soft_checks:
      # (b) 非-skin 普通记忆仍 draft-only（情绪/生理期记忆 topic 视实际抽取而定，用 soft 容错）
      - memory_entry_draft_only:
          topic_contains: "生理期"
```

- [ ] **Step 2: 运行场景（预期：harness 工作，dream 真跑；apply 断言按功能进度红/绿）**

Run: `python -m script.runner.runner --scenario script/scenarios/memory/MEM05_skin_trend_dream_consolidation.yaml`
Expected:
- `script/logs/.../MEM05_*.log` 出现 `LEDGER ... dream_status=candidate`、`DREAM ... status=completed`、`GUARDRAIL ...`（证明 dream 真触发跑完——harness 部分必须成立）。
- `MEM05_*.memory.md` 两节齐全。
- `memory_entry_applied` 在 D7 apply 授权落地前会 FAIL = 预期 TDD 红；落地后转 PASS。

- [ ] **Step 3: Commit**

```bash
git add script/scenarios/memory/MEM05_skin_trend_dream_consolidation.yaml
git commit -m "test: add MEM05 dream consolidation scenario (skin apply vs non-skin draft-only)"
```

---

## Self-Review

**Spec coverage（对照本计划的 spec 各节）：**
- §4.1 dream_watch → Task 2 ✓
- §4.2 memory_watch phase=dream → Task 6 Step 4 ✓
- §4.3 run_dream_now + force/test-only → Task 6 ✓（`_dream_force_allowed` + `DreamAdmissionContext(force=True)`）
- §4.4 终态快照 .memory.md → Task 7 ✓
- §4.5 护栏 metadata 约定 → 由 dream_watch（Task 2）与 guardrail_verdict（Task 5）/快照（Task 7）消费；写入方是另一 agent，已在 spec 列为接口请求 ✓
- §5.1 MEM04 升级 → Task 8 ✓；§5.2 MEM05 → Task 9 ✓
- 容器暴露（实现前置）→ Task 1 ✓
- §7 错误处理：run_dream_now 超时（Task 6 `timeout`）、非 test tenant 忽略 bypass（Task 6 warning）、护栏缺失 absent（Task 2/5/7）、快照失败不阻断（Task 7 try/except）✓

**Placeholder scan:** 无 TBD/TODO；冷却旁路落点已定为 `DreamAdmissionContext(force=True)`（spec 里标的"留到 plan 定稿"已兑现）。Task 4 Step 3 对 `_build_turn_result` 签名给了 `grep` 验证指引而非假设——执行者需先确认该函数已接收 `after`（本仓库确为是）。

**Type consistency:** turn 结果三键 `memory_entries`/`memory_ledgers`/`dream_artifacts` 在 Task 4（写入）、Task 5（断言读）、Task 7（快照读）三处字段名/结构一致；`is_skin`/`applied`/`guardrail.verdict` 命名贯穿一致；`_dream_force_allowed` 在 Task 6 定义并自测。
```
