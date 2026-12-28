# Copyright (c) 2026 Santiago Hofwimmer
"""
overlay_draw.py – Draw a loaded waveform overlay without freezing the GUI.

Creating and rendering a matplotlib curve costs about half a millisecond, so a
few thousand overlaid runs blocked the GUI thread for seconds in one
``canvas.draw()``. Merging curves into fewer artists or a LineCollection does
not render faster, so the work is spread instead:

1. :meth:`OverlayPainter.setup` builds the axes with their final limits (the
   worker computed them from the data), and one ``canvas.draw()`` renders that
   empty frame.
2. Each event-loop turn adds curves for about :data:`BUDGET_MS`, renders just
   those onto the canvas buffer (``Axes.draw_artist``) and ``blit``\\ s the
   result, so the window stays responsive and the plot fills in.
3. The legend, a stacked plot's value texts and the spines are drawn again on top (a full draw puts them
   above the curves), and the curve hover adopts the finished buffer as its
   blit background.

No full redraw follows: it would be the blocking render again. The figure holds
exactly the artists a one-pass draw creates, so a later full draw (resize, pan,
zoom, export) gives the same picture.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer

log = logging.getLogger("chipify.gui_qt.services.overlay_draw")

#: Time per event-loop turn spent on curves. A turn also blits the canvas and
#: now and then collects garbage, so this stays well below the 100 ms at which
#: a GUI starts to feel stuck (measured: 40 ms gave turns of up to 110 ms).
BUDGET_MS = 25.0

#: Curves created before the clock is read again (about 2 ms each).
_STEP = 4


class SlicedOverlayDraw(QObject):
    """Draws one :class:`~chipify.plot_manager.OverlayPainter` in batches.

    *on_done* runs once the last curve is on screen; :meth:`stop` abandons the
    draw (a newer one replaces it) without calling it.
    """

    def __init__(self, canvas, painter, on_done: Callable[[], None] | None = None,
                 parent: QObject | None = None, budget_ms: float = BUDGET_MS) -> None:
        super().__init__(parent)
        self._canvas = canvas
        self._painter = painter
        self._on_done = on_done
        self._budget = budget_ms / 1000.0
        self._stopped = False
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        painter = self._painter
        painter.setup(fixed_limits=True)
        painter.layout()
        self._running = True
        # Layout and the first render in separate turns: together they took
        # about 90 ms on a large window.
        QTimer.singleShot(0, self._frame)

    def _frame(self) -> None:
        """Render the empty frame (axes, final limits) the curves go onto."""
        if self._stopped:
            return
        self._canvas.draw()
        if self._painter.done:
            self._finish()
        else:
            QTimer.singleShot(0, self._step)

    def stop(self) -> None:
        self._stopped = True
        self._running = False

    def _step(self) -> None:
        if self._stopped:
            return
        painter = self._painter
        t0 = time.perf_counter()
        try:
            while not painter.done and time.perf_counter() - t0 < self._budget:
                for line in painter.add(_STEP):
                    line.axes.draw_artist(line)
            self._canvas.blit(painter.fig.bbox)
        except Exception:  # noqa: BLE001 — a canvas that cannot blit
            log.debug("Incremental overlay draw failed; drawing in one go.",
                      exc_info=True)
            painter.add()
            painter.finish()
            self._canvas.draw()
            self._done()
            return
        if painter.done:
            self._finish()
        else:
            QTimer.singleShot(0, self._step)

    def _finish(self) -> None:
        painter = self._painter
        legend = painter.finish()
        try:
            for ax in painter.axes.values():
                for spine in ax.spines.values():
                    ax.draw_artist(spine)
            for artist in painter.on_top or [legend]:
                artist.axes.draw_artist(artist)
            self._canvas.blit(painter.fig.bbox)
        except Exception:  # noqa: BLE001
            log.debug("Could not blit the legend; drawing in one go.", exc_info=True)
            self._canvas.draw()
        self._done()

    def _done(self) -> None:
        self._running = False
        if not self._stopped and self._on_done is not None:
            self._on_done()
