# Copyright (c) 2026 Santiago Hofwimmer
"""
schematic_loader.py – Run the Schematic tab's xschem calls off the GUI thread.

An SVG export takes about 0.1 s, netlisting a deep testbench for its tree more
than a second; either would freeze the window on the GUI thread. A generation
counter drops a result that arrives after a newer request, and cancelling sets
the event the job's ``should_stop`` reads, which kills xschem.

The pool is its own single thread, so a netlist that takes a second holds up no
other loads.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Signal

from chipify.gui_qt.services.worker_pool import SingleThreadPool

log = logging.getLogger("chipify.gui_qt.services.schematic_loader")

#: Quitting sets every job's cancel event, which kills its xschem.
_POOL = SingleThreadPool()


#: A job gets the ``should_stop`` callable to pass on to xschem.
Job = Callable[[Callable[[], bool]], object]


class _Emitter(QObject):
    finished = Signal(int, object)          # generation, result | Exception


class _Task(QRunnable):
    def __init__(self, job: Job, generation: int, cancel: threading.Event,
                 emitter: _Emitter) -> None:
        super().__init__()
        self._job = job
        self._generation = generation
        self._cancel = cancel
        self._emitter = emitter

    def run(self) -> None:  # noqa: D401 — QRunnable API
        result: object
        try:
            if self._cancel.is_set():
                result = InterruptedError("cancelled")
            else:
                result = self._job(self._cancel.is_set)
        except Exception as exc:  # noqa: BLE001 — reported to the tab
            log.debug("Schematic job failed.", exc_info=True)
            result = exc
        finally:
            _POOL.done(self._cancel)
        try:
            self._emitter.finished.emit(self._generation, result)
        except RuntimeError:      # the tab was deleted meanwhile
            pass


class SchematicLoader(QObject):
    """One kind of job (picture or tree) of the Schematic tab; newest wins."""

    #: ``(tag, result)`` of the newest request.
    loaded = Signal(object, object)
    #: ``(tag, message)`` when the newest request raised.
    failed = Signal(object, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._cancel: threading.Event | None = None
        self._tag: object = None
        self._busy = False
        self._emitter = _Emitter(self)
        self._emitter.finished.connect(self._on_finished)

    @property
    def busy(self) -> bool:
        return self._busy

    def request(self, tag: object, job: Job) -> None:
        """Run *job* on the worker, superseding (and stopping) the last one."""
        self.cancel()
        self._generation += 1
        self._tag = tag
        self._busy = True
        self._cancel = threading.Event()
        _POOL.start(_Task(job, self._generation, self._cancel, self._emitter),
                    self._cancel)

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        self._cancel = None
        self._busy = False
        self._generation += 1

    def _on_finished(self, generation: int, result: object) -> None:
        if generation != self._generation or not self._busy:
            return
        self._busy, self._cancel = False, None
        if isinstance(result, InterruptedError):
            return
        if isinstance(result, Exception):
            self.failed.emit(self._tag, str(result))
        else:
            self.loaded.emit(self._tag, result)
