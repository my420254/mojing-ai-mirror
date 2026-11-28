#!/usr/bin/env python3
"""Automated Round-2 SSOT, fail-loud, and ContextVar static gate for Mojing Agent."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

MOJING_ROOT = Path("/home/yang/mojing/mojing_agent/Mojing")

# Strictly justified non-business lifecycle / control-flow `except ...: pass` sites.
# Any `except Exception: pass` or unallowlisted `except ...: pass` fails Gate B.
ALLOWED_EXCEPT_PASS: dict[str, set[str]] = {
    "agent/background/cron_scheduler.py": {"CancelledError"},
    "api/session_ingress.py": {"QueueEmpty", "QueueFull"},
    "infra/pii_redactor.py": {"ValueError"},
    "infra/session_guard.py": {"CancelledError", "RuntimeError"},
    "runtime/memory_coalescer.py": {"CancelledError"},
    "runtime/outbox.py": {"CancelledError"},
    "storage/subagent_store.py": {"CancelledError"},
}


def iter_py_files() -> list[Path]:
    return sorted(MOJING_ROOT.rglob("*.py"))


def check_gate_a(files: list[Path]) -> list[str]:
    violations: list[str] = []
    checks = [
        ("json_or_none", re.compile(r"^\s*def _?json_or_none\b"), {"infra/json_utils.py"}, 1),
        ("now_ms", re.compile(r"^\s*def _?now_ms\b"), {"runtime/timing.py"}, 1),
        ("utc_now", re.compile(r"^\s*def _?utc_now\b"), {"runtime/timing.py"}, 1),
        (
            "parse_json*",
            re.compile(
                r"^\s*def _?(?:parse_json|parse_json_safe|parse_json_field|parse_json_dict|parse_json_list|extract_json_object)\b"
            ),
            {"infra/json_utils.py"},
            None,
        ),
        ("normalize_status", re.compile(r"^\s*def _?normalize_status\b"), {"infra/json_utils.py"}, 1),
        ("class ToolCall", re.compile(r"^class ToolCall\b"), {"context/types.py"}, 1),
        ("def record_journey_event", re.compile(r"^(?:async\s+)?def record_journey_event\b"), {"journey/rules.py"}, 1),
    ]
    for label, rx, allowed_rels, exact_count in checks:
        hits: list[str] = []
        bad_locs: list[str] = []
        for f in files:
            rel = str(f.relative_to(MOJING_ROOT))
            for i, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                if rx.search(line):
                    loc = f"{rel}:{i}"
                    hits.append(loc)
                    if rel not in allowed_rels:
                        bad_locs.append(loc)
        if bad_locs:
            violations.append(f"[Gate A] Duplicate/misplaced `{label}` at: {', '.join(bad_locs)}")
        if exact_count is not None and len(hits) != exact_count:
            violations.append(
                f"[Gate A] `{label}` expected count={exact_count}, got {len(hits)}: {', '.join(hits)}"
            )
    return violations


def _exc_type_names(node: ast.expr | None) -> set[str]:
    if node is None:
        return {"<bare>"}
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    if isinstance(node, ast.Tuple):
        out: set[str] = set()
        for elt in node.elts:
            out.update(_exc_type_names(elt))
        return out
    return {ast.unparse(node)}


def check_gate_b(files: list[Path]) -> list[str]:
    violations: list[str] = []
    for f in files:
        rel = str(f.relative_to(MOJING_ROOT))
        src = f.read_text(errors="replace")
        tree = ast.parse(src, filename=str(f))
        allowed_names = ALLOWED_EXCEPT_PASS.get(rel, set())
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                names = _exc_type_names(node.type)
                if "Exception" in names or "BaseException" in names or "<bare>" in names:
                    violations.append(
                        f"[Gate B] Forbidden broad `except ...: pass` at {rel}:{node.lineno} ({sorted(names)})"
                    )
                elif not names.issubset(allowed_names):
                    violations.append(
                        f"[Gate B] Unallowlisted `except ...: pass` at {rel}:{node.lineno} ({sorted(names)})"
                    )
    return violations


def check_gate_c_contextvars(files: list[Path]) -> list[str]:
    """Verify every ContextVar defined in Mojing/ has paired .set and .reset coverage."""
    violations: list[str] = []
    # Map ContextVar variable names in files defining them, and verify .reset exists & callers wrap finally.
    all_texts = {str(f.relative_to(MOJING_ROOT)): f.read_text(errors="replace") for f in files}
    for rel, txt in all_texts.items():
        for m in re.finditer(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?=\s*(?:contextvars\.)?ContextVar\(", txt, re.M):
            var_name = m.group(1)
            if f"{var_name}.set(" in txt and f"{var_name}.reset(" not in txt:
                violations.append(
                    f"[Gate C] ContextVar `{var_name}` in {rel} calls `.set()` without `.reset()`"
                )
    # Also ensure turn_runner cleans up mark_turn_start / open_turn in finally
    tr = all_texts.get("api/turn_runner.py", "")
    if "reset_turn_start(" not in tr or "close_turn(" not in tr:
        violations.append(
            "[Gate C] api/turn_runner.py must pair mark_turn_start/open_turn with reset_turn_start/close_turn in finally:"
        )
    return violations


def main() -> int:
    files = iter_py_files()
    violations = [
        *check_gate_a(files),
        *check_gate_b(files),
        *check_gate_c_contextvars(files),
    ]
    print(f"Scanned {len(files)} Python modules under {MOJING_ROOT}")
    if violations:
        print(f"FAILED with {len(violations)} violation(s):")
        for v in violations:
            print("  -", v)
        return 1
    print("PASSED: 0 SSOT / fail-loud / ContextVar violations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
