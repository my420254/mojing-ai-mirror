"""全栈静态架构看门狗（arch_watchdog）边界与棘轮门禁测试。"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

AGENT_ROOT = Path(__file__).resolve().parents[2]
MOJING_WORKSPACE = AGENT_ROOT.parent
WATCHDOG_PY = AGENT_ROOT / "script" / "arch_watchdog.py"
WATCHDOG_SH = AGENT_ROOT / "script" / "run_arch_watchdog.sh"


def _load_watchdog():
    """按需加载看门狗模块，保证缺失实现时在测试期清晰报红而非收集崩溃。"""
    import importlib.util

    assert WATCHDOG_PY.is_file(), f"缺少看门狗脚本: {WATCHDOG_PY}"
    spec = importlib.util.spec_from_file_location("arch_watchdog", WATCHDOG_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_watchdog"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestBroadSilentExceptDetection:
    """验证第 1 类违规：Python / TS-JS / Go 宽泛空吞错检测与嵌套边界。"""

    def test_catches_python_silent_broad_except_variants_and_nested_blocks(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        bad_py = tmp_path / "Mojing" / "sample_bad.py"
        bad_py.parent.mkdir(parents=True)
        bad_py.write_text(
            textwrap.dedent(
                """\
                import logging
                logger = logging.getLogger(__name__)

                def case_bare_pass():
                    try:
                        risky()
                    except:
                        pass

                def case_ellipsis_and_continue():
                    for _ in range(2):
                        try:
                            risky()
                        except BaseException:
                            continue
                    try:
                        risky()
                    except (ValueError, Exception):
                        ...

                def case_silent_fallback_and_nested():
                    try:
                        risky()
                    except Exception as outer_exc:
                        logger.warning("outer logged: %s", outer_exc)
                        try:
                            cleanup()
                        except Exception as inner_exc:
                            _ = inner_exc
                    try:
                        parse_something()
                    except Exception:
                        fallback = {}
                        return fallback
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(bad_py)
        rules = [v.rule for v in report.violations]
        lines = [v.line for v in report.violations]
        assert rules == ["broad_silent_except"] * 5
        assert lines == [7, 14, 18, 28, 32]

    def test_allows_narrow_logged_reraised_or_structured_error_handlers(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        ok_py = tmp_path / "Mojing" / "sample_ok.py"
        ok_py.parent.mkdir(parents=True)
        ok_py.write_text(
            textwrap.dedent(
                """\
                import logging
                logger = logging.getLogger(__name__)

                def parse_int(val: str) -> int | None:
                    try:
                        return int(val)
                    except ValueError:
                        return None

                def logged_and_reraised():
                    try:
                        work()
                    except Exception as exc:
                        logger.error("work failed: %s", exc)
                    try:
                        work()
                    except Exception:
                        raise
                    try:
                        work()
                    except Exception as exc:
                        return {"ok": False, "error": str(exc)}
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(ok_py)
        assert report.violations == []

    def test_catches_frontend_empty_catch_and_go_empty_err_branch(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        fe_file = tmp_path / "miniprogram" / "bad.ts"
        fe_file.parent.mkdir(parents=True)
        fe_file.write_text(
            textwrap.dedent(
                """\
                export function loadCache() {
                  try {
                    return JSON.parse("{}");
                  } catch (err) {
                    /* ignore */
                  }
                }
                export function okCatch() {
                  try {
                    return JSON.parse("{}");
                  } catch (err) {
                    console.warn("parse failed", err);
                    return null;
                  }
                }
                """
            ),
            encoding="utf-8",
        )
        go_file = tmp_path / "internal" / "bad.go"
        go_file.parent.mkdir(parents=True)
        go_file.write_text(
            textwrap.dedent(
                """\
                package internal

                import "fmt"

                func badCall() error {
                    err := doSomething()
                    if err != nil {
                        // swallowed
                    }
                    if err := doOther(); err != nil {
                        return fmt.Errorf("doOther: %w", err)
                    }
                    return nil
                }
                """
            ),
            encoding="utf-8",
        )

        fe_report = wd.scan_target(fe_file)
        assert len(fe_report.violations) == 1
        assert fe_report.violations[0].rule == "broad_silent_except"
        assert fe_report.violations[0].line == 4

        go_report = wd.scan_target(go_file)
        assert len(go_report.violations) == 1
        assert go_report.violations[0].rule == "broad_silent_except"
        assert go_report.violations[0].line == 7


class TestRuntimeDDLAndCrossBoundaryWriteDetection:
    """验证第 2、3 类违规：运行时私自建表 DDL 与越界直写 backend_tasks / chat_messages。"""

    def test_catches_multiline_fstring_and_concat_runtime_ddl_while_ignoring_docstrings(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        sql_py = tmp_path / "Mojing" / "storage" / "bad_ddl.py"
        sql_py.parent.mkdir(parents=True)
        sql_py.write_text(
            textwrap.dedent(
                '''\
                """模块说明：CREATE TABLE 仅允许在 mojing-backend/migrations 中维护。"""

                async def ensure_tables(conn, schema: str):
                    """函数文档：不要在运行时跑 ALTER TABLE。"""
                    await conn.execute(
                        """
                        -- comment CREATE TABLE ignored
                        CREATE TABLE IF NOT EXISTS agent.temp_items (
                            id BIGSERIAL PRIMARY KEY
                        );
                        CREATE UNIQUE INDEX IF NOT EXISTS idx_temp_items ON agent.temp_items (id);
                        """
                    )
                    await conn.execute(f"ALTER TABLE {schema}.temp_items ADD COLUMN note TEXT")
                    stmt = "DROP " + "TABLE IF EXISTS agent.temp_items"
                    await conn.execute(stmt)
                    await conn.fetch("SELECT id FROM agent.temp_items")
                '''
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(sql_py)
        ddl_hits = [v for v in report.violations if v.rule == "runtime_ddl"]
        assert len(ddl_hits) == 4

    def test_catches_cross_boundary_writes_to_backend_tasks_and_chat_messages_only(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        write_py = tmp_path / "Mojing" / "runtime" / "bad_writer.py"
        write_py.parent.mkdir(parents=True)
        write_py.write_text(
            textwrap.dedent(
                """\
                async def sync_cards(conn, task_id: str):
                    # 允许只读查询
                    await conn.fetchrow(
                        "SELECT status FROM backend.backend_tasks WHERE task_id = $1",
                        task_id,
                    )
                    # 允许写 agent 自有表与受控护肤柜表
                    await conn.execute("INSERT INTO agent.agent_runtime_tasks (task_id) VALUES ($1)", task_id)
                    await conn.execute("UPDATE backend.skincare_cabinet_products SET deleted = TRUE WHERE id = $1", 1)

                    # 禁止越界直写前台任务表与消息表（含 schema 前缀、引号、换行、f-string）
                    await conn.execute(
                        '''
                        UPDATE
                            backend.backend_tasks
                        SET status = 'done'
                        WHERE task_id = $1
                        ''',
                        task_id,
                    )
                    await conn.execute('INSERT INTO "backend"."chat_messages" (id) VALUES ($1)', 1)
                    await conn.execute(f"DELETE FROM chat_messages WHERE id = {1}")
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(write_py)
        cross_hits = [
            v for v in report.violations if v.rule == "cross_boundary_table_write"
        ]
        assert len(cross_hits) == 3


class TestContextVarPairingDetection:
    """验证第 4 类违规：ContextVar.set() 未接 token 或未成对 .reset()。"""

    def test_catches_discarded_token_inline_set_and_missing_reset(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        cv_bad = tmp_path / "Mojing" / "infra" / "bad_ctx.py"
        cv_bad.parent.mkdir(parents=True)
        cv_bad.write_text(
            textwrap.dedent(
                """\
                from contextvars import ContextVar

                _REQ_ID: ContextVar[str | None] = ContextVar("req_id", default=None)
                _USER_ID = ContextVar("user_id", default="")

                def leak_bare():
                    _REQ_ID.set("req-1")

                def leak_underscore():
                    _ = _REQ_ID.set("req-2")

                def leak_unreset_local():
                    tok = _USER_ID.set("u-1")
                    return "done"

                def leak_inline():
                    ContextVar("ephemeral").set(123)
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(cv_bad)
        cv_hits = [v for v in report.violations if v.rule == "unpaired_contextvar_set"]
        assert [v.line for v in cv_hits] == [7, 10, 13, 17]

    def test_allows_try_finally_reset_and_paired_module_helpers_and_asyncio_event(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        cv_ok = tmp_path / "Mojing" / "infra" / "ok_ctx.py"
        cv_ok.parent.mkdir(parents=True)
        cv_ok.write_text(
            textwrap.dedent(
                """\
                import asyncio
                from contextvars import ContextVar, Token

                _TRACE: ContextVar[str | None] = ContextVar("trace", default=None)
                _SPAN: ContextVar[str | None] = ContextVar("span", default=None)

                def set_trace(val: str) -> Token[str | None]:
                    return _TRACE.set(val)

                def reset_trace(token: Token[str | None]) -> None:
                    _TRACE.reset(token)

                async def run_with_span(ev: asyncio.Event) -> None:
                    ev.set()
                    tok = _SPAN.set("s1")
                    try:
                        await ev.wait()
                    finally:
                        _SPAN.reset(tok)
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(cv_ok)
        assert report.violations == []

    def test_catches_cross_module_imported_and_attribute_qualified_contextvar_leaks(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        pkg = tmp_path / "Mojing" / "ctxpkg"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        (pkg / "defs.py").write_text(
            textwrap.dedent(
                """\
                from contextvars import ContextVar

                REQ_CV = ContextVar("req_cv", default=None)
                TENANT_CV: ContextVar[str] = ContextVar("tenant_cv", default="")
                """
            ),
            encoding="utf-8",
        )

        (pkg / "bad_caller.py").write_text(
            textwrap.dedent(
                """\
                import Mojing.ctxpkg.defs as defs_mod
                from Mojing.ctxpkg.defs import REQ_CV as aliased_cv
                from . import defs

                def leak_imported_bare():
                    aliased_cv.set("r1")

                def leak_imported_unreset():
                    tok = aliased_cv.set("r2")
                    return "no_reset"

                def leak_attr_bare_and_unreset():
                    defs_mod.TENANT_CV.set("t1")
                    tok = defs.REQ_CV.set("r3")
                    return "still_leaked"
                """
            ),
            encoding="utf-8",
        )

        (pkg / "ok_caller.py").write_text(
            textwrap.dedent(
                """\
                import Mojing.ctxpkg.defs as defs_mod
                from .defs import REQ_CV

                def safe_paired():
                    t1 = REQ_CV.set("r-ok")
                    t2 = defs_mod.TENANT_CV.set("t-ok")
                    try:
                        return "ok"
                    finally:
                        defs_mod.TENANT_CV.reset(t2)
                        REQ_CV.reset(t1)
                """
            ),
            encoding="utf-8",
        )

        report = wd.scan_target(tmp_path, base_dir=tmp_path)
        cv_hits = [
            (v.rel_path, v.line, v.rule)
            for v in report.violations
            if v.rule == "unpaired_contextvar_set"
        ]
        assert cv_hits == [
            ("Mojing/ctxpkg/bad_caller.py", 6, "unpaired_contextvar_set"),
            ("Mojing/ctxpkg/bad_caller.py", 9, "unpaired_contextvar_set"),
            ("Mojing/ctxpkg/bad_caller.py", 13, "unpaired_contextvar_set"),
            ("Mojing/ctxpkg/bad_caller.py", 14, "unpaired_contextvar_set"),
        ]

        # 单文件 --target 扫描包内文件时同样能解析兄弟模块导出的 ContextVar
        single_report = wd.scan_target(pkg / "bad_caller.py")
        assert [v.line for v in single_report.violations] == [6, 9, 13, 14]


class TestRatchetBoundaryAndCLISubprocess:
    """验证棘轮基线 N-1 / N / N+1 临界点、--strict-zero 与一键脚本真实退出码。"""

    def test_ratchet_allows_at_or_below_cap_and_fails_on_plus_one_or_unlisted_file(
        self, tmp_path: Path
    ) -> None:
        wd = _load_watchdog()
        listed = tmp_path / "Mojing" / "legacy.py"
        listed.parent.mkdir(parents=True)
        listed.write_text(
            "def f():\n    try:\n        x()\n    except Exception:\n        pass\n",
            encoding="utf-8",
        )

        ratchet = {
            ("Mojing/legacy.py", "broad_silent_except"): wd.RatchetEntry(
                rel_path="Mojing/legacy.py",
                rule="broad_silent_except",
                max_count=1,
                cleanup_issue="issue-07",
            )
        }

        # N == max_count (1 <= 1): 合规放行
        at_cap = wd.evaluate_with_ratchet(
            wd.scan_target(tmp_path, base_dir=tmp_path).violations,
            ratchet=ratchet,
            strict_zero=False,
        )
        assert at_cap.exit_code == 0
        assert at_cap.blocking_errors == []

        # --strict-zero 无豁免模式：存量 1 条也必须拦截（退出码 1）
        strict_res = wd.evaluate_with_ratchet(
            wd.scan_target(tmp_path, base_dir=tmp_path).violations,
            ratchet=ratchet,
            strict_zero=True,
        )
        assert strict_res.exit_code == 1
        assert len(strict_res.blocking_errors) == 1

        # N + 1 越界（存量上限 1，实际出现 2）：立即失败
        listed.write_text(
            "def f():\n"
            "    try:\n        x()\n    except Exception:\n        pass\n"
            "    try:\n        y()\n    except:\n        pass\n",
            encoding="utf-8",
        )
        plus_one = wd.evaluate_with_ratchet(
            wd.scan_target(tmp_path, base_dir=tmp_path).violations,
            ratchet=ratchet,
            strict_zero=False,
        )
        assert plus_one.exit_code == 1
        assert any("Mojing/legacy.py" in err for err in plus_one.blocking_errors)

        # 恢复至 N-1 (0 条)，但在未登记新文件中注入 1 条：立即失败
        listed.write_text("def f():\n    return 1\n", encoding="utf-8")
        unlisted = tmp_path / "Mojing" / "brand_new.py"
        unlisted.write_text(
            'async def bad(c):\n    await c.execute("CREATE TABLE t (id int)")\n',
            encoding="utf-8",
        )
        unlisted_res = wd.evaluate_with_ratchet(
            wd.scan_target(tmp_path, base_dir=tmp_path).violations,
            ratchet=ratchet,
            strict_zero=False,
        )
        assert unlisted_res.exit_code == 1
        assert any("Mojing/brand_new.py" in err for err in unlisted_res.blocking_errors)

    def test_cli_and_shell_entrypoint_exit_codes_on_real_workspace_and_mutations(
        self, tmp_path: Path
    ) -> None:
        assert WATCHDOG_SH.is_file(), f"缺少一键看门狗脚本: {WATCHDOG_SH}"

        # 1. 默认全栈扫描当前基线工作区：退出码 0
        ok_proc = subprocess.run(
            ["bash", str(WATCHDOG_SH)],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert ok_proc.returncode == 0, (
            f"默认全栈看门狗应返回 0，stdout={ok_proc.stdout}\nstderr={ok_proc.stderr}"
        )

        # 2. --strict-zero 扫描当前未清零工作区：必须返回 1 并指出 issue-10 存量项（issue-04 cross_boundary_table_write 已清零）
        strict_proc = subprocess.run(
            ["bash", str(WATCHDOG_SH), "--strict-zero"],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert strict_proc.returncode == 1
        assert "runtime_ddl" in strict_proc.stdout
        assert "cross_boundary_table_write" not in strict_proc.stdout

        # 3. --target 指向违规临时目录：返回 1；指向合规文件：返回 0
        bad_dir = tmp_path / "mutated"
        bad_dir.mkdir()
        (bad_dir / "inject.py").write_text(
            "from contextvars import ContextVar\n"
            "V = ContextVar('v')\n"
            "def f():\n"
            "    V.set(1)\n",
            encoding="utf-8",
        )
        bad_proc = subprocess.run(
            ["bash", str(WATCHDOG_SH), "--target", str(bad_dir)],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_proc.returncode == 1
        assert "unpaired_contextvar_set" in bad_proc.stdout

        clean_file = bad_dir / "clean.py"
        clean_file.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        clean_proc = subprocess.run(
            ["bash", str(WATCHDOG_SH), "--target", str(clean_file)],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert clean_proc.returncode == 0
