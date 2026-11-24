#!/usr/bin/env python3
"""魔镜全栈静态架构看门狗门禁（Python AST + Go / 小程序静态规则 + 存量只减不增棘轮）。

扫描拦截四类违反第一性原理的架构腐化：
1. broad_silent_except        : Python 宽泛 except 空吞错 / 无日志无重抛静默吞错；TS/JS 空 catch；Go 空 if err != nil {}
2. runtime_ddl                : Mojing 业务运行代码私自执行 CREATE/ALTER/DROP TABLE 或 CREATE INDEX
3. cross_boundary_table_write : Mojing 业务代码直接 INSERT/UPDATE/DELETE 前台账本 backend_tasks / chat_messages
4. unpaired_contextvar_set    : ContextVar.set(...) 丢弃返回值 token 或未配对调用 .reset(...)
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Mapping

RULE_BROAD_SILENT_EXCEPT = "broad_silent_except"
RULE_RUNTIME_DDL = "runtime_ddl"
RULE_CROSS_BOUNDARY_WRITE = "cross_boundary_table_write"
RULE_UNPAIRED_CONTEXTVAR = "unpaired_contextvar_set"

AGENT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKSPACE_ROOT = AGENT_ROOT.parent

_BROAD_EXCEPT_NAMES = frozenset({"Exception", "BaseException"})
_LOG_ATTR_NAMES = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "opt"}
)
_LOG_FUNC_NAMES = frozenset({"print", "warn"})

_SQL_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")

_DDL_RE = re.compile(
    r"\b(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP\s+|TEMPORARY\s+|UNIQUE\s+|CONCURRENTLY\s+)*(?:TABLE|INDEX)"
    r"|DROP\s+TABLE"
    r"|ALTER\s+TABLE)\b",
    re.IGNORECASE,
)

_CROSS_WRITE_RE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+"
    r"(?:ONLY\s+)?"
    r'(?:"?(?:backend|__EXPR__)"?\s*\.\s*|(?:__EXPR__)?)'
    r'"?(?:backend_tasks|chat_messages)"?\b',
    re.IGNORECASE,
)

_TS_JS_EMPTY_CATCH_RE = re.compile(
    r"\bcatch\s*(?:\([^)]*\))?\s*\{(?:\s|//[^\n]*\n|/\*[\s\S]*?\*/)*\}",
    re.MULTILINE,
)

_GO_EMPTY_ERR_RE = re.compile(
    r"\bif\s+(?:[A-Za-z0-9_]+\s*:=\s*[^;{\n]+;\s*)?(?:err|r)\s*!=\s*nil\s*\{(?:\s|//[^\n]*\n|/\*[\s\S]*?\*/)*\}",
    re.MULTILINE,
)

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        "build",
        "miniprogram_npm",
        "graphify-out",
    }
)


@dataclass(frozen=True)
class Violation:
    rel_path: str
    line: int
    rule: str
    message: str


@dataclass(frozen=True)
class RatchetEntry:
    rel_path: str
    rule: str
    max_count: int
    cleanup_issue: str


@dataclass(frozen=True)
class ScanReport:
    violations: list[Violation]


@dataclass(frozen=True)
class RatchetEvaluation:
    exit_code: int
    total_violations: int
    ratcheted_count: int
    blocking_errors: list[str]
    ratchet_summary: list[dict[str, object]]


def _strip_sql_comments_preserve_lines(sql_text: str) -> str:
    """剥离 SQL 注释但完整保留换行符，以便精确反推多行字符串内违规行号。"""
    no_block = _SQL_BLOCK_COMMENT_RE.sub(
        lambda m: "\n" * m.group(0).count("\n"),
        sql_text,
    )
    return _SQL_LINE_COMMENT_RE.sub("", no_block)


def _collect_docstring_ids(tree: ast.AST) -> set[int]:
    """收集模块/类/函数首句文档字符串节点 ID，防止说明文档中的 SQL 术语误报。"""
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            if node.body and isinstance(node.body[0], ast.Expr):
                val = node.body[0].value
                if isinstance(val, ast.Constant) and isinstance(val.value, str):
                    doc_ids.add(id(val))
    return doc_ids


def _extract_string_expr(node: ast.AST, consumed: set[int]) -> str | None:
    """提取字符串常量、f-string 或字符串拼接表达式文本，标记子节点避免重复扫描。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        consumed.add(id(node))
        return node.value
    if isinstance(node, ast.JoinedStr):
        consumed.add(id(node))
        parts: list[str] = []
        for val in node.values:
            consumed.add(id(val))
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
            else:
                for sub in ast.walk(val):
                    consumed.add(id(sub))
                parts.append("__EXPR__")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_string_expr(node.left, set())
        right = _extract_string_expr(node.right, set())
        if left is not None and right is not None:
            consumed.add(id(node))
            _extract_string_expr(node.left, consumed)
            _extract_string_expr(node.right, consumed)
            return left + right
    return None


def _iter_sql_candidates(tree: ast.AST, doc_ids: set[int]) -> Iterable[tuple[int, str]]:
    """按 AST 顶向下遍历提取潜在 SQL 字符串片段及其起始行号。"""
    consumed: set[int] = set()

    def _visit(node: ast.AST) -> Iterable[tuple[int, str]]:
        if id(node) in consumed or id(node) in doc_ids:
            return
        if isinstance(node, (ast.BinOp, ast.JoinedStr, ast.Constant)):
            text = _extract_string_expr(node, consumed)
            if text is not None:
                yield getattr(node, "lineno", 1), text
                return
        for child in ast.iter_child_nodes(node):
            yield from _visit(child)

    yield from _visit(tree)


def _is_broad_except_type(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name) and exc_type.id in _BROAD_EXCEPT_NAMES:
        return True
    if isinstance(exc_type, ast.Attribute) and exc_type.attr in _BROAD_EXCEPT_NAMES:
        return True
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_except_type(elt) for elt in exc_type.elts)
    return False


def _iter_own_handler_nodes(root_handler: ast.ExceptHandler) -> Iterable[ast.AST]:
    """遍历当前 except 块自身作用域节点，不穿透内嵌 except 或局部函数/类定义。"""

    def _walk(node: ast.AST) -> Iterable[ast.AST]:
        yield node
        for child in ast.iter_child_nodes(node):
            if isinstance(
                child,
                (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
            ):
                continue
            yield from _walk(child)

    for stmt in root_handler.body:
        yield from _walk(stmt)


def _check_python_broad_silent_except(
    tree: ast.AST, rel_path: str
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler) or not _is_broad_except_type(node.type):
            continue

        non_doc_stmts = [
            stmt
            for stmt in node.body
            if not (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            )
        ]
        if not non_doc_stmts or all(
            isinstance(stmt, (ast.Pass, ast.Continue, ast.Break))
            or (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and stmt.value.value is Ellipsis
            )
            for stmt in non_doc_stmts
        ):
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_BROAD_SILENT_EXCEPT,
                    message="宽泛 except 块仅含 pass/.../continue 空操作，严禁静默吞错",
                )
            )
            continue

        own_nodes = list(_iter_own_handler_nodes(node))
        has_raise = any(isinstance(n, ast.Raise) for n in own_nodes)
        has_log = False
        for n in own_nodes:
            if isinstance(n, ast.Call):
                if isinstance(n.func, ast.Attribute) and n.func.attr in _LOG_ATTR_NAMES:
                    has_log = True
                    break
                if isinstance(n.func, ast.Name) and n.func.id in _LOG_FUNC_NAMES:
                    has_log = True
                    break

        uses_exc_meaningfully = False
        if node.name and node.name != "_":
            discard_value_ids: set[int] = set()
            for n in own_nodes:
                if isinstance(n, ast.Assign) and all(
                    isinstance(t, ast.Name) and t.id == "_" for t in n.targets
                ):
                    discard_value_ids.add(id(n.value))
            for n in own_nodes:
                if (
                    isinstance(n, ast.Name)
                    and isinstance(n.ctx, ast.Load)
                    and n.id == node.name
                    and id(n) not in discard_value_ids
                ):
                    uses_exc_meaningfully = True
                    break

        if not has_raise and not has_log and not uses_exc_meaningfully:
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_BROAD_SILENT_EXCEPT,
                    message="宽泛 except 块无日志记录、无异常重抛且未透传异常对象，存在静默吞错",
                )
            )
    return violations


def _is_contextvar_ctor(node: ast.AST | None) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name) and node.func.id == "ContextVar":
        return True
    if isinstance(node.func, ast.Attribute) and node.func.attr == "ContextVar":
        return True
    return False


def _annotation_mentions_contextvar(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    for sub in ast.walk(ann):
        if isinstance(sub, ast.Name) and sub.id == "ContextVar":
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "ContextVar":
            return True
    return False


def _dotted_expr(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_expr(node.value)
        if prefix:
            return f"{prefix}.{node.attr}"
    return None


@dataclass
class _ContextVarIndex:
    trees: dict[Path, ast.AST]
    defined_by_file: dict[Path, set[str]]
    module_to_file: dict[str, Path]
    global_resets: set[tuple[Path, str]]


def _module_keys_for_file(file_path: Path, roots: Iterable[Path]) -> set[str]:
    """计算一个 Python 文件对应的候选点分模块名（含包根推导与扫描根相对路径）。"""
    keys: set[str] = set()
    # 沿包含 __init__.py 的父目录向上回溯真实顶层包根的父目录
    pkg_parent = file_path.parent
    while (pkg_parent / "__init__.py").is_file():
        pkg_parent = pkg_parent.parent

    candidate_roots = [pkg_parent, *(r.resolve() for r in roots)]
    for root in candidate_roots:
        try:
            rel = file_path.relative_to(root)
        except ValueError:
            continue
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(p.isidentifier() for p in parts):
            keys.add(".".join(parts))
    return keys


def _resolve_relative_target(
    current_file: Path, level: int, module: str | None
) -> Path | None:
    base_dir = current_file.parent
    for _ in range(max(0, level - 1)):
        base_dir = base_dir.parent
    if module:
        for seg in module.split("."):
            base_dir = base_dir / seg
        py_candidate = base_dir.with_suffix(".py")
        if py_candidate.is_file():
            return py_candidate.resolve()
        init_candidate = base_dir / "__init__.py"
        if init_candidate.is_file():
            return init_candidate.resolve()
        return None
    init_self = base_dir / "__init__.py"
    return init_self.resolve() if init_self.is_file() else None


def _resolve_sub_import_path(base_dir: Path, name: str) -> Path | None:
    sub_py = base_dir / f"{name}.py"
    if sub_py.is_file():
        return sub_py.resolve()
    sub_init = base_dir / name / "__init__.py"
    if sub_init.is_file():
        return sub_init.resolve()
    return None


def _ensure_file_indexed(target_file: Path, index: _ContextVarIndex) -> Path:
    resolved = target_file.resolve()
    if resolved in index.trees:
        return resolved
    source = resolved.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(resolved))
    index.trees[resolved] = tree
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_contextvar_ctor(node.value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    index.defined_by_file[resolved].add(t.id)
        elif isinstance(node, ast.AnnAssign):
            if _is_contextvar_ctor(node.value) or _annotation_mentions_contextvar(
                node.annotation
            ):
                if isinstance(node.target, ast.Name):
                    index.defined_by_file[resolved].add(node.target.id)
    return resolved


def _resolve_dotted_module(
    dotted_name: str, current_file: Path, index: _ContextVarIndex
) -> Path | None:
    hit = index.module_to_file.get(dotted_name)
    if hit is not None:
        return hit
    rel_parts = dotted_name.split(".")
    for anc in list(current_file.parents)[:6]:
        base = anc.joinpath(*rel_parts)
        py_cand = base.with_suffix(".py")
        if py_cand.is_file():
            indexed = _ensure_file_indexed(py_cand, index)
            index.module_to_file[dotted_name] = indexed
            return indexed
        init_cand = base / "__init__.py"
        if init_cand.is_file():
            indexed = _ensure_file_indexed(init_cand, index)
            index.module_to_file[dotted_name] = indexed
            return indexed
    return None


def _build_file_cv_bindings(
    file_path: Path,
    tree: ast.AST,
    index: _ContextVarIndex,
) -> tuple[dict[str, tuple[Path, str]], dict[str, Path]]:
    """解析单文件内的本地定义、from-import 符号别名与模块别名映射。"""
    local_cv_map: dict[str, tuple[Path, str]] = {
        cv_name: (file_path, cv_name)
        for cv_name in index.defined_by_file.get(file_path, ())
    }
    module_alias_map: dict[str, Path] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve_dotted_module(alias.name, file_path, index)
                if target is not None:
                    bound_name = alias.asname or alias.name
                    module_alias_map[bound_name] = target
        elif isinstance(node, ast.ImportFrom):
            target_mod: Path | None = None
            if node.level and node.level > 0:
                rel_hit = _resolve_relative_target(file_path, node.level, node.module)
                if rel_hit is not None:
                    target_mod = _ensure_file_indexed(rel_hit, index)
            elif node.module:
                target_mod = _resolve_dotted_module(node.module, file_path, index)

            for alias in node.names:
                if alias.name == "*":
                    if target_mod is not None:
                        for cv_name in index.defined_by_file.get(target_mod, ()):
                            local_cv_map[cv_name] = (target_mod, cv_name)
                    continue

                local_name = alias.asname or alias.name
                if (
                    target_mod is not None
                    and alias.name in index.defined_by_file.get(target_mod, ())
                ):
                    local_cv_map[local_name] = (target_mod, alias.name)
                    continue

                # 检查是否为导入子模块：from pkg import defs 或 from . import defs
                sub_mod: Path | None = None
                if node.level and node.level > 0:
                    rel_dir = file_path.parent
                    for _ in range(max(0, node.level - 1)):
                        rel_dir = rel_dir.parent
                    if node.module:
                        for seg in node.module.split("."):
                            rel_dir = rel_dir / seg
                    raw_sub = _resolve_sub_import_path(rel_dir, alias.name)
                    if raw_sub is not None:
                        sub_mod = _ensure_file_indexed(raw_sub, index)
                elif node.module:
                    sub_mod = _resolve_dotted_module(
                        f"{node.module}.{alias.name}", file_path, index
                    )
                else:
                    sub_mod = _resolve_dotted_module(alias.name, file_path, index)

                if sub_mod is not None:
                    module_alias_map[local_name] = sub_mod

    return local_cv_map, module_alias_map


def _resolve_cv_receiver(
    receiver: ast.AST,
    local_cv_map: Mapping[str, tuple[Path, str]],
    module_alias_map: Mapping[str, Path],
    defined_by_file: Mapping[Path, set[str]],
) -> tuple[tuple[Path, str], str] | None:
    if isinstance(receiver, ast.Name) and receiver.id in local_cv_map:
        return local_cv_map[receiver.id], receiver.id
    if isinstance(receiver, ast.Attribute):
        prefix = _dotted_expr(receiver.value)
        if prefix and prefix in module_alias_map:
            mod_path = module_alias_map[prefix]
            if receiver.attr in defined_by_file.get(mod_path, ()):
                return (mod_path, receiver.attr), f"{prefix}.{receiver.attr}"
    return None


def _build_contextvar_index(
    py_files: Iterable[Path], roots: Iterable[Path]
) -> _ContextVarIndex:
    """第一阶段预扫描：构建扫描域内所有 Python 模块的 ContextVar 符号表与跨文件 reset 索引。"""
    trees: dict[Path, ast.AST] = {}
    defined_by_file: dict[Path, set[str]] = defaultdict(set)
    module_to_file: dict[str, Path] = {}

    resolved_files = [p.resolve() for p in py_files]
    for path in resolved_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        trees[path] = tree
        for mod_key in _module_keys_for_file(path, roots):
            module_to_file.setdefault(mod_key, path)

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _is_contextvar_ctor(node.value):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        defined_by_file[path].add(t.id)
            elif isinstance(node, ast.AnnAssign):
                if _is_contextvar_ctor(node.value) or _annotation_mentions_contextvar(
                    node.annotation
                ):
                    if isinstance(node.target, ast.Name):
                        defined_by_file[path].add(node.target.id)

    index = _ContextVarIndex(
        trees=trees,
        defined_by_file=defined_by_file,
        module_to_file=module_to_file,
        global_resets=set(),
    )

    # 传播一层重导出（如 __init__.py 中 from .defs import REQ_CV），确保二级导入同样可追踪
    for path, tree in list(trees.items()):
        local_cv_map, _ = _build_file_cv_bindings(path, tree, index)
        for exported_name in local_cv_map:
            defined_by_file[path].add(exported_name)

    # 汇总跨文件全部合法 .reset(...) 调用的规范目标键 (origin_path, origin_name)
    for path, tree in list(trees.items()):
        local_cv_map, module_alias_map = _build_file_cv_bindings(path, tree, index)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "reset"
            ):
                resolved = _resolve_cv_receiver(
                    node.func.value, local_cv_map, module_alias_map, defined_by_file
                )
                if resolved is not None:
                    canon_key, _ = resolved
                    index.global_resets.add(canon_key)

    return index


def _check_python_contextvar_pairing(
    tree: ast.AST,
    rel_path: str,
    *,
    file_path: Path,
    cv_index: _ContextVarIndex,
) -> list[Violation]:
    violations: list[Violation] = []
    parent_map: dict[int, ast.AST] = {}
    enclosing_func: dict[int, ast.FunctionDef | ast.AsyncFunctionDef | None] = {}

    def _bind_parents(
        node: ast.AST, current_fn: ast.FunctionDef | ast.AsyncFunctionDef | None
    ) -> None:
        next_fn = (
            node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            else current_fn
        )
        for child in ast.iter_child_nodes(node):
            parent_map[id(child)] = node
            enclosing_func[id(child)] = next_fn
            _bind_parents(child, next_fn)

    _bind_parents(tree, None)

    local_cv_map, module_alias_map = _build_file_cv_bindings(file_path, tree, cv_index)

    module_resets: set[tuple[Path, str]] = set()
    func_resets: dict[int, set[tuple[Path, str]]] = defaultdict(set)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "reset"
        ):
            resolved = _resolve_cv_receiver(
                node.func.value,
                local_cv_map,
                module_alias_map,
                cv_index.defined_by_file,
            )
            if resolved is not None:
                canon_key, _ = resolved
                module_resets.add(canon_key)
                fn = enclosing_func.get(id(node))
                if fn is not None:
                    func_resets[id(fn)].add(canon_key)

    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "set"
            and len(node.args) == 1
            and not node.keywords
        ):
            continue

        receiver = node.func.value
        if _is_contextvar_ctor(receiver):
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_UNPAIRED_CONTEXTVAR,
                    message="内联 ContextVar(...).set(...) 丢失变量引用与 Token，无法调用 .reset()",
                )
            )
            continue

        resolved = _resolve_cv_receiver(
            receiver,
            local_cv_map,
            module_alias_map,
            cv_index.defined_by_file,
        )
        if resolved is None:
            continue

        canon_key, cv_display = resolved
        parent = parent_map.get(id(node))

        if isinstance(parent, ast.Expr):
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_UNPAIRED_CONTEXTVAR,
                    message=f"ContextVar '{cv_display}.set(...)' 未接收返回值 Token，存在跨协程上下文污染风险",
                )
            )
            continue

        assigned_names: list[str] = []
        is_discarded_underscore = False
        if isinstance(parent, ast.Assign):
            for t in parent.targets:
                if isinstance(t, ast.Name):
                    if t.id == "_":
                        is_discarded_underscore = True
                    else:
                        assigned_names.append(t.id)
        elif isinstance(parent, ast.AnnAssign) and isinstance(parent.target, ast.Name):
            if parent.target.id == "_":
                is_discarded_underscore = True
            else:
                assigned_names.append(parent.target.id)

        if is_discarded_underscore:
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_UNPAIRED_CONTEXTVAR,
                    message=f"ContextVar '{cv_display}.set(...)' 返回值被丢弃至 '_'，无法配对调用 .reset()",
                )
            )
            continue

        fn = enclosing_func.get(id(node))
        escaped = False
        if fn is not None and assigned_names:
            for sub in ast.walk(fn):
                if isinstance(sub, (ast.Return, ast.Yield)) and sub.value is not None:
                    if any(
                        isinstance(x, ast.Name) and x.id in assigned_names
                        for x in ast.walk(sub.value)
                    ):
                        escaped = True
                        break
                if isinstance(sub, ast.Assign) and any(
                    isinstance(t, ast.Attribute) for t in sub.targets
                ):
                    if any(
                        isinstance(x, ast.Name) and x.id in assigned_names
                        for x in ast.walk(sub.value)
                    ):
                        escaped = True
                        break

        if fn is not None and assigned_names and not escaped:
            if canon_key not in func_resets[id(fn)]:
                violations.append(
                    Violation(
                        rel_path=rel_path,
                        line=node.lineno,
                        rule=RULE_UNPAIRED_CONTEXTVAR,
                        message=f"函数 '{fn.name}' 内捕获了 '{cv_display}.set(...)' Token 但未在该作用域调用 '.reset(...)'",
                    )
                )
            continue

        has_any_reset = (
            (canon_key in cv_index.global_resets)
            if escaped
            else (canon_key in module_resets)
        )
        if not has_any_reset:
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=node.lineno,
                    rule=RULE_UNPAIRED_CONTEXTVAR,
                    message=f"ContextVar '{cv_display}' 调用了 .set(...) 但不存在配对的 '.reset(...)'",
                )
            )

    return violations


def _scan_python_file(
    path: Path,
    rel_path: str,
    *,
    cv_index: _ContextVarIndex | None = None,
) -> list[Violation]:
    resolved_path = path.resolve()
    if cv_index is None:
        cv_index = _build_contextvar_index([resolved_path], [resolved_path.parent])
    tree = cv_index.trees[resolved_path]
    violations: list[Violation] = []
    violations.extend(_check_python_broad_silent_except(tree, rel_path))
    violations.extend(
        _check_python_contextvar_pairing(
            tree, rel_path, file_path=resolved_path, cv_index=cv_index
        )
    )

    doc_ids = _collect_docstring_ids(tree)
    for base_lineno, sql_candidate in _iter_sql_candidates(tree, doc_ids):
        cleaned = _strip_sql_comments_preserve_lines(sql_candidate)
        for m in _DDL_RE.finditer(cleaned):
            lineno = base_lineno + cleaned[: m.start()].count("\n")
            stmt = " ".join(m.group(0).split()).upper()
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=lineno,
                    rule=RULE_RUNTIME_DDL,
                    message=f"禁止业务运行代码私自执行 DDL ({stmt})，表结构唯一归口 mojing-backend/migrations",
                )
            )
        for m in _CROSS_WRITE_RE.finditer(cleaned):
            lineno = base_lineno + cleaned[: m.start()].count("\n")
            stmt = " ".join(m.group(0).split())
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=lineno,
                    rule=RULE_CROSS_BOUNDARY_WRITE,
                    message=f"禁止护肤大脑越界直写前台账本表 ({stmt})，必须经消息队列由 Go 后端单点落账",
                )
            )

    violations.sort(key=lambda v: (v.line, v.rule))
    return violations


def _scan_ts_js_file(path: Path, rel_path: str) -> list[Violation]:
    source = path.read_text(encoding="utf-8", errors="ignore")
    violations: list[Violation] = []
    for m in _TS_JS_EMPTY_CATCH_RE.finditer(source):
        lineno = source.count("\n", 0, m.start()) + 1
        violations.append(
            Violation(
                rel_path=rel_path,
                line=lineno,
                rule=RULE_BROAD_SILENT_EXCEPT,
                message="前端 catch 块为空或仅含注释，禁止静默吞错",
            )
        )
    return violations


def _scan_go_file(path: Path, rel_path: str) -> list[Violation]:
    source = path.read_text(encoding="utf-8", errors="ignore")
    violations: list[Violation] = []
    for m in _GO_EMPTY_ERR_RE.finditer(source):
        lineno = source.count("\n", 0, m.start()) + 1
        violations.append(
            Violation(
                rel_path=rel_path,
                line=lineno,
                rule=RULE_BROAD_SILENT_EXCEPT,
                message="Go 错误分支 if err != nil {} 为空，禁止静默吞掉 error / panic",
            )
        )
    return violations


def _iter_files_under(directory: Path) -> Iterable[Path]:
    for item in sorted(directory.iterdir()):
        if item.name in _SKIP_DIR_NAMES:
            continue
        if item.is_dir():
            yield from _iter_files_under(item)
        elif item.is_file():
            yield item


def _scan_single_file(
    path: Path,
    rel_path: str,
    *,
    cv_index: _ContextVarIndex | None = None,
) -> list[Violation]:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _scan_python_file(path, rel_path, cv_index=cv_index)
    if suffix in {".ts", ".js"}:
        return _scan_ts_js_file(path, rel_path)
    if suffix == ".go":
        return _scan_go_file(path, rel_path)
    return []


def scan_target(target: Path, *, base_dir: Path | None = None) -> ScanReport:
    """对指定文件或目录执行全规则静态扫描（无豁免原始结果）。"""
    resolved = target.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"扫描目标不存在: {target}")

    if resolved.is_file():
        root = base_dir.resolve() if base_dir is not None else resolved.parent
        rel_path = resolved.relative_to(root).as_posix()
        return ScanReport(violations=_scan_single_file(resolved, rel_path))

    root = base_dir.resolve() if base_dir is not None else resolved
    files_to_scan = [
        fp
        for fp in _iter_files_under(resolved)
        if not (fp.suffix == ".go" and fp.name.endswith("_test.go"))
    ]
    py_files = [fp for fp in files_to_scan if fp.suffix.lower() == ".py"]
    cv_index = (
        _build_contextvar_index(py_files, [resolved, root]) if py_files else None
    )

    all_violations: list[Violation] = []
    for file_path in files_to_scan:
        rel_path = file_path.relative_to(root).as_posix()
        all_violations.extend(
            _scan_single_file(file_path, rel_path, cv_index=cv_index)
        )

    all_violations.sort(key=lambda v: (v.rel_path, v.line, v.rule))
    return ScanReport(violations=all_violations)


def scan_workspace(workspace_root: Path = DEFAULT_WORKSPACE_ROOT) -> ScanReport:
    """扫描魔镜三端业务源码目录（mojing_agent / mojing-backend / MagicMirrorFrontEndV2）。"""
    ws = workspace_root.resolve()
    targets = [
        ws / "mojing_agent" / "Mojing",
        ws / "mojing-backend" / "cmd",
        ws / "mojing-backend" / "internal",
        ws / "MagicMirrorFrontEndV2" / "miniprogram",
    ]
    violations: list[Violation] = []
    for sub_target in targets:
        if sub_target.exists():
            sub_report = scan_target(sub_target, base_dir=ws)
            violations.extend(sub_report.violations)
    violations.sort(key=lambda v: (v.rel_path, v.line, v.rule))
    return ScanReport(violations=violations)


def _build_ratchet_baseline(
    raw_entries: Iterable[tuple[str, str, int, str]],
) -> dict[tuple[str, str], RatchetEntry]:
    return {
        (rel_path, rule): RatchetEntry(
            rel_path=rel_path,
            rule=rule,
            max_count=max_count,
            cleanup_issue=cleanup_issue,
        )
        for rel_path, rule, max_count, cleanup_issue in raw_entries
    }


# 存量历史遗留只减不增棘轮基线（工单 01 严禁直接改动线上业务逻辑，由后续各专项工单清零）
RATCHET_BASELINE: dict[tuple[str, str], RatchetEntry] = _build_ratchet_baseline(
    [
        # --- 第 3 类：越界直写前台账本表（工单 04 / 05 强制 100% 清零）---
        ("mojing_agent/Mojing/runtime/executors/deep_report.py", RULE_CROSS_BOUNDARY_WRITE, 3, "issue-04"),
        ("mojing_agent/Mojing/runtime/executors/skin_diary.py", RULE_CROSS_BOUNDARY_WRITE, 1, "issue-04"),
        ("mojing_agent/Mojing/subagent/deep_report/pipeline.py", RULE_CROSS_BOUNDARY_WRITE, 1, "issue-04/issue-05"),
        # --- 第 2 类：业务运行期私自 DDL 建表/建索引（工单 10 强制 100% 清零）---
        ("mojing_agent/Mojing/infra/daily_quota_ledger.py", RULE_RUNTIME_DDL, 2, "issue-10"),
        ("mojing_agent/Mojing/rag/personal_rag_store.py", RULE_RUNTIME_DDL, 6, "issue-10"),
        ("mojing_agent/Mojing/storage/document_block_meta_repo.py", RULE_RUNTIME_DDL, 2, "issue-10"),
        ("mojing_agent/Mojing/storage/postgres_database.py", RULE_RUNTIME_DDL, 58, "issue-10"),
        # --- 第 1 类：Python 存量宽泛静默 except（只减不增棘轮，随触达工单收紧清退）---
        ("mojing_agent/Mojing/agent/background/cold_path.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/agent/turn_orchestrator.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-03/issue-07"),
        ("mojing_agent/Mojing/api/request_link.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-02"),
        ("mojing_agent/Mojing/api/routes/health.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-07"),
        ("mojing_agent/Mojing/context/providers.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/context/types.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/harness/readiness/skin_diary.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("mojing_agent/Mojing/infra/daily_quota_ledger.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-10"),
        ("mojing_agent/Mojing/infra/eval_rubrics.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-03"),
        ("mojing_agent/Mojing/infra/rate_limiter.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-07"),
        ("mojing_agent/Mojing/llm/volcengine_chat_model.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-07"),
        ("mojing_agent/Mojing/memory/memory_extract.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/rag/external_report_ingestor.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/rag/personal_rag_store.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02/issue-09"),
        ("mojing_agent/Mojing/rag/skinvault_retriever.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-05"),
        ("mojing_agent/Mojing/runtime/completions/image_analysis.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("mojing_agent/Mojing/runtime/completions/skincare_cabinet.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("mojing_agent/Mojing/runtime/hosting/task_worker.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("mojing_agent/Mojing/runtime/kafka/kafka_adapter.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-04"),
        ("mojing_agent/Mojing/runtime/kafka/skin_analysis_contract.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("mojing_agent/Mojing/runtime/obligations/actions.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/skills/base.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/storage/cron_repo.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/storage/llm_cache_repo.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-10"),
        ("mojing_agent/Mojing/storage/memory_ledger_repo.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/storage/obligation_repo.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/storage/session_store.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-07"),
        ("mojing_agent/Mojing/subagent/cabinet_hitl.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/subagent/deep_report/context.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-05"),
        ("mojing_agent/Mojing/subagent/deep_report/pipeline.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("mojing_agent/Mojing/subagent/dream/workset/assets.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/subagent/dream/workset/builder.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/subagent/dream/workset/conversations.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-09"),
        ("mojing_agent/Mojing/subagent/skin_diary/context.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-05"),
        ("mojing_agent/Mojing/tools/base.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/tools/execution_runtime.py", RULE_BROAD_SILENT_EXCEPT, 2, "issue-07"),
        ("mojing_agent/Mojing/tools/registry.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/tools/retrieve_evidence.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-07"),
        ("mojing_agent/Mojing/tools/runtime_status.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        ("mojing_agent/Mojing/utils/cron_time.py", RULE_BROAD_SILENT_EXCEPT, 1, "issue-08"),
        # --- 第 1 类：小程序存量空 catch（只减不增棘轮，严防新增静默吞错）---
        ("MagicMirrorFrontEndV2/miniprogram/api/chat.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/api/deep-report.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-05"),
        ("MagicMirrorFrontEndV2/miniprogram/api/device.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/api/member-user.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/api/skin-diary.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-05"),
        ("MagicMirrorFrontEndV2/miniprogram/app.ts", RULE_BROAD_SILENT_EXCEPT, 2, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/mocks/local-private-mock.ts", RULE_BROAD_SILENT_EXCEPT, 7, "issue-05"),
        ("MagicMirrorFrontEndV2/miniprogram/package-profile/pages/nickname-edit/index.ts", RULE_BROAD_SILENT_EXCEPT, 1, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/package-report/towxml/parse/markdown/markdown.js", RULE_BROAD_SILENT_EXCEPT, 2, "vendor-frozen"),
        ("MagicMirrorFrontEndV2/miniprogram/package-scan/utils/jsqr.js", RULE_BROAD_SILENT_EXCEPT, 1, "vendor-frozen"),
        ("MagicMirrorFrontEndV2/miniprogram/package-scan/utils/qr-parser.ts", RULE_BROAD_SILENT_EXCEPT, 1, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/bind-mirror/index.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/bind-result/index.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/controllers/chat-controller.ts", RULE_BROAD_SILENT_EXCEPT, 6, "issue-06"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/controllers/generation-progress-controller.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-04"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/controllers/incremental-refresh-controller.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-04"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/controllers/voice-recorder-controller.ts", RULE_BROAD_SILENT_EXCEPT, 1, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/session-helpers.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-06"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/chat-detail/session-page.ts", RULE_BROAD_SILENT_EXCEPT, 8, "issue-06"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/device-detail/index.ts", RULE_BROAD_SILENT_EXCEPT, 6, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/device-manage/index.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/profile-edit/index.ts", RULE_BROAD_SILENT_EXCEPT, 4, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/profile/index.ts", RULE_BROAD_SILENT_EXCEPT, 3, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/pages/wifi-setup/index.ts", RULE_BROAD_SILENT_EXCEPT, 4, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/services/skincare-photo-entry.ts", RULE_BROAD_SILENT_EXCEPT, 3, "issue-05"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/ai-protocol-stream.ts", RULE_BROAD_SILENT_EXCEPT, 1, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/behavior-tracker.ts", RULE_BROAD_SILENT_EXCEPT, 3, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/bind-flow-state.ts", RULE_BROAD_SILENT_EXCEPT, 7, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/device-display-names.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/generation-progress-display.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-04"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/generation-progress-viewed.ts", RULE_BROAD_SILENT_EXCEPT, 2, "issue-04"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/hub-entry-state.ts", RULE_BROAD_SILENT_EXCEPT, 4, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/hub-result-cache.ts", RULE_BROAD_SILENT_EXCEPT, 1, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/hub-task-dismissal.ts", RULE_BROAD_SILENT_EXCEPT, 2, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/hub-temp-return.ts", RULE_BROAD_SILENT_EXCEPT, 3, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/hub-turn-state.ts", RULE_BROAD_SILENT_EXCEPT, 2, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/request.ts", RULE_BROAD_SILENT_EXCEPT, 5, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/session-cleanup.ts", RULE_BROAD_SILENT_EXCEPT, 1, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/skin-diary-tab.ts", RULE_BROAD_SILENT_EXCEPT, 2, "legacy-ratchet"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/tcp-client.ts", RULE_BROAD_SILENT_EXCEPT, 4, "issue-02"),
        ("MagicMirrorFrontEndV2/miniprogram/utils/user-info.ts", RULE_BROAD_SILENT_EXCEPT, 3, "issue-02"),
    ]
)


def evaluate_with_ratchet(
    violations: list[Violation],
    *,
    ratchet: Mapping[tuple[str, str], RatchetEntry],
    strict_zero: bool = False,
) -> RatchetEvaluation:
    """对比当前扫描结果与棘轮上限，未登记文件或超出上限 (+1) 立即以退出码 1 阻断。"""
    grouped: dict[tuple[str, str], list[Violation]] = defaultdict(list)
    for v in violations:
        grouped[(v.rel_path, v.rule)].append(v)

    blocking_errors: list[str] = []
    ratcheted_count = 0
    ratchet_summary: list[dict[str, object]] = []

    for (rel_path, rule), items in sorted(grouped.items()):
        actual = len(items)
        entry = ratchet.get((rel_path, rule))
        if strict_zero or entry is None:
            tag = (
                f"待清工单={entry.cleanup_issue}"
                if entry is not None
                else "未登记新违规(零容忍)"
            )
            for item in items:
                blocking_errors.append(
                    f"{item.rel_path}:{item.line} [{item.rule}] ({tag}) {item.message}"
                )
        elif actual > entry.max_count:
            blocking_errors.append(
                f"{rel_path} [{rule}] 突破存量棘轮上限: 存量上限={entry.max_count} (待清工单={entry.cleanup_issue}), 当前实测={actual}"
            )
            for item in items:
                blocking_errors.append(
                    f"  -> {item.rel_path}:{item.line} [{item.rule}] {item.message}"
                )
        else:
            ratcheted_count += actual
            ratchet_summary.append(
                {
                    "rel_path": rel_path,
                    "rule": rule,
                    "actual_count": actual,
                    "max_count": entry.max_count,
                    "cleanup_issue": entry.cleanup_issue,
                }
            )

    exit_code = 1 if blocking_errors else 0
    return RatchetEvaluation(
        exit_code=exit_code,
        total_violations=len(violations),
        ratcheted_count=ratcheted_count,
        blocking_errors=blocking_errors,
        ratchet_summary=ratchet_summary,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="魔镜全栈静态架构看门狗门禁")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=DEFAULT_WORKSPACE_ROOT,
        help="魔镜三端工作区根目录（默认 /home/yang/mojing）",
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="针对指定单文件或目录做零豁免扫描",
    )
    parser.add_argument(
        "--strict-zero",
        action="store_true",
        help="禁用存量棘轮豁免，要求全仓 4 类违规 100%% 清零（供工单 04/10 终验）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出结构化 JSON 结果",
    )
    args = parser.parse_args(argv)

    if args.target is not None:
        report = scan_target(args.target)
        evaluation = evaluate_with_ratchet(
            report.violations, ratchet={}, strict_zero=True
        )
    else:
        report = scan_workspace(args.workspace)
        evaluation = evaluate_with_ratchet(
            report.violations,
            ratchet=RATCHET_BASELINE,
            strict_zero=args.strict_zero,
        )

    if args.json:
        payload = {
            "exit_code": evaluation.exit_code,
            "total_violations": evaluation.total_violations,
            "ratcheted_count": evaluation.ratcheted_count,
            "blocking_errors": evaluation.blocking_errors,
            "ratchet_summary": evaluation.ratchet_summary,
            "violations": [asdict(v) for v in report.violations],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return evaluation.exit_code

    if evaluation.blocking_errors:
        print(
            f"[ARCH-WATCHDOG] FAILED: 检测到 {len(evaluation.blocking_errors)} 项阻断级架构违规："
        )
        for err in evaluation.blocking_errors:
            print(f"  {err}")
        return 1

    print(
        f"[ARCH-WATCHDOG] PASSED: 新增越界违规=0 "
        f"(存量受控棘轮项={evaluation.ratcheted_count} 条，分布于 {len(evaluation.ratchet_summary)} 项文件规则对)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
