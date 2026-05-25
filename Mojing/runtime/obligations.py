"""Compatibility exports for obligation dispatching."""

from __future__ import annotations

from Mojing.runtime.obligation_actions import (
    ACTION_GENERATE_DEEP_REPORT,
    ACTION_GENERATE_SKIN_DIARY,
    DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
    ObligationRuntimeTask,
    build_obligation_runtime_task,
)
from Mojing.runtime.obligation_dispatcher import dispatch_obligations_for_dependency

__all__ = [
    "ACTION_GENERATE_SKIN_DIARY",
    "ACTION_GENERATE_DEEP_REPORT",
    "DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED",
    "ObligationRuntimeTask",
    "build_obligation_runtime_task",
    "dispatch_obligations_for_dependency",
]
