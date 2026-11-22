"""进程内后台常驻协程、队列与连接资源的统一托管包。"""

from Mojing.runtime.hosting.lifecycle import ApplicationLifecycle
from Mojing.runtime.hosting.task_worker import FinalFailureHandler, TaskExecutor, TaskWorker
from Mojing.runtime.hosting.workers import (
    ManagedTaskWorker,
    WorkerBundle,
    WorkerSpec,
    build_task_workers,
)

__all__ = [
    "ApplicationLifecycle",
    "FinalFailureHandler",
    "ManagedTaskWorker",
    "TaskExecutor",
    "TaskWorker",
    "WorkerBundle",
    "WorkerSpec",
    "build_task_workers",
]
