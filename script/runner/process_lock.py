"""Process lock and stale-runner cleanup helpers for scenario runner."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - local runner is POSIX in our dev env
    fcntl = None


class ScenarioDeadlineExceeded(RuntimeError):
    def __init__(self, max_seconds: float) -> None:
        super().__init__(f"scenario exceeded max_seconds={max_seconds:.1f}")
        self.max_seconds = max_seconds


def _sanitize_lock_token(token: str) -> str:
    """把 scenario 标识收敛成可安全用于文件名的形式。"""
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(token or "").strip())
    return cleaned or "default"


def _scenario_runner_pids(scenario_token: str) -> list[int]:
    try:
        proc = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception:
        return []
    current_pid = os.getpid()
    pids: list[int] = []
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        pid_text, _, command = stripped.partition(" ")
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid == current_pid:
            continue
        if (
            "script.runner.runner" in command
            and "--scenario" in command
            and scenario_token in command
        ):
            pids.append(pid)
    return pids


def _kill_stale_scenario_runners(scenario_token: str) -> list[int]:
    # 只清理跑同一个 scenario 的进程，避免误杀并行中的其它脚本
    pids = _scenario_runner_pids(scenario_token)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
    deadline = time.monotonic() + 5
    remaining = list(pids)
    while remaining and time.monotonic() < deadline:
        alive: list[int] = []
        for pid in remaining:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            alive.append(pid)
        remaining = alive
        if remaining:
            time.sleep(0.2)
    for pid in remaining:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue
    return pids


@contextmanager
def _runner_process_lock(*, kill_stale: bool, scenario_token: str):
    if kill_stale:
        killed = _kill_stale_scenario_runners(scenario_token)
        if killed:
            print(f"killed stale scenario runner pids={killed}", file=sys.stderr)

    # 锁按 scenario 粒度：同一脚本防重复跑，不同脚本可并行
    lock_name = f".scenario_runner.{_sanitize_lock_token(scenario_token)}.lock"
    lock_path = Path(tempfile.gettempdir()) / "simpleclaw-scenario-locks" / lock_name
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SystemExit(
                    f"another runner for scenario {scenario_token!r} is already active; "
                    "stop it first or rerun with --kill-stale"
                ) from exc
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                },
                ensure_ascii=False,
            )
        )
        lock_file.write("\n")
        lock_file.flush()
        yield
    finally:
        try:
            lock_file.seek(0)
            lock_file.truncate()
            lock_file.flush()
        except Exception:
            pass
        if fcntl is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        lock_file.close()
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
