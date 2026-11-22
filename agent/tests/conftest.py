"""Pytest process defaults for the local test suite."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

# Preload real third-party packages when available so per-file
# sys.modules.setdefault(...) fallbacks cannot poison later tests.
for _pkg in ("yaml", "httpx", "loguru", "dotenv"):
    try:
        __import__(_pkg)
    except ImportError:
        pass
