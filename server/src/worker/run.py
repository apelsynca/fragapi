from src import tasks
from src.config import settings
from src.logging import configure as configure_logging
from src.worker import broker, scheduler

# Also block custom Taskiq invocations that bypass the Compose pause wrapper.
if settings.recovery_maintenance:
    raise RuntimeError("Task processing disabled during recovery maintenance")

configure_logging(logtide_service="worker")


__all__ = ["broker", "scheduler", "tasks"]
