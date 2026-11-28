from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from Mojing.runtime.timing import now_ms


@dataclass(slots=True)
class MemorySnapshot:
    items: list[dict[str, Any]] = field(default_factory=list)
    source: str = "main"
    captured_at_ms: int = field(default_factory=now_ms)
