# Copyright (c) 2026 Santiago Hofwimmer
"""
probe_panel.py – The waveforms of the nets picked in the Schematic tab.

Draws like the Plots tab (:mod:`chipify.gui_qt.services.overlay_plot`), but for
one testbench and the picked nets. Only the loaded run's CSV files say whether
a net was recorded: the run is read with the current datasheet, which may list
nets that were added after it. When there is nothing to draw, the panel says
why instead of showing empty axes.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chipify import buses as _buses
from chipify import data_loader as _dl
from chipify import settings
from chipify.gui_qt.services.overlay_loader import OverlayRequest
from chipify.gui_qt.services.overlay_plot import OverlayPlot
from chipify.gui_qt.services.schematic_loader import SchematicLoader
from chipify.gui_qt.widgets.helpers import (compact_combo, deferred,
                                          elide_horizontally, layout_combo)
from chipify.gui_qt.widgets.mpl_canvas import MplCanvas
from chipify.overlay_data import csv_suffix
from chipify.uikit.services import net_probe
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.state import AppState

NO_RUN = "No run is loaded. Run a simulation or load one from the history."
NEWER = ("A schematic was edited after this run: xschem may have renamed nets, "
         "above all unnamed ones (net1).")

_KIND_LABEL = {kind: label for label, kind in _tl.KIND_LABELS.items()
               if kind in net_probe.KIND_KEYS}


def _newer_than(schematics: Sequence[Path], csv: Path) -> bool:
    """True when a schematic was written after the run's file *csv*."""
    run = csv.stat().st_mtime
    return any(p.is_file() and p.stat().st_mtime > run for p in schematics)


class ProbePanel(QWidget):
    """Plots :meth:`show_nets`'s nets over the selected runs."""

    def __init__(self, app_state: AppState, plot_theme: Callable[[], dict],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = app_state
        self._plot_theme = plot_theme
        self._testbench = ""
        #: The picked nets with the datasheet's names for them per analysis.
        self._nets: list[tuple[str, dict[str, str]]] = []
        self._schematics: list[Path] = []
        #: The columns of a run's files, by folder, testbench and analysis.
        self._columns: dict[tuple[str, str, str], tuple[str, ...]] = {}
        self._age = SchematicLoader(self)
        self._age.loaded.connect(self._on_age)
        self._build_ui()
        self.plot = OverlayPlot(self.canvas, app_state, plot_theme,
                                self._current_group, parent=self)
        self.plot.loading.connect(lambda: self.status_label.setText("Loading waveforms…"))
        self.plot.progress.connect(
            lambda done, total: self.status_label.setText(f"Loading {done} / {total} files…"))
        self.plot.idle.connect(lambda: self.status_label.setText(""))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        controls = QHBoxLayout()
        self.kind_combo = QComboBox()
        compact_combo(self.kind_combo, length=9)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(list(_tl.RUN_MODE_LABELS))
        compact_combo(self.mode_combo, length=9)
        self.n_edit = QLineEdit("10")
        self.n_edit.setFixedWidth(70)
        self.n_edit.setPlaceholderText("N or ids…")
        self.group_combo = QComboBox()
        self.group_combo.addItem("None")
        compact_combo(self.group_combo, length=9)
        controls.addWidget(self.kind_combo)
        controls.addWidget(QLabel("Runs:"))
        controls.addWidget(self.mode_combo)
        controls.addWidget(self.n_edit)
        controls.addWidget(QLabel("Group by:"))
        controls.addWidget(self.group_combo)
        self.layout_combo = layout_combo()
        controls.addWidget(self.layout_combo)
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        elide_horizontally(self.status_label)
        controls.addWidget(self.status_label, stretch=1)
        self.btn_export = QPushButton("Export…")
        self.btn_export.clicked.connect(self._export)
        controls.addWidget(self.btn_export)
        self.btn_latex = QPushButton("TeX Export")
        self.btn_latex.clicked.connect(self._export_latex)
        controls.addWidget(self.btn_latex)
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self._close)
        controls.addWidget(self.btn_close)
        layout.addLayout(controls)
        self.note_label = QLabel("")
        self.note_label.setObjectName("Muted")
        self.note_label.setWordWrap(True)
        self.note_label.hide()
        layout.addWidget(self.note_label)
        self.canvas = MplCanvas(figsize=(8, 3))
        layout.addWidget(self.canvas, stretch=1)

        self.kind_combo.currentIndexChanged.connect(deferred(self.redraw))
        self.mode_combo.currentIndexChanged.connect(deferred(self._on_mode))
        self.group_combo.currentIndexChanged.connect(deferred(self.redraw))
        self.layout_combo.currentIndexChanged.connect(deferred(self.redraw))
        self.n_edit.editingFinished.connect(self.redraw)
        self._on_mode_visibility()

    # ── What the loaded run recorded ──────────────────────────────────────────

    def _dir(self, kind: str) -> str:
        df = self._state.active_df
        return "" if df is None else _tl.resolve_analysis_dir(df, settings.OUT_DIR, kind)

    def recorded(self, testbench: str, net: str, names: dict[str, str]) -> dict[str, str]:
        """``{kind: signal}`` under which the loaded run holds *net*. *names*
        are the datasheet's names for it."""
        out: dict[str, str] = {}
        for kind in net_probe.KIND_KEYS:
            adir = self._dir(kind)
            if not adir:
                continue
            key = (adir, testbench, kind)
            columns = self._columns.get(key) or net_probe.recorded_columns(
                adir, _tl.padded_run_ids(self._state.active_df), testbench, kind)
            if columns:
                self._columns[key] = columns
            name = net_probe.recorded_name(columns, net, names.get(kind))
            if name is not None:
                out[kind] = name
        return out

    # ── Showing ───────────────────────────────────────────────────────────────

    def stack(self) -> None:
        """Choose the stacked layout for the next :meth:`show_nets`."""
        self.layout_combo.blockSignals(True)
        self.layout_combo.setCurrentIndex(self.layout_combo.findData("stacked"))
        self.layout_combo.blockSignals(False)

    def show_nets(self, testbench: str, nets: list[tuple[str, dict[str, str]]],
                  schematics: list[Path]) -> None:
        """Plot *nets* of *testbench*; *schematics* are the files its net names
        come from."""
        self._testbench, self._nets, self._schematics = testbench, nets, schematics
        self._fill_groups()
        self._fill_kinds()
        self.redraw()

    def _fill_kinds(self) -> None:
        kinds = [k for k in net_probe.KIND_KEYS
                 if any(k in self.recorded(self._testbench, net, names)
                        for net, names in self._nets)]
        current = self.kind_combo.currentData()
        self.kind_combo.blockSignals(True)
        self.kind_combo.clear()
        for kind in kinds:
            self.kind_combo.addItem(_KIND_LABEL[kind], kind)
        if current in kinds:
            self.kind_combo.setCurrentIndex(kinds.index(current))
        self.kind_combo.blockSignals(False)
        self.kind_combo.setVisible(len(kinds) > 1)

    def _fill_groups(self) -> None:
        df, stim = self._state.active_df, self._state.current_stim
        swept = ([] if df is None or stim is None
                 else _dl.compute_plot_cols(df, stim).sweep_params)
        current = self.group_combo.currentText()
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItems(["None", *swept])
        if current in swept:
            self.group_combo.setCurrentText(current)
        self.group_combo.blockSignals(False)

    def _current_group(self) -> str:
        text = self.group_combo.currentText()
        return "" if text in ("", "None") else text

    def _on_mode_visibility(self) -> None:
        self.n_edit.setVisible(self.mode_combo.currentText() in ("First N", "Custom IDs"))

    def _on_mode(self, *_a) -> None:
        self._on_mode_visibility()
        self.redraw()

    def _request(self) -> tuple[OverlayRequest, list[str]]:
        """What to draw, and the picked nets the run did not record."""
        kind = self.kind_combo.currentData() or "transient"
        signals: list[str] = []
        missing: list[str] = []
        for net, names in self._nets:
            name = self.recorded(self._testbench, net, names).get(kind)
            if name is None:
                missing.append(net_probe.signal_name(net))
            elif name not in signals:
                signals.append(name)
        n = self.n_edit.text().strip()
        run_ids = _tl.select_run_ids(self._state.active_df, self.mode_combo.currentText(),
                                     n=int(n) if n.isdigit() else 10, custom=n)
        adir = self._dir(kind)
        stackable = kind in _tl.STACKED_VIEWS
        self.layout_combo.setVisible(stackable)
        stacked = stackable and self.layout_combo.currentData() == "stacked"
        # The buses of the run's files: the datasheet may have changed since.
        columns = list(self._columns.get((adir, self._testbench, kind), ()))
        chosen = _tl.waveform_selection(
            self._state.current_stim, self._state.active_df, kind,
            _buses.collapse(signals, columns) if stacked else signals,
            run_ids, stacked, columns)
        return OverlayRequest.build(kind, adir, run_ids, testbench=self._testbench,
                                    **chosen), missing

    def redraw(self, *_a) -> None:
        self.canvas.set_background(self._plot_theme()["bg"])
        self._age.cancel()
        if not self._nets:
            return
        req, missing = self._request()
        on = bool(req.signals)
        self.btn_export.setEnabled(on)
        self.btn_latex.setEnabled(on)
        gone = f"This run did not record {', '.join(missing)}." if missing else ""
        if self._state.active_df is None or not req.signals:
            self.plot.cancel()
            self._note("")
            self.plot.message(req.view, NO_RUN if self._state.active_df is None else
                              f"{gone}\nThe next run records it once it is captured.")
            return
        self._note(gone)
        self.plot.show(req)
        if req.run_ids:
            files, adir, tb = list(self._schematics), Path(req.adir), self._testbench
            self._age.request(gone, lambda _stop: _newer_than(
                files, next(adir.glob(f"run_*{csv_suffix(tb)}"))))

    def _on_age(self, note: object, newer: object) -> None:
        if newer:
            self._note(f"{note} {NEWER}".strip())

    def _note(self, text: str) -> None:
        self.note_label.setText(text)
        self.note_label.setVisible(bool(text))

    def _close(self) -> None:
        self.plot.cancel()
        self.hide()

    # ── Export ────────────────────────────────────────────────────────────────

    def _export(self) -> None:
        from chipify.gui_qt.services.figure_export import export_figure
        export_figure(self, self.canvas.figure, "nets", self._plot_theme())

    def _export_latex(self) -> None:
        self.plot.export_latex(self, self._request()[0])
