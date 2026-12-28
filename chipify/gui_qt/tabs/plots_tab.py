# Copyright (c) 2026 Santiago Hofwimmer
"""
plots_tab.py – Waveform overlays (Transient / DC sweep / Bode / Noise / Spectrum).

Reuses the shared, framework-agnostic
:mod:`chipify.uikit.services.transient_loader` (directory resolution, signal
discovery, run selection) and :mod:`chipify.overlay_data` (the CSVs), and draws
through :mod:`chipify.gui_qt.services.overlay_plot`. This tab supplies the Qt controls:
waveform view, run-selection mode, a multi-select signal list, the layout, and
the window for the spectrum.

The signal list shows a bus (:mod:`chipify.buses`) as one entry that opens to
its bits. Its right-click menu sets how a bus is shown; the choice is stored in
the datasheet by the main window, so every other plot follows.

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
from dataclasses import replace
from typing import Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chipify import buses as _buses
from chipify import data_loader as _dl
from chipify import settings
from chipify import spectrum as _spectrum
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.services.curve_hover import CurveHoverState
from chipify.uikit.state import AppState
from chipify.gui_qt.services.overlay_loader import OverlayRequest
from chipify.gui_qt.services.overlay_plot import OverlayPlot
from chipify.gui_qt.widgets.helpers import (compact_combo, deferred,
                                          hidden_in_shown_window, layout_combo)
from chipify.gui_qt.widgets.mpl_canvas import MplCanvas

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
        set_bus: Callable[[str, _buses.BusSettings], bool] | None = None,
    ) -> None:
        """*set_bus* stores a ``buses:`` entry in the datasheet and says
        whether it did; without it the list has no right-click menu."""
        super().__init__(parent)
        self._set_bus = set_bus
        self._state = app_state
        self._plot_theme = plot_theme
        self._stale = False

        self._build_ui()
        self.canvas.set_background(self._plot_theme()["bg"])
        self._plot = OverlayPlot(self.canvas, app_state, plot_theme,
                                 self._current_group, parent=self)
        self._plot.loading.connect(
            lambda: self._set_status("Loading waveforms…", cancellable=True))
        self._plot.progress.connect(self._on_progress)
        self._plot.idle.connect(lambda: self._set_status(""))
        self._hover = self._plot.hover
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
        self.layout_label = QLabel("Layout:")
        self.layout_combo = layout_combo()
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
        controls.addWidget(self.layout_label)
        controls.addWidget(self.layout_combo)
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
        self.signal_list = QTreeWidget()
        self.signal_list.setHeaderHidden(True)
        self.signal_list.setIndentation(14)
        self.signal_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.signal_list.setFixedWidth(170)
        if self._set_bus is not None:
            self.signal_list.setContextMenuPolicy(Qt.CustomContextMenu)
            self.signal_list.customContextMenuRequested.connect(self._on_signal_menu)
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
        self.layout_combo.currentIndexChanged.connect(deferred(self._redraw))
        self.btn_refresh.clicked.connect(self._refresh)
        self.btn_cancel.clicked.connect(self._cancel_load)
        self.btn_select_all.clicked.connect(self._select_all)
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
        """The window selector belongs to the spectrum, the layout to the views
        that can be stacked."""
        stackable = self._current_view() in _tl.STACKED_VIEWS
        self.layout_label.setVisible(stackable)
        self.layout_combo.setVisible(stackable)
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
        choices = _tl.signal_choices(stim, self._current_kind()) if stim else []

        # Preserve the user's selection across refreshes (e.g. after an
        # equation edit). Signals that were not in the old list at all — a
        # freshly added equation — start selected so they show up immediately.
        # A bus opens to its bits, which are never selected by themselves.
        old_items = {item.text(0) for item in self._signal_items()}
        prev_selected = {item.text(0) for item in self.signal_list.selectedItems()}
        opened = {item.text(0) for item in self._signal_items() if item.isExpanded()}
        self.signal_list.clear()
        for name, bus in choices:
            top = QTreeWidgetItem(self.signal_list, [name])
            top.setToolTip(0, name)
            top.setSelected(name in prev_selected or name not in old_items)
            for bit in reversed(bus.bits if bus else ()):
                child = QTreeWidgetItem(top, [bit])
                child.setToolTip(0, bit)
                child.setSelected(bit in prev_selected and bit in old_items
                                  and name in old_items)
            top.setExpanded(name in opened)

    def _signal_items(self) -> list[QTreeWidgetItem]:
        """Every entry in the order shown, a bus before its bits."""
        out: list[QTreeWidgetItem] = []
        for i in range(self.signal_list.topLevelItemCount()):
            top = self.signal_list.topLevelItem(i)
            out.append(top)
            out.extend(top.child(k) for k in range(top.childCount()))
        return out

    def _select_all(self, *_a) -> None:
        for item in self._signal_items():
            item.setSelected(item.parent() is None)

    def selected_signals(self) -> list[str]:
        """The selected signals and buses. A selected bus stands for all of its
        bits, whether or not some of them are selected too."""
        return [item.text(0) for item in self._signal_items() if item.isSelected()
                and not (item.parent() is not None and item.parent().isSelected())]

    # ── How a bus is shown ────────────────────────────────────────────────────

    def _on_signal_menu(self, pos: QPoint) -> None:
        item = self.signal_list.itemAt(pos)
        if item is None or self._current_view() not in _tl.STACKED_VIEWS:
            return
        self.signal_menu = self._build_signal_menu(item)
        self.signal_menu.popup(self.signal_list.viewport().mapToGlobal(pos))

    def _build_signal_menu(self, item: QTreeWidgetItem) -> QMenu:
        """The display settings of one entry, as they are in the datasheet."""
        available = _tl.list_kind_signals(self._state.current_stim, self._current_kind())
        is_bus = item.childCount() > 0
        key = _buses.settings_key(item.text(0), available)
        own = (getattr(self._state.current_stim, "buses", None) or {}).get(
            key, _buses.BusSettings())
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        formats = QActionGroup(menu)
        labels = _buses.FORMAT_LABELS
        # A single signal has no value: it is a waveform or a logic level.
        offered = ({k: v for k, v in labels.items() if k != "logic"} if is_bus
                   else {"auto": labels["analog"], "logic": "Logic"})
        current = own.format if own.format in offered else "auto"
        if is_bus and own.format == "logic":
            offered = labels
            current = "logic"
        for fmt, label in offered.items():
            action = QAction(label, menu, checkable=True, checked=fmt == current)
            action.triggered.connect(lambda _on=False, f=fmt:
                                     self._store_bus(key, replace(own, format=f)))
            formats.addAction(action)
            menu.addAction(action)
        menu.addSeparator()
        threshold = menu.addAction(f"Threshold: {own.threshold or 'automatic'}…")
        threshold.triggered.connect(lambda _on=False: self._ask_threshold(key, own))
        if is_bus:
            order = QAction("Reverse bit order", menu, checkable=True, checked=own.reverse)
            order.setToolTip("The lowest number is the most significant bit.")
            order.triggered.connect(lambda _on=False: self._store_bus(
                key, replace(own, reverse=not own.reverse)))
            menu.addAction(order)
        return menu

    def _ask_threshold(self, key: str, own: _buses.BusSettings) -> None:
        text, ok = QInputDialog.getText(
            self, "Threshold",
            f"Above which voltage is a bit of {key} a 1? A number, or an "
            "expression of the datasheet's parameters such as VDD/2.\n"
            "Empty: half of the highest level in each run.",
            QLineEdit.Normal, own.threshold)
        if not ok:
            return
        text = text.strip()
        df = self._state.active_df
        if text and df is not None:
            try:
                _tl.bus_thresholds(df, _tl.padded_run_ids(df), key, text)
            except ValueError as exc:
                QMessageBox.warning(self, "Threshold", str(exc))
                return
        self._store_bus(key, replace(own, threshold=text))

    def _store_bus(self, key: str, own: _buses.BusSettings) -> None:
        """Store the setting and show it, which takes the stacked layout."""
        if self._set_bus is None:
            return
        before = self.layout_combo.currentIndex()
        # First, so the redraw that storing causes is already the stacked one.
        self.layout_combo.blockSignals(True)
        self.layout_combo.setCurrentIndex(self.layout_combo.findData("stacked"))
        if not self._set_bus(key, own):
            self.layout_combo.setCurrentIndex(before)
        self.layout_combo.blockSignals(False)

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
        run_ids = [] if df is None else self._selected_run_ids(df)
        chosen = _tl.waveform_selection(
            self._state.current_stim, df, self._current_kind(),
            self.selected_signals(), run_ids,
            view in _tl.STACKED_VIEWS and self.layout_combo.currentData() == "stacked")
        if df is None:
            return OverlayRequest.build(view, "", [], **chosen)
        return OverlayRequest.build(
            view, self._resolve_dir(), run_ids,
            equations=(self._tran_equations()
                       if self._current_kind() == "transient" else []),
            window=self.window_combo.currentData() or "", **chosen,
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
        self._plot.export_latex(self, self._current_request())

    # ── Loading and drawing ───────────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        """True while a load or a batched draw is in progress."""
        return self._plot.busy

    def wait_idle(self, timeout_ms: int = 30000) -> bool:
        """Process events until the overlay is fully drawn (for tests)."""
        return self._plot.wait_idle(timeout_ms)

    def _refresh(self, *_a) -> None:
        """Read the waveform files again, then redraw."""
        self._plot.forget()
        self._redraw()

    def _cancel_load(self, *_a) -> None:
        self._plot.cancel()
        self._set_status("Load cancelled.")

    def _set_status(self, text: str, cancellable: bool = False) -> None:
        self.status_label.setText(text)
        self.btn_cancel.setVisible(cancellable)

    def _redraw(self, *_args) -> None:
        self._stale = False
        self.canvas.set_background(self._plot_theme()["bg"])
        self._plot.show(self._current_request())

    def _on_progress(self, done: int, total: int) -> None:
        self._set_status(f"Loading {done} / {total} files…", cancellable=True)

    @property
    def _hover_state(self) -> CurveHoverState | None:
        return self._plot.hover_state()
