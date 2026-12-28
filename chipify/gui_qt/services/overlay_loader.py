# Copyright (c) 2026 Santiago Hofwimmer
"""
overlay_loader.py – Load waveform overlays off the GUI thread.

Reading the per-run CSVs of an overlay is the slow part of showing it (a
900-run folder took about a second, a 5000-sample sweep several), and it used
to run inside the draw on the GUI thread, freezing the window. Here it runs in
:func:`chipify.overlay_data.load_overlay` on a worker thread, and the result
comes back to the GUI thread as a Qt signal.

One process-wide pool with a single thread serves every surface (the Plots tab
and each dashboard cell): parsing holds the GIL often enough that a second
thread gained little and four were slower than one, and the shared
``overlay_data.CACHE`` makes the second of two surfaces showing the same files
nearly free. Each surface owns an :class:`OverlayLoader`, whose generation
counter drops a result that arrives after a newer request — a selection
changed during a load wins — and whose cancel flag stops the worker between
two files.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, QRunnable, Signal

from chipify import overlay_data
from chipify.buses import SignalGroup
from chipify.gui_qt.services.worker_pool import SingleThreadPool

log = logging.getLogger("chipify.gui_qt.services.overlay_loader")

#: Least time between two progress signals, so a 5000-file load does not
#: queue 5000 events for the GUI thread.
_PROGRESS_INTERVAL_S = 0.05

_POOL = SingleThreadPool()


@dataclass(frozen=True)
class OverlayRequest:
    """Everything a load needs, as plain values built on the GUI thread.

    The worker never touches the results frame, AppState or a widget. Equal
    requests load equal data, which lets a surface redraw (new grouping, new
    theme) from what it already has.
    """

    view: str
    adir: str
    run_ids: tuple[str, ...]
    signals: tuple[str, ...]
    equations: tuple[tuple[str, str], ...] = ()
    window: str = ""
    #: Only this testbench's files; empty for every testbench's.
    testbench: str = ""
    #: The lanes of a stacked plot; empty for an overlay.
    groups: tuple[SignalGroup, ...] = ()
    #: Why the selection cannot be drawn, shown instead of it.
    error: str = ""

    @classmethod
    def build(cls, view: str, adir: str, run_ids, signals, equations=None,
              window: str = "", testbench: str = "", groups=(),
              error: str = "") -> "OverlayRequest":
        eqs = tuple((str(e.get("name", "")), str(e.get("expr", "")))
                    for e in (equations or []))
        return cls(view, str(adir or ""), tuple(run_ids or ()),
                   tuple(signals or ()), eqs, window if view == "spectrum" else "", testbench,
                   tuple(groups), error)

    @property
    def equation_dicts(self) -> list[dict[str, str]]:
        return [{"name": n, "expr": e} for n, e in self.equations]

    @property
    def loadable(self) -> bool:
        """False when there is nothing to read (the overlay's empty state)."""
        return bool(self.adir and self.run_ids and self.signals and not self.error)

    def load(self, **kw) -> overlay_data.OverlayData:
        """Read it, here and now. *kw*: ``cancel`` and ``progress``."""
        return overlay_data.load_overlay(
            self.view, self.adir, list(self.run_ids), list(self.signals),
            equations=self.equation_dicts, window=self.window,
            testbench=self.testbench, groups=self.groups, **kw)


class _Emitter(QObject):
    progress = Signal(int, int, int)       # generation, done, total
    finished = Signal(int, object)         # generation, OverlayData | Exception


class _LoadTask(QRunnable):
    def __init__(self, request: OverlayRequest, generation: int,
                 cancel: threading.Event, emitter: _Emitter) -> None:
        super().__init__()
        self._request = request
        self._generation = generation
        self._cancel = cancel
        self._emitter = emitter
        self._last_progress = 0.0

    def _progress(self, done: int, total: int) -> None:
        now = time.monotonic()
        if done == total or now - self._last_progress >= _PROGRESS_INTERVAL_S:
            self._last_progress = now
            self._emitter.progress.emit(self._generation, done, total)

    def run(self) -> None:  # noqa: D401 — QRunnable API
        req = self._request
        result: object
        try:
            if self._cancel.is_set():
                result = overlay_data.OverlayData(view=req.view,
                                                  signals=list(req.signals),
                                                  cancelled=True)
            else:
                result = req.load(cancel=self._cancel.is_set, progress=self._progress)
        except Exception as exc:  # noqa: BLE001 — reported to the surface
            log.debug("Overlay load failed.", exc_info=True)
            result = exc
        finally:
            _POOL.done(self._cancel)
        try:
            self._emitter.finished.emit(self._generation, result)
        except RuntimeError:      # the surface was deleted meanwhile
            pass


class OverlayLoader(QObject):
    """One surface's handle on the shared overlay worker.

    Signals carry the request they answer, so the surface can check it is
    still the one on screen.
    """

    #: ``(request, OverlayData)`` of the newest request.
    loaded = Signal(object, object)
    #: ``(request, message)`` when the load raised.
    failed = Signal(object, str)
    #: ``(done, total)`` files of the newest request.
    progress = Signal(int, int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._cancel: threading.Event | None = None
        self._request: OverlayRequest | None = None
        self._emitter = _Emitter(self)
        self._emitter.progress.connect(self._on_progress)
        self._emitter.finished.connect(self._on_finished)

    @property
    def busy(self) -> bool:
        return self._request is not None

    @property
    def pending_request(self) -> OverlayRequest | None:
        return self._request

    def request(self, req: OverlayRequest) -> int:
        """Start loading *req*, superseding any load still running."""
        self.cancel()
        self._generation += 1
        self._request = req
        self._cancel = threading.Event()
        _POOL.start(_LoadTask(req, self._generation, self._cancel, self._emitter),
                    self._cancel)
        return self._generation

    def cancel(self) -> None:
        """Stop the current load; its result, if any, is dropped."""
        if self._cancel is not None:
            self._cancel.set()
        self._cancel = None
        self._request = None
        self._generation += 1

    def _on_progress(self, generation: int, done: int, total: int) -> None:
        if generation == self._generation:
            self.progress.emit(done, total)

    def _on_finished(self, generation: int, result: object) -> None:
        if generation != self._generation or self._request is None:
            return
        req, self._request, self._cancel = self._request, None, None
        if isinstance(result, Exception):
            self.failed.emit(req, str(result))
        elif not getattr(result, "cancelled", False):
            self.loaded.emit(req, result)
