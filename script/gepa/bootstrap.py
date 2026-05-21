"""Shared path bootstrap for the SimpleClaw GEPA harness."""

from __future__ import annotations

import sys
from pathlib import Path


def ensure_repo_paths() -> tuple[Path, Path, Path]:
    """Ensure SimpleClaw and the sibling GEPA clone are importable."""
    simpleclaw_root = Path(__file__).resolve().parents[2]
    agent_root = Path(__file__).resolve().parents[3]
    gepa_src = agent_root / "gepa" / "src"

    for path in (simpleclaw_root, gepa_src):
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)
    return simpleclaw_root, agent_root, gepa_src
