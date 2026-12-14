"""Injectable run executors.

Production uses a daemon thread so ``POST /runs`` and ``POST /verify`` can
return an accepted response while the pipeline runs. Tests install a
synchronous executor instead of relying on pytest detection inside handlers.
"""
from __future__ import annotations

import threading
from typing import Callable, Protocol


class ExecutionHandle(Protocol):
    """Handle returned when a task is submitted."""

    synchronous: bool

    def wait(self) -> None:
        """Wait for the task to finish."""


class _ImmediateHandle:
    synchronous = True

    def wait(self) -> None:
        return None


class _ThreadHandle:
    synchronous = False

    def __init__(self, thread: threading.Thread) -> None:
        self._thread = thread

    def wait(self) -> None:
        self._thread.join()


class Executor(Protocol):
    synchronous: bool

    def submit(self, task: Callable[[], None]) -> ExecutionHandle:
        """Run or schedule *task* and return a handle."""


class SynchronousExecutor:
    """Run the task in the caller's thread (used by tests)."""

    synchronous = True

    def submit(self, task: Callable[[], None]) -> ExecutionHandle:
        task()
        return _ImmediateHandle()


class ThreadExecutor:
    """Run the task in a daemon background thread (production default)."""

    synchronous = False

    def submit(self, task: Callable[[], None]) -> ExecutionHandle:
        thread = threading.Thread(target=task, daemon=True)
        thread.start()
        return _ThreadHandle(thread)


_default_executor: Executor = ThreadExecutor()


def get_executor() -> Executor:
    return _default_executor


def set_executor(executor: Executor) -> None:
    global _default_executor
    _default_executor = executor
