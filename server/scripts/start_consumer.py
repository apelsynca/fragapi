"""Hold the Compose worker/scheduler before importing Taskiq during recovery."""

import os
import signal
import sys

from src.config import settings

if __name__ == "__main__":
    if settings.recovery_maintenance:
        print(
            "Balance recovery maintenance: task processing paused until redeployment.",
            flush=True,
        )
        while True:
            signal.pause()
    os.execvp("taskiq", ["taskiq", *sys.argv[1:]])
