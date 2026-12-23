# Copyright (c) 2026 Santiago Hofwimmer
"""
worker_pool.py – A lazily created single-thread pool that stops its jobs on quit.

Each background loader owns one, so a slow xschem netlist never holds up other
loads. A job registers the cancel event it
polls; before the application tears Qt down, every registered event is set and
the pool waits for its worker.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QCoreApplication, QRunnable, QThreadPool


class SingleThreadPool:
    """One worker thread, created on first use, shut down on ``aboutToQuit``."""

    def __init__(self) -> None:
        self._pool: QThreadPool | None = None
        self._cancel_events: set[threading.Event] = set()

    def start(self, task: QRunnable, cancel: threading.Event) -> None:
        """Queue *task*; *cancel* is set if the application quits first."""
        self._cancel_events.add(cancel)
        self._thread_pool().start(task)

    def done(self, cancel: threading.Event) -> None:
        """Forget *cancel*; call it when the task that polls it has finished."""
        self._cancel_events.discard(cancel)

    def _thread_pool(self) -> QThreadPool:
        if self._pool is None:
            self._pool = QThreadPool()
            self._pool.setMaxThreadCount(1)
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.shutdown)
        return self._pool

    def shutdown(self) -> None:
        """Stop every job and wait for the worker."""
        for ev in list(self._cancel_events):
            ev.set()
        if self._pool is not None:
            self._pool.clear()
            self._pool.waitForDone(5000)
