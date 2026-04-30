#!/usr/bin/env python3
"""SimpleClaw 自动化测试入口。

这个脚本只做一件事：用统一命令组织 pytest。

设计原则：
- 默认跑单元测试，不自动安装依赖、不启动外部服务。
- 需要筛选具体测试时，把 pytest 参数放到 `--` 后面透传。
- CI/JUnit、coverage 都是显式开关，不影响日常本地测试速度。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Sequence


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEST_PATH = "tests"
UNIT_EXCLUDE_MARKERS = ("integration", "smoke", "external", "e2e")
COVERAGE_TARGETS = ("Mojing", "simpleclaw", "admin")
DEFAULT_JUNIT_PATH = PROJECT_ROOT / "artifacts" / "test-runs" / "pytest-junit.xml"


class HelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    """同时保留默认值展示和多行命令示例格式。"""


COMMAND_EXAMPLES = """
常用命令示例：

  python script/test.py --unit
      跑全部单元测试；日常开发最常用。

  python script/test.py --all
      跑 tests 目录下全部测试；包含未来可能新增的 integration/smoke/external/e2e 测试。

  python script/test.py --unit -- -k runtime
      只跑名称里匹配 runtime 的单元测试；`--` 后面的参数原样传给 pytest。

  python script/test.py --unit -- tests/test_runtime_pipeline.py
      只跑指定测试文件。

  python script/test.py --unit -- tests/test_runtime_pipeline.py::RuntimePipelineTest::test_worker_marks_noop_and_acks
      只跑指定测试类里的指定测试方法。

  python script/test.py --all --fail-fast
      跑全量测试，遇到第一个失败立即停止。

  python script/test.py --unit --coverage
      跑单元测试并输出覆盖率；需要先安装 pytest-cov。

  python script/test.py --all --ci
      CI 模式，跑全量测试并生成 JUnit XML 报告。

  python script/test.py --all --junit-xml artifacts/test-runs/result.xml
      跑全量测试，并把 JUnit XML 输出到指定路径。

  python script/test.py --unit --dry-run
      只打印实际会执行的 pytest 命令，不真正运行测试。
"""


def has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def normalize_pytest_args(pytest_args: Sequence[str]) -> list[str]:
    args = list(pytest_args)
    if args and args[0] == "--":
        args = args[1:]
    return args


def build_command(args: argparse.Namespace) -> list[str]:
    cmd = [sys.executable, "-m", "pytest", DEFAULT_TEST_PATH]

    if not args.all:
        marker_expr = " and ".join(f"not {marker}" for marker in UNIT_EXCLUDE_MARKERS)
        cmd.extend(["-m", marker_expr])

    if args.fail_fast:
        cmd.append("-x")

    if args.coverage:
        if not has_module("pytest_cov"):
            raise SystemExit(
                "缺少 pytest-cov，无法使用 --coverage。请先执行：\n"
                "  python -m pip install pytest-cov"
            )
        for target in COVERAGE_TARGETS:
            cmd.append(f"--cov={target}")
        cmd.append("--cov-report=term-missing")

    if args.ci or args.junit_xml:
        junit_path = Path(args.junit_xml).resolve() if args.junit_xml else DEFAULT_JUNIT_PATH
        junit_path.parent.mkdir(parents=True, exist_ok=True)
        cmd.append(f"--junitxml={junit_path}")

    cmd.extend(normalize_pytest_args(args.pytest_args))
    return cmd


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="SimpleClaw 自动化测试入口：封装 pytest，支持单元/全量测试选择。",
        formatter_class=HelpFormatter,
        epilog=COMMAND_EXAMPLES,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--unit", action="store_true", help="运行单元测试；默认模式，排除 integration/smoke/external/e2e 标记")
    group.add_argument("--all", action="store_true", help="运行 tests 下全部 pytest 测试，不排除任何 marker")
    parser.add_argument("--coverage", action="store_true", help="启用覆盖率统计，需要 pytest-cov")
    parser.add_argument("--fail-fast", "-x", action="store_true", help="遇到第一个失败即停止")
    parser.add_argument("--ci", action="store_true", help="CI 模式：额外输出 JUnit XML 到 artifacts/test-runs/pytest-junit.xml")
    parser.add_argument("--junit-xml", default=None, help="自定义 JUnit XML 输出路径；会自动启用 JUnit 输出")
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的 pytest 命令，不真正运行")
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="透传给 pytest 的参数；建议放在 `--` 后，例如：-- -k runtime tests/test_runtime_pipeline.py",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    cmd = build_command(args)
    mode = "all" if args.all else "unit"

    print(f"[test] project: {PROJECT_ROOT}", flush=True)
    print(f"[test] mode   : {mode}", flush=True)
    print("[test] command: " + shlex.join(str(part) for part in cmd), flush=True)

    if args.dry_run:
        return 0

    env = os.environ.copy()
    current_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(PROJECT_ROOT) + (os.pathsep + current_pythonpath if current_pythonpath else "")

    completed = subprocess.run(cmd, cwd=PROJECT_ROOT, env=env, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
