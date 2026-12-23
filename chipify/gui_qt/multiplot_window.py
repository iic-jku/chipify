# Copyright (c) 2026 Santiago Hofwimmer
"""
multiplot_window.py – Multi-Plot Dashboard (Qt).

A separate top-level window holding a reflowing grid of configurable plot
cells. Each :class:`PlotCell` reuses the same ``PlotManager`` dispatch as the
main plot tabs (histogram / adv-plot / waveforms) and the shared
``ScatterHoverManager``. Cell layouts persist to the ``multiplot_config`` key
in ``settings.json``, in the same shape as the legacy CustomTkinter dashboard,
so saved dashboards survive the GUI migration.

A ``Plots`` cell loads and draws like the Plots tab: CSVs on the shared worker
thread, curves in batches. Live simulation chunks redraw the other cells at
most once per live-plot interval (they used to redraw every cell on every
chunk, waveform cells included, which re-read their CSVs each time) and leave
waveform cells alone, as the Plots tab does. A dashboard that was shown and is
now closed or minimised only remembers that it is stale.
"""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chipify import app_config, settings
from chipify import data_loader as _dl
from chipify.uikit.services import equation_service as _eq_svc
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.services.curve_hover import CurveHoverManager, CurveHoverState
from chipify.uikit.services.scatter_hover import HoverState, ScatterHoverManager
from chipify.uikit.state import AppState
from chipify import spectrum as _spectrum
from chipify.gui_qt.services import canvas_menu
from chipify.gui_qt.services.overlay_draw import SlicedOverlayDraw
from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
from chipify.gui_qt.services.throttle import Throttle
from chipify.gui_qt.widgets.helpers import compact_combo, deferred, wait_until
from chipify.gui_qt.widgets.mpl_canvas import MplCanvas
from chipify.plot_manager import (OverlayPainter, PlotManager, draw_overlay_message,
                                  mode_supports_group, overlay_message,
                                  param_plugin_modes, xy_axis_options)

log = logging.getLogger("chipify.gui_qt.multiplot")

_BASE_MODES = [
    "Histogram", "Scatter Plot", "Corner Yield Matrix", "Correlation Heatmap",
    "Sensitivity (Tornado)", "Fail Breakdown (Pie Chart)", "Plots",
]

_SCATTER = "Scatter Plot"

#: Cell mode this used to be called, kept so saved dashboards still open.
_LEGACY_MODES = {"Transient": "Plots"}
_FIT_CURVES = ["Gauss (Normal)", "KDE (Smoothed)", "Uniform",
               "Log-Normal", "Exponential", "Chi-Squared", "None"]
_BINS = ["Auto", "10", "20", "50", "100", "200"]
_TRAN_RUN_MODES = ["All Valid", "Failing Only", "First N"]  # subset of _tl.RUN_MODE_LABELS


def _all_modes() -> list[str]:
    modes = list(_BASE_MODES)
    try:
        from chipify.plugin_loader import get_plot_plugins
        modes += [cls.name for cls in get_plot_plugins()]
    except Exception:  # noqa: BLE001
        pass
    return modes


class PlotCell(QFrame):
    """One configurable plot in the dashboard grid."""

    def __init__(
        self,
        app_state: AppState,
        plot_theme: Callable[[], dict],
        remove_cb: Callable[["PlotCell"], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._state = app_state
        self._plot_theme = plot_theme
        self._remove_cb = remove_cb
        self._sc_plot = None
        self._scatter_df = None
        self._curve_state_obj: CurveHoverState | None = None
        self._data = None                       # the last loaded OverlayData
        self._data_req: OverlayRequest | None = None
        self._slicer: SlicedOverlayDraw | None = None
        self._loader = OverlayLoader(self)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.failed.connect(self._on_failed)
        self._loader.progress.connect(self._on_progress)

        self._build_ui()
        self.canvas.figure.add_subplot(111)
        self.canvas.set_background(self._plot_theme()["bg"])
        # Two managers on one canvas: their get_state callbacks are mutually
        # exclusive on the cell's mode, so only one ever answers a mouse move.
        self._hover = ScatterHoverManager(
            self.canvas.canvas, self.canvas.figure,
            get_state=self._hover_state, on_point_click=self._on_point_click,
        )
        self._hover.connect()
        self._curve_hover = CurveHoverManager(
            self.canvas.canvas, self.canvas.figure, get_state=self._curve_state,
        )
        self._curve_hover.connect()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(_all_modes())
        compact_combo(self.mode_combo, length=16)
        # Allow the header to shrink with the cell; the popup still shows
        # every mode's full name.
        self.mode_combo.setMinimumWidth(96)
        header.addWidget(self.mode_combo, stretch=1)
        # Load progress of a Plots cell; empty (and zero-width) otherwise.
        self.load_label = QLabel("")
        self.load_label.setObjectName("Muted")
        header.addWidget(self.load_label)
        # The main window's Export… and TeX Export, for whatever the cell
        # shows. One icon button with a menu: two text buttons widened every
        # cell past a four-column dashboard (see the controls rows below).
        self.btn_export = QToolButton()
        self.btn_export.setIcon(self.style().standardIcon(QStyle.SP_DialogSaveButton))
        self.btn_export.setToolTip("Export this plot (image or TeX)")
        self.btn_export.setPopupMode(QToolButton.InstantPopup)
        export_menu = QMenu(self.btn_export)
        self.act_export = export_menu.addAction("Image (PNG, SVG, …)…")
        self.act_export.triggered.connect(lambda _checked=False: self._export())
        self.act_latex = export_menu.addAction("TeX (pgfplots CSV + .tex)")
        self.act_latex.triggered.connect(lambda _checked=False: self._export_latex())
        self.btn_export.setMenu(export_menu)
        header.addWidget(self.btn_export)
        btn_remove = QPushButton("✕")
        btn_remove.setFixedWidth(28)
        btn_remove.clicked.connect(lambda: self._remove_cb(self))
        header.addWidget(btn_remove)
        layout.addLayout(header)

        # Context controls (shown/hidden per mode), split over two rows: a
        # single row of five compact combos carries a ~830px minimum width per
        # cell, which at two or more grid columns exceeds the dashboard
        # viewport and pushes the right-hand cells out of view (same issue as
        # the histogram tab's control rows, see histogram_tab._build_ui).
        self.controls = QHBoxLayout()
        self.controls_extra = QHBoxLayout()
        self.param_combo = QComboBox()
        self.group_combo = QComboBox()
        self.dist_combo = QComboBox(); self.dist_combo.addItems(_FIT_CURVES)
        self.compare_combo = QComboBox()
        self.bins_combo = QComboBox(); self.bins_combo.addItems(_BINS)
        self.zoom_check = QCheckBox("Zoom"); self.zoom_check.setToolTip("Zoom to data")
        self.x_combo = QComboBox()
        self.y_combo = QComboBox()
        self.target_combo = QComboBox()
        self.kind_combo = QComboBox(); self.kind_combo.addItems(list(_tl.KIND_LABELS))
        self.tran_signal_combo = QComboBox()
        self.tran_mode_combo = QComboBox(); self.tran_mode_combo.addItems(_TRAN_RUN_MODES)
        self.tran_n_edit = QLineEdit("10"); self.tran_n_edit.setFixedWidth(56)
        self.window_combo = QComboBox()
        for key in _spectrum.WINDOWS:
            self.window_combo.addItem(_spectrum.WINDOW_LABELS[key], key)
        for combo, tip in (
            (self.param_combo, "Parameter"), (self.group_combo, "Group by"),
            (self.dist_combo, "Fit curve"), (self.compare_combo, "Compare run"),
            (self.bins_combo, "Bins"), (self.x_combo, "X axis"),
            (self.y_combo, "Y axis"), (self.target_combo, "Target"),
            (self.kind_combo, "Analysis"),
            (self.tran_signal_combo, "Signal"), (self.tran_mode_combo, "Runs"),
            (self.window_combo, "FFT window of the spectrum"),
        ):
            combo.setToolTip(tip)
        self.all_check = QCheckBox("All")
        self.all_check.setToolTip("Plot every measurement as a panel grid "
                                  "instead of the single selected one.")
        row_top = [
            self.param_combo, self.group_combo, self.dist_combo,
            self.x_combo, self.y_combo, self.target_combo,
            self.kind_combo, self.tran_signal_combo,
        ]
        row_bottom = [
            self.compare_combo, self.bins_combo, self.zoom_check,
            self.tran_mode_combo, self.tran_n_edit, self.window_combo,
            self.all_check,
        ]
        self._ctl_widgets = row_top + row_bottom
        for row, widgets in ((self.controls, row_top),
                             (self.controls_extra, row_bottom)):
            for w in widgets:
                if isinstance(w, QComboBox):
                    compact_combo(w, length=8)
                    # An explicit minimum overrides the ~146px minimumSizeHint
                    # of a compact combo, letting cells share a narrow window
                    # instead of overflowing it. Tooltips + popups keep the
                    # full text readable.
                    w.setMinimumWidth(64)
                row.addWidget(w)
            row.addStretch(1)
        layout.addLayout(self.controls)
        layout.addLayout(self.controls_extra)

        self.canvas = MplCanvas(figsize=(4, 3), toolbar=False)
        layout.addWidget(self.canvas, stretch=1)

        self.mode_combo.currentIndexChanged.connect(deferred(self._on_mode_change))
        for w in self._ctl_widgets:
            if isinstance(w, QComboBox):
                w.currentIndexChanged.connect(deferred(self._request_redraw))
        self.kind_combo.currentIndexChanged.connect(self._apply_mode_visibility)
        self.tran_n_edit.editingFinished.connect(self._request_redraw)
        self.zoom_check.toggled.connect(self._request_redraw)
        self.all_check.toggled.connect(self._on_all_toggle)
        self._apply_mode_visibility()

    def _on_all_toggle(self, *_a) -> None:
        self._apply_mode_visibility()
        self._request_redraw()

    def _apply_mode_visibility(self) -> None:
        mode = self.mode_combo.currentText()
        vis = {w: False for w in self._ctl_widgets}
        if mode == "Histogram":
            for w in (self.param_combo, self.group_combo, self.dist_combo,
                      self.compare_combo, self.bins_combo, self.zoom_check):
                vis[w] = True
        elif mode == _SCATTER:
            vis[self.x_combo] = vis[self.y_combo] = vis[self.group_combo] = True
        elif mode == "Corner Yield Matrix":
            vis[self.x_combo] = vis[self.y_combo] = True
        elif mode == "Sensitivity (Tornado)":
            vis[self.target_combo] = vis[self.group_combo] = True
        elif mode == "Plots":
            vis[self.kind_combo] = True
            vis[self.tran_signal_combo] = vis[self.tran_mode_combo] = True
            vis[self.tran_n_edit] = True
            vis[self.group_combo] = True
            vis[self.window_combo] = (
                _tl.view_for_label(self.kind_combo.currentText()) == "spectrum")
        elif mode in param_plugin_modes():
            vis[self.target_combo] = vis[self.all_check] = True
            vis[self.group_combo] = mode_supports_group(mode)
        for w, on in vis.items():
            w.setVisible(on)
        self.target_combo.setEnabled(
            not (mode in param_plugin_modes() and self.all_check.isChecked())
        )
        self._update_export_controls()

    def _latex_available(self) -> bool:
        """True where the main window's matching tab offers TeX Export."""
        from chipify.export_latex import adv_latex_available
        mode = self.mode_combo.currentText()
        return mode in ("Plots", "Histogram") or adv_latex_available(mode)

    def _update_export_controls(self, *_a) -> None:
        on = self._latex_available()
        self.act_latex.setEnabled(on)
        self.act_latex.setText("TeX (pgfplots CSV + .tex)" if on
                               else "TeX (not available for this plot)")

    def _on_mode_change(self, *_a) -> None:
        self._apply_mode_visibility()
        self._request_redraw()

    def _request_redraw(self, *_a) -> None:
        snap = self._win_snapshot()
        if snap is not None:
            self.redraw(*snap)

    def _win_snapshot(self):
        win = self.window()
        return win.data_snapshot() if hasattr(win, "data_snapshot") else None

    # ── Option population ─────────────────────────────────────────────────────

    def _populate(self, df, stim, sweep_params, derived_cols) -> None:
        if df is None or stim is None:
            return
        cols = _dl.compute_plot_cols(df, stim)
        # measure: expression results are measurements too (limitless).
        meas = _dl.measurement_columns(df, stim)
        # Histogram params: outputs only — input parameters make no sense as a
        # distribution (they're the sweep grid); they stay in "Group by" and
        # in the scatter X/Y axes below.
        params = list(dict.fromkeys(meas + cols.output_cols + list(derived_cols or [])))
        # The Analytics tab's lists for the current mode, so both surfaces
        # offer the same axes (swept inputs only for the yield matrix).
        xy = xy_axis_options(self.mode_combo.currentText(), df, stim,
                             derived_cols or [])

        # The selected view's signals, from the Plots tab's helper (transient
        # adds its equation results). This list was always the transient one,
        # so a DC sweep, Bode or noise cell could only draw "All Signals".
        kind = _tl.kind_for_label(self.kind_combo.currentText())
        signals = ["All Signals"] + _tl.list_kind_signals(stim, kind)

        self._set(self.param_combo, params)
        self._set(self.group_combo, ["None"] + sweep_params)
        self._set(self.compare_combo, ["None"] + _dl.list_history_runs(settings.OUT_DIR))
        self._set(self.x_combo, xy)
        self._set(self.y_combo, xy)
        self._set(self.target_combo, meas or ["-"])
        self._set(self.tran_signal_combo, signals)

    @staticmethod
    def _set(combo: QComboBox, items: list[str]) -> None:
        current = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items or ["-"])
        if current and current in items:
            combo.setCurrentText(current)
        combo.blockSignals(False)

    # ── Rendering ─────────────────────────────────────────────────────────────

    def redraw(self, df, stim, sweep_params, derived_cols) -> None:
        self._populate(df, stim, sweep_params, derived_cols)
        # Re-apply remembered selections now that the option lists exist —
        # a dashboard opened before the first data load would otherwise draw
        # (and later persist) defaults instead of its saved configuration.
        self.restore_pending()
        mode = self.mode_combo.currentText()
        theme = self._plot_theme()
        self.canvas.set_background(theme["bg"])
        fig, canvas = self.canvas.figure, self.canvas.canvas
        self._sc_plot = self._scatter_df = None
        self._hover.invalidate()
        if mode != "Plots":
            # A waveform load or draw still running belongs to the old mode.
            self._loader.cancel()
            self._stop_drawing()
            self.load_label.setText("")
            self._curve_state_obj = None
            # Before the draw, not after: this also covers the except branch
            # below, which replaces the figure with an error message.
            self._curve_hover.invalidate()

        try:
            if mode == "Histogram":
                param = self.param_combo.currentText()
                fig.clf()
                ax = fig.add_subplot(111)
                if param in df.columns:
                    PlotManager.draw_histogram(
                        fig, ax, canvas, df, stim, param,
                        self.dist_combo.currentText(), self.group_combo.currentText(),
                        self.bins_combo.currentText(), self.zoom_check.isChecked(),
                        self.compare_combo.currentText(), theme=theme,
                    )
                else:
                    canvas.draw_idle()
            elif mode == "Plots":
                self._draw_waveform(df, stim, theme)
            else:
                target = self.target_combo.currentText()
                plugin_param = None
                if mode in param_plugin_modes() and not self.all_check.isChecked():
                    plugin_param = target if target and target != "-" else None
                self._sc_plot, self._scatter_df = PlotManager.draw_adv_plot(
                    fig, None, canvas, df, stim, mode,
                    self.x_combo.currentText(), self.y_combo.currentText(),
                    target, bg_color=theme["bg"], theme=theme,
                    plugin_param=plugin_param,
                    group_col=self.group_combo.currentText(),
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("PlotCell redraw failed: %s", exc)
            fig.clf()
            ax = fig.add_subplot(111)
            ax.text(0.5, 0.5, f"Error:\n{exc}", ha="center", va="center",
                    color="#e74c3c", fontsize=8, wrap=True, transform=ax.transAxes)
            canvas.draw_idle()

    def _waveform_request(self, stim) -> OverlayRequest:
        """What the ``Plots`` cell draws, as an overlay loader request.

        One place for the drawing and the TeX export, so the file holds the
        curves on screen.
        """
        label = self.kind_combo.currentText()
        kind = _tl.kind_for_label(label)

        sig = self.tran_signal_combo.currentText().strip()
        signals = ([sig] if sig not in ("", "All Signals")
                   else _tl.list_kind_signals(stim, kind))

        df = self._state.active_df
        try:
            n = int(self.tran_n_edit.text())
        except ValueError:
            n = 10
        run_ids = _tl.select_run_ids(df, self.tran_mode_combo.currentText(), n=n)

        adir = (_tl.resolve_analysis_dir(df, settings.OUT_DIR, kind)
                if df is not None else "")
        equations = _eq_svc.transient_equations(stim) if kind == "transient" else []
        return OverlayRequest.build(_tl.view_for_label(label), adir, run_ids,
                                    signals, equations,
                                    self.window_combo.currentData() or "")

    def _current_group(self) -> str:
        text = self.group_combo.currentText()
        return "" if text in ("", "None") else text

    def _draw_waveform(self, df, stim, theme) -> None:
        """Overlay one waveform view, optionally grouped, as the Plots tab does.

        Same view labels, signal discovery, grouping and loader, all through
        the shared helpers so the two surfaces cannot drift apart. The previous
        plot stays up until the new data arrives.
        """
        req = self._waveform_request(stim)
        if not req.loadable:
            self._loader.cancel()
            self.load_label.setText("")
            self._draw_message(req.view, overlay_message(req.view, None), theme)
            return
        if self._data is not None and req == self._data_req:
            self._loader.cancel()
            self.load_label.setText("")
            self._paint(req, self._data)
            return
        self._loader.request(req)
        self.load_label.setText("Loading…")

    @property
    def busy(self) -> bool:
        """True while a waveform load or a batched draw is in progress."""
        return self._loader.busy or (self._slicer is not None and self._slicer.running)

    def wait_idle(self, timeout_ms: int = 30000) -> bool:
        """Process events until the cell is fully drawn (for tests)."""
        return wait_until(lambda: not self.busy, timeout_ms)

    def _stop_drawing(self) -> None:
        if self._slicer is not None:
            self._slicer.stop()
            self._slicer = None

    def _draw_message(self, view: str, message: str, theme=None) -> None:
        theme = theme or self._plot_theme()
        self._stop_drawing()
        self._curve_hover.invalidate()
        draw_overlay_message(self.canvas.figure, self.canvas.canvas, view,
                             message, theme, theme["bg"])
        # No curves to hover, but the cell is a waveform cell: the curve
        # manager answers (with nothing) and the scatter one stands down.
        self._curve_state_obj = CurveHoverState({}, self._state.active_df,
                                                self._state.current_stim)

    def _on_progress(self, done: int, total: int) -> None:
        self.load_label.setText(f"{done}/{total}")

    def _on_loaded(self, req: OverlayRequest, data) -> None:
        self._data, self._data_req = data, req
        self.load_label.setText("")
        if self.mode_combo.currentText() == "Plots":
            self._paint(req, data)

    def _on_failed(self, req: OverlayRequest, message: str) -> None:
        self.load_label.setText("")
        if self.mode_combo.currentText() == "Plots":
            self._draw_message(req.view,
                               f"Could not load the waveforms.\n({message})")

    def _paint(self, req: OverlayRequest, data) -> None:
        message = overlay_message(req.view, data, req.adir, req.run_ids, req.signals)
        if message:
            self._draw_message(req.view, message)
            return
        theme = self._plot_theme()
        df = self._state.active_df
        stim = self._state.current_stim
        group_col = self._current_group()
        self._stop_drawing()
        self._curve_state_obj = None
        self._curve_hover.invalidate()
        painter = OverlayPainter(
            self.canvas.figure, data, theme=theme, bg_color=theme["bg"],
            pass_map=_tl.run_pass_map(df),
            group_map=_tl.run_group_map(df, group_col), group_label=group_col,
        )

        def _done() -> None:
            self._curve_state_obj = CurveHoverState(painter.line_map, df, stim)
            self._curve_hover.adopt_background()
            self._curve_hover.prepare(self._curve_state_obj)
            self._slicer = None

        self._slicer = SlicedOverlayDraw(self.canvas.canvas, painter,
                                         on_done=_done, parent=self)
        self._slicer.start()

    # ── Export ────────────────────────────────────────────────────────────────

    def _export_name(self) -> str:
        """The file name the main window's tab suggests for the same plot."""
        mode = self.mode_combo.currentText()
        if mode == "Histogram":
            return f"histogram_{self.param_combo.currentText()}"
        if mode == "Plots":
            return self.kind_combo.currentText().lower().replace(" ", "_")
        return mode

    def _export(self) -> None:
        from chipify.gui_qt.services.figure_export import export_figure
        export_figure(self, self.canvas.figure, self._export_name(),
                      self._plot_theme())

    def _export_latex(self) -> None:
        """Write what the cell shows as pgfplots CSV + .tex, through the same
        exporters as the Histogram, Analytics and Plots tabs."""
        from chipify.gui_qt.services import latex_export as _lx

        mode = self.mode_combo.currentText()
        stim = self._state.current_stim
        if not self._latex_available():
            return
        if mode == _SCATTER:
            _lx.export_scatter_latex(
                self, self._scatter_df, self.x_combo.currentText(),
                self.y_combo.currentText(), self.group_combo.currentText())
        elif mode == "Histogram":
            df = self._state.active_df
            param = self.param_combo.currentText()
            data = group_series = None
            if df is not None and param and param != "-":
                plot_df = _dl.plot_rows(df, stim, [param])
                if param in plot_df.columns:
                    data = plot_df[param].dropna()
                    group = _dl.group_column(plot_df,
                                             self.group_combo.currentText())
                    group_series = plot_df[group] if group else None
            bins_text = self.bins_combo.currentText()
            bins = "auto" if bins_text == "Auto" else int(bins_text)
            _lx.export_histogram_latex(self, param, data,
                                       self.dist_combo.currentText(), bins,
                                       group_series=group_series,
                                       spec_limits=_dl.spec_limits(stim, param))
        elif mode != "Plots":
            target = self.target_combo.currentText()
            plugin_param = None
            if mode in param_plugin_modes() and not self.all_check.isChecked():
                plugin_param = target if target and target != "-" else None
            _lx.export_adv_latex(
                self, mode, self._state.active_df, stim,
                x_col=self.x_combo.currentText(), y_col=self.y_combo.currentText(),
                target=target,
                group_col=(self.group_combo.currentText()
                           if mode_supports_group(mode) else ""),
                plugin_param=plugin_param)
        else:  # Plots
            req = self._waveform_request(stim)
            df = self._state.active_df
            group_col = self._current_group()
            _lx.export_overlay_latex(
                self, req.view, req.adir, list(req.run_ids), list(req.signals),
                req.equation_dicts,
                group_map=_tl.run_group_map(df, group_col), group_label=group_col,
                pass_map=_tl.run_pass_map(df), window=req.window,
                data=self._data if req == self._data_req else None)

    # ── Scatter / curve hover ─────────────────────────────────────────────────

    def _hover_state(self):
        if self.mode_combo.currentText() != "Scatter Plot":
            return None
        if self._sc_plot is None or self._scatter_df is None:
            return None
        return HoverState(self._sc_plot, self._scatter_df,
                          self.x_combo.currentText(), self.y_combo.currentText(),
                          self._state.current_stim)

    def _curve_state(self):
        if self.mode_combo.currentText() != "Plots":
            return None
        return self._curve_state_obj

    def _on_point_click(self, row, state, _event) -> None:
        canvas_menu.show_netlist_export_menu(self, state.stim, row, templates_dir="")

    # ── Persistence ───────────────────────────────────────────────────────────

    def get_config(self) -> dict:
        return {
            "mode": self.mode_combo.currentText(),
            "param": self.param_combo.currentText(),
            "dist": self.dist_combo.currentText(),
            "bins": self.bins_combo.currentText(),
            "zoom": self.zoom_check.isChecked(),
            "group": self.group_combo.currentText(),
            "compare": self.compare_combo.currentText(),
            "x_col": self.x_combo.currentText(),
            "y_col": self.y_combo.currentText(),
            "target": self.target_combo.currentText(),
            "all_params": self.all_check.isChecked(),
            "kind": self.kind_combo.currentText(),
            "tran_signals": self.tran_signal_combo.currentText(),
            "tran_run_mode": self.tran_mode_combo.currentText(),
            "tran_n": self.tran_n_edit.text(),
            "window": self.window_combo.currentData() or "",
        }

    def apply_config(self, cfg: dict) -> None:
        mode = cfg.get("mode", "Histogram")
        self.mode_combo.setCurrentText(_LEGACY_MODES.get(mode, mode))
        self.kind_combo.setCurrentText(cfg.get("kind", "Transient"))
        self.dist_combo.setCurrentText(cfg.get("dist", "Gauss (Normal)"))
        self.bins_combo.setCurrentText(cfg.get("bins", "Auto"))
        self.zoom_check.setChecked(bool(cfg.get("zoom", False)))
        self.all_check.setChecked(bool(cfg.get("all_params", False)))
        self.tran_mode_combo.setCurrentText(cfg.get("tran_run_mode", "First N"))
        self.tran_n_edit.setText(str(cfg.get("tran_n", "10")))
        i = self.window_combo.findData(cfg.get("window") or _spectrum.DEFAULT_WINDOW)
        if i >= 0:
            self.window_combo.setCurrentIndex(i)
        # Param/x/y/target selections are restored after options repopulate
        # (redraw calls restore_pending once the lists exist).
        self._pending_cfg = cfg
        self._apply_mode_visibility()

    def restore_pending(self) -> None:
        """Re-apply remembered selections once option lists are populated.

        Selections that aren't in the option lists yet stay pending, so a
        config saved with data loaded survives sessions that start empty.
        Signals are blocked — redraw() calls this right before drawing.
        """
        cfg = getattr(self, "_pending_cfg", None)
        if not cfg:
            return
        remaining = dict(cfg)
        for combo, key in (
            (self.param_combo, "param"), (self.group_combo, "group"),
            (self.compare_combo, "compare"),
            (self.x_combo, "x_col"), (self.y_combo, "y_col"),
            (self.target_combo, "target"), (self.tran_signal_combo, "tran_signals"),
        ):
            val = cfg.get(key)
            if not val:
                remaining.pop(key, None)
                continue
            if combo.findText(val) >= 0:
                combo.blockSignals(True)
                combo.setCurrentText(val)
                combo.blockSignals(False)
                remaining.pop(key, None)
        combo_keys = {"param", "group", "compare", "x_col", "y_col",
                      "target", "tran_signals"}
        self._pending_cfg = remaining if combo_keys & set(remaining) else None


class MultiPlotWindow(QWidget):
    """Top-level dashboard window with a reflowing grid of plot cells."""

    def __init__(
        self,
        app_state: AppState,
        plot_theme: Callable[[], dict],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Multi-Plot Dashboard")
        self.resize(1100, 800)
        self._state = app_state
        self._plot_theme = plot_theme
        self._cells: list[PlotCell] = []
        self._shown = False          # shown at least once
        self._stale = False          # data changed while closed or minimised

        self._build_ui()
        self._restore()

        self._live = Throttle(lambda: self.refresh_all(live=True),
                              app_config.get_live_throttle_ms(), self)
        self._state.data_changed.connect(lambda **_k: self.refresh_all())
        self._state.on_data_chunk_added.connect(lambda **_k: self._live.request())

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        btn_add = QPushButton("+ Add Plot")
        btn_add.setObjectName("Accent")
        btn_add.clicked.connect(lambda: self._add_cell())
        toolbar.addWidget(btn_add)
        toolbar.addWidget(QLabel("Columns:"))
        self.cols_spin = QSpinBox()
        self.cols_spin.setRange(1, 4)
        self.cols_spin.setValue(2)
        self.cols_spin.valueChanged.connect(self._reflow)
        toolbar.addWidget(self.cols_spin)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._grid_host)
        layout.addWidget(scroll, stretch=1)

    # ── Cell management ───────────────────────────────────────────────────────

    def data_snapshot(self):
        """``(df, stim, sweep_params, derived_cols)`` or None.

        No analysis directory here: a cell resolves its own, per the
        analysis kind it is showing.
        """
        df = self._state.active_df
        stim = self._state.current_stim
        if df is None or stim is None:
            return None
        # The full frame, not valid_rows: every cell forwards this to the plot
        # layer, which scopes rows per plotted measurement. Pre-filtering here
        # blanked every cell as soon as one testbench failed.
        cols = _dl.compute_plot_cols(df, stim)
        return df, stim, cols.sweep_params, self._state.derived_cols

    def _add_cell(self, config: dict | None = None) -> PlotCell:
        cell = PlotCell(self._state, self._plot_theme, self._remove_cell)
        if config:
            cell.apply_config(config)
        self._cells.append(cell)
        self._reflow()
        snap = self.data_snapshot()
        if snap is not None:
            cell.redraw(*snap)  # redraw restores pending config selections
        return cell

    def _remove_cell(self, cell: PlotCell) -> None:
        if cell in self._cells:
            self._cells.remove(cell)
            cell.setParent(None)
            cell.deleteLater()
            self._reflow()

    def _reflow(self, *_a) -> None:
        cols = self.cols_spin.value()
        for i, cell in enumerate(self._cells):
            self._grid.addWidget(cell, i // cols, i % cols)
        # Equal stretch across the active columns (and none on columns left
        # over from a previous, larger column count) so cells share the
        # viewport width instead of packing left.
        for c in range(self.cols_spin.maximum()):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)

    def refresh_all(self, live: bool = False) -> None:
        """Redraw every cell; *live* (a simulation chunk) skips waveform cells.

        A dashboard that has been shown and is now closed or minimised draws
        nothing and catches up when it is shown again. One that was never
        shown (tests, a window built before ``show()``) draws at once.
        """
        if self._shown and (not self.isVisible() or self.isMinimized()):
            self._stale = True
            return
        self._stale = False
        snap = self.data_snapshot()
        if snap is None:
            return
        for cell in self._cells:
            if live and cell.mode_combo.currentText() == "Plots":
                continue
            cell.redraw(*snap)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self._shown = True
        if self._stale:
            self.refresh_all()

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if (event.type() == QEvent.WindowStateChange and self._stale
                and not self.isMinimized()):
            self.refresh_all()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _restore(self) -> None:
        configs = app_config.load_config().get("multiplot_config", []) or []
        for cfg in configs:
            self._add_cell(cfg)
        if not self._cells:
            self._add_cell()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        try:
            cfg = app_config.load_config()
            cfg["multiplot_config"] = [c.get_config() for c in self._cells]
            app_config.save_config(cfg)
        except Exception:  # noqa: BLE001
            log.debug("Could not persist multiplot config.", exc_info=True)
        super().closeEvent(event)
