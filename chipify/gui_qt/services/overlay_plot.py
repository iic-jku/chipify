# Copyright (c) 2026 Santiago Hofwimmer
"""
overlay_plot.py – A waveform overlay on a canvas: load, draw, hover, messages.

The Plots tab, a dashboard cell and the Schematic tab's probe panel show the
same thing with different controls around it. Each builds an
:class:`~chipify.gui_qt.services.overlay_loader.OverlayRequest` from its
controls and hands it to an :class:`OverlayPlot`, which reads the CSVs on the
worker, draws the curves in batches and explains an empty result.

The previous plot stays up, with its hover, until the new data is here, and a
request equal to the last one (new grouping, new theme) is drawn from the data
already loaded.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox, QWidget

from chipify.gui_qt.services.overlay_draw import SlicedOverlayDraw
from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
from chipify.gui_qt.widgets.helpers import wait_until
from chipify.gui_qt.widgets.mpl_canvas import MplCanvas
from chipify.plot_manager import OverlayPainter, draw_overlay_message, overlay_message
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.services.curve_hover import CurveHoverManager, CurveHoverState
from chipify.uikit.state import AppState


class OverlayPlot(QObject):
    """One surface's overlay on *canvas*.

    *group* returns the results column that colours the curves (empty for
    none). *active* is False while the canvas shows something else: a result
    that arrives then is kept but not drawn, and the hover stands down.
    """

    #: A load started; ``progress`` and then ``idle`` follow.
    loading = Signal()
    #: ``(done, total)`` files of the running load.
    progress = Signal(int, int)
    #: No load is running (any more).
    idle = Signal()

    def __init__(self, canvas: MplCanvas, app_state: AppState,
                 plot_theme: Callable[[], dict], group: Callable[[], str],
                 active: Callable[[], bool] = lambda: True,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._canvas = canvas
        self._state = app_state
        self._plot_theme = plot_theme
        self._group = group
        self._active = active
        self._data: Any = None                    # the last loaded OverlayData
        self._data_req: OverlayRequest | None = None
        self._slicer: SlicedOverlayDraw | None = None
        self._hover_state: CurveHoverState | None = None
        self._loader = OverlayLoader(self)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.failed.connect(self._on_failed)
        self._loader.progress.connect(self.progress)
        self.hover = CurveHoverManager(canvas.canvas, canvas.figure,
                                       get_state=self.hover_state)
        self.hover.connect()

    # ── State ─────────────────────────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        """True while a load or a batched draw is in progress."""
        return self._loader.busy or (self._slicer is not None and self._slicer.running)

    def wait_idle(self, timeout_ms: int = 30000) -> bool:
        """Process events until the overlay is fully drawn (for tests)."""
        return wait_until(lambda: not self.busy, timeout_ms)

    def hover_state(self) -> CurveHoverState | None:
        """The curves the tooltip describes; cached, this runs per mouse move."""
        return self._hover_state if self._active() else None

    def data_for(self, req: OverlayRequest) -> Any:
        """The loaded data when it answers *req*, else None."""
        return self._data if req == self._data_req else None

    # ── Showing ───────────────────────────────────────────────────────────────

    def show(self, req: OverlayRequest) -> None:
        """Draw *req*, from the loaded data when it is the same request."""
        data = self.data_for(req)
        if req.loadable and data is None:
            self._loader.request(req)
            self.loading.emit()
            return
        self.cancel()
        if req.error:
            self.message(req.view, req.error)
        elif req.loadable:
            self._paint(req, data)
        else:
            self.message(req.view, overlay_message(req.view, None))

    def message(self, view: str, text: str) -> None:
        """Show *text* instead of curves."""
        theme = self._plot_theme()
        self._stop_drawing()
        self.hover.invalidate()
        draw_overlay_message(self._canvas.figure, self._canvas.canvas, view,
                             text, theme, theme["bg"])
        # Nothing to hover, but still a waveform plot.
        self._hover_state = CurveHoverState({}, self._state.active_df,
                                            self._state.current_stim)

    def cancel(self) -> None:
        """Stop a running load; the previous plot stays."""
        self._loader.cancel()
        self.idle.emit()

    def forget(self) -> None:
        """Read the files again at the next :meth:`show`."""
        self._data = self._data_req = None

    def reset(self) -> None:
        """The canvas is about to show something else."""
        self.cancel()
        self._stop_drawing()
        self._hover_state = None
        self.hover.invalidate()

    # ── Loading and drawing ───────────────────────────────────────────────────

    def _on_loaded(self, req: OverlayRequest, data: Any) -> None:
        self._data, self._data_req = data, req
        self.idle.emit()
        if self._active():
            self._paint(req, data)

    def _on_failed(self, req: OverlayRequest, text: str) -> None:
        self.idle.emit()
        if self._active():
            self.message(req.view, f"Could not load the waveforms.\n({text})")

    def _stop_drawing(self) -> None:
        if self._slicer is not None:
            self._slicer.stop()
            self._slicer = None

    def _paint(self, req: OverlayRequest, data: Any) -> None:
        """Draw *data* in batches; the hover follows once every curve is on."""
        text = overlay_message(req.view, data, req.adir, req.run_ids, req.signals)
        if text:
            self.message(req.view, text)
            return
        theme = self._plot_theme()
        df = self._state.active_df
        stim = self._state.current_stim
        group_col = self._group()
        self._stop_drawing()
        # Every setup starts with fig.clf(), so the previous curves and the
        # tooltip anchored on them are gone: reset before drawing, and hand the
        # new curves to the hover manager when they are all drawn.
        self._hover_state = None
        self.hover.invalidate()
        painter = OverlayPainter(
            self._canvas.figure, data, theme=theme, bg_color=theme["bg"],
            pass_map=_tl.run_pass_map(df),
            group_map=_tl.run_group_map(df, group_col), group_label=group_col,
        )

        def _done() -> None:
            self._hover_state = CurveHoverState(
                painter.line_map, df, stim, value_text=painter.value_text,
                pick=painter.pick)
            self.hover.adopt_background()
            self.hover.prepare(self._hover_state)
            self._slicer = None

        self._slicer = SlicedOverlayDraw(self._canvas.canvas, painter,
                                         on_done=_done, parent=self)
        self._slicer.start()

    # ── Export ────────────────────────────────────────────────────────────────

    def export_latex(self, parent: QWidget, req: OverlayRequest) -> None:
        """Write *req* as pgfplots CSV + .tex, with the curves on screen when
        they are its."""
        from chipify.gui_qt.services.latex_export import export_overlay_latex
        if req.error:
            QMessageBox.information(parent, "TeX Export", req.error)
            return
        data = self.data_for(req)
        if data is None and req.groups and req.loadable:
            data = req.load()
        df = self._state.active_df
        group_col = self._group()
        export_overlay_latex(
            parent, req.view, req.adir, list(req.run_ids), list(req.signals),
            req.equation_dicts,
            group_map=_tl.run_group_map(df, group_col), group_label=group_col,
            pass_map=_tl.run_pass_map(df), window=req.window,
            data=data,
        )
