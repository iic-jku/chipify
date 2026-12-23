# Copyright (c) 2026 Santiago Hofwimmer
"""
plots_tab.py – Waveform overlays (Transient / DC sweep / Bode / Noise / Spectrum).

Reuses the shared, framework-agnostic
:mod:`chipify.uikit.services.transient_loader` (directory resolution, signal
discovery, run selection) and :mod:`chipify.overlay_data` (the CSVs), and draws
through ``plot_manager.OverlayPainter``. This tab supplies the Qt controls:
waveform view, run-selection mode, a multi-select signal list, and the window
for the spectrum.

The CSVs are read on a worker thread (``services/overlay_loader``) and the
curves drawn in batches (``services/overlay_draw``), so a large overlay costs
time, not a frozen window; the previous plot stays up until the new one starts
drawing. A change that needs no new data (grouping, theme) redraws from the
data already loaded; Refresh reads the files again.

Unlike the histogram/analytics tabs this one reads per-run CSVs from disk, so it
redraws on completed loads (``data_changed``) only — not on every live chunk —
and only while it is on screen: a hidden tab marks itself stale and redraws
when it is shown.
"""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chipify import data_loader as _dl
from chipify import settings
from chipify import spectrum as _spectrum
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.services.curve_hover import CurveHoverManager, CurveHoverState
from chipify.uikit.state import AppState
from chipify.gui_qt.services.overlay_draw import SlicedOverlayDraw
from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
from chipify.gui_qt.widgets.helpers import (compact_combo, deferred,
                                          hidden_in_shown_window, wait_until)
from chipify.gui_qt.widgets.mpl_canvas import MplCanvas
from chipify.plot_manager import OverlayPainter, draw_overlay_message, overlay_message

log = logging.getLogger("chipify.gui_qt.tabs.plots")


def _int_or(text: str, default: int) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        return default

_RUN_MODES = list(_tl.RUN_MODE_LABELS)


class PlotsTab(QWidget):
    """Per-run waveform overlay for the waveform views."""

    def __init__(
        self,
        app_state: AppState,
        plot_theme: Callable[[], dict],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._state = app_state
        self._plot_theme = plot_theme
        self._hover_state: CurveHoverState | None = None
        self._data = None                         # the last loaded OverlayData
        self._data_req: OverlayRequest | None = None
        self._slicer: SlicedOverlayDraw | None = None
        self._stale = False

        self._loader = OverlayLoader(self)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.failed.connect(self._on_failed)
        self._loader.progress.connect(self._on_progress)

        self._build_ui()
        self.canvas.set_background(self._plot_theme()["bg"])
        self._hover = CurveHoverManager(
            self.canvas.canvas, self.canvas.figure, get_state=self._curve_state,
        )
        self._hover.connect()
        self._state.data_changed.connect(self._on_data_changed)

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        controls.setSpacing(8)

        self.kind_combo = QComboBox()
        self.kind_combo.addItems(list(_tl.KIND_LABELS))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(_RUN_MODES)
        for _c in (self.kind_combo, self.mode_combo):
            compact_combo(_c, length=12)
        self.group_combo = QComboBox()
        self.group_combo.addItems(["None"])
        compact_combo(self.group_combo, length=12)
        self.group_combo.setToolTip(
            "Colour the curves by a swept input parameter (temp, corner, …) "
            "instead of by run index."
        )
        self.n_edit = QLineEdit("10")
        self.n_edit.setFixedWidth(90)
        self.n_edit.setPlaceholderText("N or ids…")
        self.window_label = QLabel("Window:")
        self.window_combo = QComboBox()
        for key in _spectrum.WINDOWS:
            self.window_combo.addItem(_spectrum.WINDOW_LABELS[key], key)
        compact_combo(self.window_combo, length=12)
        self.window_combo.setToolTip(
            "FFT window. Hann suits most signals; Blackman-Harris shows "
            "harmonics far below the fundamental; Rectangular is exact only "
            "when the simulated time holds a whole number of periods."
        )
        self.btn_refresh = QPushButton("↺ Refresh")
        self.btn_refresh.setToolTip("Read the waveform files again.")
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setToolTip("Stop loading; the previous plot stays.")
        self.btn_cancel.setVisible(False)

        controls.addWidget(QLabel("Mode:"))
        controls.addWidget(self.kind_combo)
        controls.addWidget(QLabel("Runs:"))
        controls.addWidget(self.mode_combo)
        controls.addWidget(self.n_edit)
        controls.addWidget(QLabel("Group by:"))
        controls.addWidget(self.group_combo)
        controls.addWidget(self.window_label)
        controls.addWidget(self.window_combo)
        controls.addStretch(1)
        controls.addWidget(self.status_label)
        controls.addWidget(self.btn_cancel)
        self.btn_export = QPushButton("Export…")
        self.btn_export.clicked.connect(self._export)
        controls.addWidget(self.btn_export)
        self.btn_latex = QPushButton("TeX Export")
        self.btn_latex.clicked.connect(self._export_latex)
        controls.addWidget(self.btn_latex)
        controls.addWidget(self.btn_refresh)
        layout.addLayout(controls)

        body = QHBoxLayout()
        body.setSpacing(8)

        sig_panel = QVBoxLayout()
        sig_panel.setSpacing(4)
        sig_panel.addWidget(QLabel("Signals"))
        self.signal_list = QListWidget()
        self.signal_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.signal_list.setFixedWidth(170)
        sig_panel.addWidget(self.signal_list, stretch=1)
        self.btn_select_all = QPushButton("Select All")
        sig_panel.addWidget(self.btn_select_all)
        body.addLayout(sig_panel)

        self.canvas = MplCanvas(figsize=(8, 5))
        body.addWidget(self.canvas, stretch=1)
        layout.addLayout(body, stretch=1)

        self.kind_combo.currentIndexChanged.connect(deferred(self._on_kind_change))
        self.mode_combo.currentIndexChanged.connect(deferred(self._on_mode_change))
        self.group_combo.currentIndexChanged.connect(deferred(self._redraw))
        self.window_combo.currentIndexChanged.connect(deferred(self._redraw))
        self.btn_refresh.clicked.connect(self._refresh)
        self.btn_cancel.clicked.connect(self._cancel_load)
        self.btn_select_all.clicked.connect(self.signal_list.selectAll)
        self._apply_mode_visibility()
        self._apply_view_controls()

    # ── Control handlers ──────────────────────────────────────────────────────

    def _current_kind(self) -> str:
        """Analysis kind whose CSVs the selected view reads."""
        return _tl.kind_for_label(self.kind_combo.currentText())

    def _current_view(self) -> str:
        return _tl.view_for_label(self.kind_combo.currentText())

    def _apply_mode_visibility(self) -> None:
        self.n_edit.setVisible(self.mode_combo.currentText() in ("First N", "Custom IDs"))

    def _apply_view_controls(self) -> None:
        """The window selector belongs to the spectrum."""
        spectrum = self._current_view() == "spectrum"
        self.window_label.setVisible(spectrum)
        self.window_combo.setVisible(spectrum)

    def _on_mode_change(self, *_a) -> None:
        self._apply_mode_visibility()
        self._redraw()

    def _on_kind_change(self, *_a) -> None:
        self._apply_view_controls()
        self._refresh_signal_list()
        self._redraw()

    def _on_data_changed(self, df=None, stim=None, switch_tab=False, **_kw) -> None:
        self._refresh_group_options(df, stim)
        self._refresh_signal_list()
        if hidden_in_shown_window(self):
            self._stale = True
        else:
            self._redraw()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        if self._stale:
            self._redraw()

    def _refresh_group_options(self, df, stim) -> None:
        """Offer the genuinely swept parameters, as the Histogram tab does."""
        if df is None or stim is None:
            return
        items = ["None"] + _dl.compute_plot_cols(df, stim).sweep_params
        current = self.group_combo.currentText()
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItems(items)
        if current in items:
            self.group_combo.setCurrentText(current)
        self.group_combo.blockSignals(False)

    def _current_group(self) -> str:
        text = self.group_combo.currentText()
        return "" if text in ("", "None") else text

    # ── Signal list ───────────────────────────────────────────────────────────

    def _refresh_signal_list(self) -> None:
        """Populate the signal list from the stim's analyses for this kind."""
        stim = self._state.current_stim
        seen = _tl.list_kind_signals(stim, self._current_kind()) if stim else []

        # Preserve the user's selection across refreshes (e.g. after an
        # equation edit). Signals that were not in the old list at all — a
        # freshly added equation — start selected so they show up immediately.
        old_items = {self.signal_list.item(i).text()
                     for i in range(self.signal_list.count())}
        prev_selected = {i.text() for i in self.signal_list.selectedItems()}
        self.signal_list.clear()
        self.signal_list.addItems(seen)
        if old_items:
            for i in range(self.signal_list.count()):
                item = self.signal_list.item(i)
                item.setSelected(item.text() in prev_selected
                                 or item.text() not in old_items)
        else:
            self.signal_list.selectAll()

    def _tran_equations(self) -> list[dict[str, str]]:
        from chipify.uikit.services import equation_service as _eq_svc
        return _eq_svc.transient_equations(self._state.current_stim)

    # ── Selection ─────────────────────────────────────────────────────────────

    def _resolve_dir(self) -> str:
        df = self._state.active_df
        if df is None:
            import pandas as pd
            df = pd.DataFrame()
        return _tl.resolve_analysis_dir(df, settings.OUT_DIR, self._current_kind())

    def _selected_run_ids(self, df) -> list[str]:
        """Run ids for the selected mode (shared with the dashboard and reports)."""
        return _tl.select_run_ids(
            df, self.mode_combo.currentText(),
            n=_int_or(self.n_edit.text(), 10), custom=self.n_edit.text(),
        )

    def _current_request(self) -> OverlayRequest:
        """What the current controls ask to be drawn, as a loader request."""
        df = self._state.active_df
        view = self._current_view()
        signals = [i.text() for i in self.signal_list.selectedItems()]
        if df is None:
            return OverlayRequest.build(view, "", [], signals)
        return OverlayRequest.build(
            view, self._resolve_dir(), self._selected_run_ids(df), signals,
            self._tran_equations() if self._current_kind() == "transient" else [],
            self.window_combo.currentData() or "",
        )

    # ── Export ────────────────────────────────────────────────────────────────

    def _export(self) -> None:
        from chipify.gui_qt.services.figure_export import export_figure
        export_figure(
            self, self.canvas.figure,
            self.kind_combo.currentText().lower().replace(" ", "_"), self._plot_theme(),
        )

    def _export_latex(self) -> None:
        """Export the current overlay selection as pgfplots CSV + .tex."""
        from chipify.gui_qt.services.latex_export import export_overlay_latex
        df = self._state.active_df
        req = self._current_request()
        group_col = self._current_group()
        export_overlay_latex(
            self, req.view, req.adir, list(req.run_ids), list(req.signals),
            req.equation_dicts,
            group_map=_tl.run_group_map(df, group_col), group_label=group_col,
            pass_map=_tl.run_pass_map(df), window=req.window,
            data=self._data if req == self._data_req else None,
        )

    # ── Loading and drawing ───────────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        """True while a load or a batched draw is in progress."""
        return self._loader.busy or (self._slicer is not None and self._slicer.running)

    def wait_idle(self, timeout_ms: int = 30000) -> bool:
        """Process events until the overlay is fully drawn (for tests)."""
        return wait_until(lambda: not self.busy, timeout_ms)

    def _refresh(self, *_a) -> None:
        """Read the waveform files again, then redraw."""
        self._data = self._data_req = None
        self._redraw()

    def _cancel_load(self, *_a) -> None:
        self._loader.cancel()
        self._set_status("Load cancelled.")

    def _set_status(self, text: str, cancellable: bool = False) -> None:
        self.status_label.setText(text)
        self.btn_cancel.setVisible(cancellable)

    def _stop_drawing(self) -> None:
        if self._slicer is not None:
            self._slicer.stop()
            self._slicer = None

    def _draw_message(self, view: str, message: str) -> None:
        theme = self._plot_theme()
        self._stop_drawing()
        self._hover_state = None
        self._hover.invalidate()
        draw_overlay_message(self.canvas.figure, self.canvas.canvas, view,
                             message, theme, theme["bg"])

    def _redraw(self, *_args) -> None:
        self._stale = False
        theme = self._plot_theme()
        self.canvas.set_background(theme["bg"])
        req = self._current_request()
        if not req.loadable:
            self._loader.cancel()
            self._set_status("")
            self._draw_message(req.view, overlay_message(req.view, None))
            return
        if self._data is not None and req == self._data_req:
            self._loader.cancel()
            self._set_status("")
            self._paint(req, self._data)
            return
        # The previous plot stays up (with its hover) until the data is here.
        self._loader.request(req)
        self._set_status("Loading waveforms…", cancellable=True)

    def _on_progress(self, done: int, total: int) -> None:
        self._set_status(f"Loading {done} / {total} files…", cancellable=True)

    def _on_loaded(self, req: OverlayRequest, data) -> None:
        self._data, self._data_req = data, req
        self._set_status("")
        self._paint(req, data)

    def _on_failed(self, req: OverlayRequest, message: str) -> None:
        self._set_status("")
        self._draw_message(req.view, f"Could not load the waveforms.\n({message})")

    def _paint(self, req: OverlayRequest, data) -> None:
        """Draw *data* in batches; the hover follows once every curve is on."""
        message = overlay_message(req.view, data, req.adir, req.run_ids, req.signals)
        if message:
            self._draw_message(req.view, message)
            return
        theme = self._plot_theme()
        df = self._state.active_df
        stim = self._state.current_stim
        group_col = self._current_group()
        self._stop_drawing()
        # Every setup starts with fig.clf(), so the previous curves and the
        # tooltip anchored on them are gone: reset before drawing, and hand the
        # new curves to the hover manager when they are all drawn.
        self._hover_state = None
        self._hover.invalidate()
        painter = OverlayPainter(
            self.canvas.figure, data, theme=theme, bg_color=theme["bg"],
            pass_map=_tl.run_pass_map(df),
            group_map=_tl.run_group_map(df, group_col), group_label=group_col,
        )

        def _done() -> None:
            self._hover_state = CurveHoverState(painter.line_map, df, stim)
            self._hover.adopt_background()
            self._hover.prepare(self._hover_state)
            self._slicer = None

        self._slicer = SlicedOverlayDraw(self.canvas.canvas, painter,
                                         on_done=_done, parent=self)
        self._slicer.start()

    # ── Curve hover ───────────────────────────────────────────────────────────

    def _curve_state(self) -> CurveHoverState | None:
        """The overlay the tooltip describes — cached, this runs per mouse move."""
        return self._hover_state
