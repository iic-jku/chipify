# Copyright (c) 2026 Santiago Hofwimmer
"""
editor_tab.py – Datasheet (YAML) editor: form view + raw view.

The form view is the description plus one tab per part of the datasheet:
**Sweep Parameters** (role, type and fields per parameter, see
:mod:`chipify.gui_qt.widgets.param_rows`), **Testbenches** (measurements and
captured signals, each with an optional alias), **Equations** and **Reports**.
Raw YAML replaces all of them with the text.

The form↔dict translation, the new-file template, and value formatting are the
framework-agnostic :mod:`chipify.uikit.services.yaml_editor_service`; the
form's widgets are wrapped in tiny ``.get()`` adapters for
``sync_form_to_yaml``. The custom ``ChipifyDumper`` (inline lists and parameter
mappings, quoted strings) is :mod:`chipify.uikit.widgets.yaml_dumper`.

Save preserves the file's comments/formatting when the form did not change the
data (it re-saves the original text); otherwise it dumps the edited dict. For
that, every part of the form hands back what it loaded until it is edited.
"""
from __future__ import annotations

import copy
import logging
import math
from collections.abc import Sequence
from pathlib import Path

import yaml
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chipify import settings
from chipify.analyses import SCHEMA_KEY_TO_CLASS
from chipify.uikit.services import net_probe as _probe
from chipify.uikit.services import yaml_editor_service as _ye
from chipify.uikit.widgets.yaml_dumper import ChipifyDumper, QuotedString, register
from chipify.gui_qt.widgets.helpers import autoclose_combo, deferred

log = logging.getLogger("chipify.gui_qt.tabs.editor")

_SKIP_KEYS = ("values", "measure", "engine", "source", *SCHEMA_KEY_TO_CLASS)
#: One form row per ``analyses.SCHEMA_KEY_TO_CLASS`` key (a test keeps the two
#: in step): YAML key, label, placeholder.
_ANALYSIS_ROWS = (
    ("transient_signals", "Transient", "e.g.  v(out), v(in), i(vdd)"),
    ("dc_signals", "DC Sweep", "e.g.  i(vdd), v(out)"),
    ("ac_signals", "AC / Bode", "e.g.  v(out), v(in)"),
    ("noise_signals", "Noise",
     "e.g.  onoise_spectrum, inoise_spectrum (VACASK: onoise, n(r1))"),
)
#: Placeholder of a captured signal's field, per analysis.
_SIGNAL_PLACEHOLDERS = {key: placeholder for key, _label, placeholder in _ANALYSIS_ROWS}
_ALIAS_TIP = (
    "Optional: the name chipify gives this result (columns, specs, equations, "
    "plots, reports). Empty: the testbench's name.")
#: A view snapshot that equals nothing, so an editor without one counts as unsaved.
_UNKNOWN = object()


class _Var:
    """Adapter giving a QLineEdit a Tk-``StringVar``-style ``.get()``.

    Lets ``yaml_editor_service.sync_form_to_yaml`` consume Qt widgets unchanged.
    """

    def __init__(self, widget: QLineEdit) -> None:
        self._w = widget

    def get(self) -> str:
        return self._w.text()


class _ComboVar:
    """``.get()`` adapter for a QComboBox; the default item maps to ``""``."""

    def __init__(self, widget: QComboBox, default_label: str = "(default)") -> None:
        self._w = widget
        self._default = default_label

    def get(self) -> str:
        txt = self._w.currentText()
        return "" if txt == self._default else txt


class _ComboDataVar:
    """``.get()`` adapter returning a QComboBox's current item data."""

    def __init__(self, widget: QComboBox) -> None:
        self._w = widget

    def get(self):
        return self._w.currentData()


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class DatasheetEditorTab(QWidget):
    """Edit the selected datasheet's YAML via a form or a raw text editor."""

    def __init__(self, window, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._window = window
        register()  # idempotent: ChipifyDumper representers

        self.current_yaml_path: str | None = None
        self.current_yaml_data: dict = {}
        self.raw_text: str = ""
        self.param_key: str = "params"
        self.test_key: str = "tests"
        self.param_vars: list[dict] = []
        #: The Sweep Parameters tab's rows (param_rows.ParamRow), in order.
        self.param_rows: list = []
        self.test_vars: list[dict] = []
        #: What the visible view held when it last matched the file (see
        #: _mark_clean); has_unsaved_changes compares against it.
        self._clean_snapshot: object = _UNKNOWN

        self._build_ui()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("Datasheet"))
        self.title_label = QLabel("—")
        self.title_label.setObjectName("Muted")
        top.addWidget(self.title_label)
        top.addSpacing(20)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Form View", "Raw YAML"])
        autoclose_combo(self.mode_combo)
        self.mode_combo.currentIndexChanged.connect(deferred(self._on_mode_change))
        top.addWidget(self.mode_combo)
        top.addStretch(1)
        self.btn_new = QPushButton("New…")
        self.btn_new.clicked.connect(self._action_new)
        top.addWidget(self.btn_new)
        self.btn_save = QPushButton("Save Datasheet")
        self.btn_save.setObjectName("Accent")
        self.btn_save.clicked.connect(self._save)
        top.addWidget(self.btn_save)
        root.addLayout(top)

        # Form view: the description and one tab per part of the datasheet.
        # Raw YAML replaces the whole form, equations and reports included,
        # since the text holds them too.
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_form_page())   # index 0 = Form
        self.stack.addWidget(self._build_raw_page())     # index 1 = Raw
        root.addWidget(self.stack, stretch=1)

    def _build_form_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        desc_row = QHBoxLayout()
        lbl_d = QLabel("DESCRIPTION")
        lbl_d.setObjectName("Heading")
        desc_row.addWidget(lbl_d)
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText(
            "One line, shown on the report cover and the batch report's summary")
        desc_row.addWidget(self.desc_edit, stretch=1)
        layout.addLayout(desc_row)

        from chipify.gui_qt.tabs.equations_tab import EquationsTab
        from chipify.gui_qt.widgets.reports_panel import ReportsPanel
        self.sections = QTabWidget()
        self.sections.addTab(self._build_params_page(), "Sweep Parameters")
        self.sections.addTab(self._build_tests_page(), "Testbenches")
        self.equations_panel = EquationsTab(self)
        self.sections.addTab(self.equations_panel, "Equations")
        self.reports_panel = ReportsPanel(self, self._window.app_state)
        self.sections.addTab(self.reports_panel, "Reports")
        self.sections.currentChanged.connect(self._on_section_changed)
        layout.addWidget(self.sections, stretch=1)
        return page

    @staticmethod
    def _scrolled(host: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(host)
        return scroll

    def _build_params_page(self) -> QWidget:
        host = QWidget()
        page = QVBoxLayout(host)
        hdr = QHBoxLayout()
        lbl_p = QLabel("SWEEP PARAMETERS")
        lbl_p.setObjectName("Heading")
        hdr.addWidget(lbl_p)
        hint = QLabel("Every combination of the values is one simulation case.")
        hint.setObjectName("Muted")
        hdr.addWidget(hint)
        hdr.addStretch(1)
        btn_add_p = QPushButton("+ Add Parameter")
        btn_add_p.clicked.connect(self._action_add_param)
        hdr.addWidget(btn_add_p)
        page.addLayout(hdr)
        self._param_box = QVBoxLayout()
        page.addLayout(self._param_box)
        self.case_count_label = QLabel()
        self.case_count_label.setObjectName("Muted")
        self.case_count_label.setWordWrap(True)
        page.addWidget(self.case_count_label)
        page.addStretch(1)
        return self._scrolled(host)

    def _build_tests_page(self) -> QWidget:
        host = QWidget()
        page = QVBoxLayout(host)
        hdr = QHBoxLayout()
        lbl_t = QLabel("TESTBENCHES")
        lbl_t.setObjectName("Heading")
        hdr.addWidget(lbl_t)
        hdr.addStretch(1)
        btn_add_t = QPushButton("+ Add Testbench")
        btn_add_t.clicked.connect(self._action_add_test)
        hdr.addWidget(btn_add_t)
        page.addLayout(hdr)
        self._tests_box = QVBoxLayout()
        page.addLayout(self._tests_box)
        page.addStretch(1)
        return self._scrolled(host)

    def _build_raw_page(self) -> QWidget:
        self.raw_editor = QPlainTextEdit()
        font = QFont("monospace")
        font.setStyleHint(QFont.Monospace)
        font.setPointSize(11)
        self.raw_editor.setFont(font)
        return self.raw_editor

    # ── Loading ───────────────────────────────────────────────────────────────

    def load_datasheet(self) -> None:
        """Load the window's currently selected datasheet into both views."""
        path = self._window.current_yaml_path
        if not path:
            self.current_yaml_path = None
            self.current_yaml_data = {}
            self.raw_text = ""
            self.title_label.setText("—")
            self.raw_editor.setPlainText("")
            self._build_form()
            self.equations_panel.reload()
            self.reports_panel.reload()
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
            self.current_yaml_data = yaml.safe_load(raw) or {}
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Load Error", f"Error loading datasheet:\n{exc}")
            return
        self.current_yaml_path = path
        self.raw_text = raw
        self.param_key, _ = _ye.get_params_dict(self.current_yaml_data)
        self.test_key, _ = _ye.get_tests_dict(self.current_yaml_data)
        self.title_label.setText(Path(path).name)
        self.raw_editor.setPlainText(raw)
        self._build_form()
        self.equations_panel.reload()
        self.reports_panel.reload()
        self._mark_clean()

    # ── Form build ────────────────────────────────────────────────────────────

    def _build_form(self) -> None:
        _clear_layout(self._param_box)
        _clear_layout(self._tests_box)
        self.param_vars = []
        self.param_rows = []
        self.test_vars = []
        self.param_key, params = _ye.get_params_dict(self.current_yaml_data)
        self.test_key, tests = _ye.get_tests_dict(self.current_yaml_data)
        self.desc_edit.setText(_ye.description_text(self.current_yaml_data))

        self._param_box.addWidget(self._build_param_card(params))

        if tests:
            for t_idx, (tb_name, tb_data) in enumerate(tests.items()):
                self._tests_box.addWidget(
                    self._build_test_card(t_idx, tb_name, tb_data or {})
                )
        else:
            empty = QLabel("No testbenches yet — click  + Add Testbench")
            empty.setObjectName("Muted")
            self._tests_box.addWidget(empty)

    def _build_param_card(self, params: dict) -> QFrame:
        """One grid row per parameter, so the columns line up across rows."""
        from chipify.gui_qt.widgets.param_rows import ParamRow

        card = QFrame()
        card.setObjectName("Card")
        grid = QGridLayout(card)
        for col, txt in enumerate(("Name", "Role", "Type", "Values", "Sweeps")):
            lbl = QLabel(txt)
            lbl.setObjectName("Muted")
            grid.addWidget(lbl, 0, col)
        self.param_rows = []
        top = Qt.AlignTop
        for i, (name, raw) in enumerate((params or {}).items()):
            row = ParamRow(str(name), raw, on_change=self._update_case_count)
            row.delete_button.clicked.connect(
                lambda _=False, idx=i: self._action_del_param(idx))
            r = i + 1
            grid.addWidget(row.name_edit, r, 0, top)
            grid.addWidget(row.role_combo, r, 1, top)
            grid.addWidget(row.type_combo, r, 2, top)
            grid.addWidget(row.fields, r, 3)
            grid.addWidget(row.count_label, r, 4, top)
            grid.addWidget(row.delete_button, r, 5, top)
            self.param_rows.append(row)
            self.param_vars.append({"key": _Var(row.name_edit), "value": row})
        if not params:
            hint = QLabel("No parameters yet — click  + Add Parameter")
            hint.setObjectName("Muted")
            grid.addWidget(hint, 1, 0, 1, 5)
        grid.setColumnStretch(3, 1)
        self._update_case_count()
        return card

    def _update_case_count(self) -> None:
        """The footer under the parameters: how many cases the sweep makes."""
        counts: list[tuple[str, int]] = []
        for row in self.param_rows:
            values, _error = row.expand()
            if values is None:
                self.case_count_label.setText(
                    "Fix the parameters marked ⚠ to see the number of cases.")
                return
            counts.append((row.name() or "?", len(values)))
        if not counts:
            self.case_count_label.setText("No parameters: one case.")
            return
        total = math.prod(n for _, n in counts)
        noun = "case" if total == 1 else "cases"
        if len(counts) == 1:
            self.case_count_label.setText(f"{total:,} {noun}")
        else:
            parts = " × ".join(f"{name} {n}" for name, n in counts)
            self.case_count_label.setText(f"{total:,} {noun} = {parts}")

    def _build_test_card(self, t_idx: int, tb_name: str, tb_data: dict) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)

        hdr = QHBoxLayout()
        name_e = QLineEdit(str(tb_name))
        name_e.setPlaceholderText("testbench name (tb/*.sch)")
        hdr.addWidget(name_e, stretch=1)
        eng_lbl = QLabel("Engine")
        eng_lbl.setObjectName("Muted")
        hdr.addWidget(eng_lbl)
        from chipify.engines import engine_names
        engines = list(engine_names())
        engine_combo = QComboBox()
        engine_combo.addItems(["(default)"] + engines)
        engine_combo.setToolTip(
            "Simulator engine for this testbench. '(default)' uses the global "
            "default from Settings."
        )
        cur_engine = str(tb_data.get("engine", "") or "").strip().lower()
        engine_combo.setCurrentText(
            cur_engine if cur_engine in engines else "(default)"
        )
        autoclose_combo(engine_combo)
        hdr.addWidget(engine_combo)
        src_lbl = QLabel("Source")
        src_lbl.setObjectName("Muted")
        hdr.addWidget(src_lbl)
        source_combo = QComboBox()
        source_combo.addItems(["xschem", "netlist"])
        source_combo.setToolTip(
            "Where this testbench's netlist comes from. 'xschem' netlists the "
            "schematic tb/<name>.sch; 'netlist' loads an existing deck at "
            "tb/<name>.spice (ngspice) or tb/<name>.sim (vacask) directly."
        )
        cur_source = str(tb_data.get("source", "") or "").strip().lower()
        source_combo.setCurrentText(cur_source if cur_source == "netlist" else "xschem")
        autoclose_combo(source_combo)
        hdr.addWidget(source_combo)
        del_t = QPushButton("✕ Delete")
        del_t.clicked.connect(lambda _=False, i=t_idx: self._action_del_test(i))
        hdr.addWidget(del_t)
        v.addLayout(hdr)

        meas_hdr = QHBoxLayout()
        meas_lbl = QLabel("MEASUREMENTS")
        meas_lbl.setObjectName("Muted")
        meas_hdr.addWidget(meas_lbl)
        meas_hdr.addStretch(1)
        add_v = QPushButton("+ Add Measurement")
        add_v.clicked.connect(lambda _=False, i=t_idx: self._action_add_value(i))
        meas_hdr.addWidget(add_v)
        v.addLayout(meas_hdr)

        grid = QGridLayout()
        for col, txt in enumerate(("Measurement", "Alias", "Min", "Typ", "Max", "Unit")):
            lbl = QLabel(txt)
            lbl.setObjectName("Muted")
            grid.addWidget(lbl, 0, col)
        test_val_vars: list[dict] = []
        row_i = 1
        for v_name, v_data in tb_data.items():
            if v_name in _SKIP_KEYS:
                continue
            if not isinstance(v_data, dict):
                v_data = {}
            name_v = QLineEdit(str(v_name))
            name_v.setToolTip("The testbench's name for the value (the vector it measures).")
            alias_v = QLineEdit(str(v_data.get("alias") or ""))
            alias_v.setPlaceholderText("as in the testbench")
            alias_v.setToolTip(_ALIAS_TIP)
            min_v = QLineEdit(_ye.fmt_bound(v_data.get("vmin", v_data.get("min", ""))))
            typ_v = QLineEdit(_ye.fmt_bound(v_data.get("vtyp", v_data.get("typ", ""))))
            max_v = QLineEdit(_ye.fmt_bound(v_data.get("vmax", v_data.get("max", ""))))
            unit_v = QLineEdit(str(v_data.get("unit", v_data.get("units", "")) or ""))
            unit_v.setPlaceholderText("V, Hz…")
            # Wide enough for a full bound such as -1.2345e-12 (fixed 80 px
            # fields cut such values off), measured in the field's own font,
            # which the theme's stylesheet sets when the field is polished.
            for w, sample in ((min_v, "-1.2345e-12"), (typ_v, "-1.2345e-12"),
                              (max_v, "-1.2345e-12"), (unit_v, "mV/√Hz")):
                w.ensurePolished()
                w.setMinimumWidth(w.fontMetrics().horizontalAdvance(sample) + 24)
            delv = self._del_button(
                lambda _=False, t=t_idx, n=v_name: self._action_del_value(t, n)
            )
            for col, w in enumerate((name_v, alias_v, min_v, typ_v, max_v, unit_v, delv)):
                grid.addWidget(w, row_i, col)
            test_val_vars.append({
                "name": _Var(name_v), "alias": _Var(alias_v), "vmin": _Var(min_v),
                "vmax": _Var(max_v), "vtyp": _Var(typ_v),
                "unit": _Var(unit_v),
                "orig_name": str(v_name),
            })
            row_i += 1
        if row_i == 1:
            none_lbl = QLabel("No measurements yet")
            none_lbl.setObjectName("Muted")
            grid.addWidget(none_lbl, 1, 0, 1, 6)
        for col, stretch in enumerate((3, 2, 1, 1, 1, 1)):
            grid.setColumnStretch(col, stretch)
        v.addLayout(grid)

        sig_hdr = QHBoxLayout()
        cap = QLabel("CAPTURED SIGNALS")
        cap.setObjectName("Muted")
        sig_hdr.addWidget(cap)
        sig_hdr.addStretch(1)
        add_s = QPushButton("+ Add Signal")
        sig_hdr.addWidget(add_s)
        v.addLayout(sig_hdr)
        sig_grid = QGridLayout()
        for col, txt in enumerate(("Type", "Signal", "Alias")):
            lbl = QLabel(txt)
            lbl.setObjectName("Muted")
            sig_grid.addWidget(lbl, 0, col)
        sig_grid.setColumnStretch(1, 3)
        sig_grid.setColumnStretch(2, 2)
        signal_rows: list[dict] = []
        for yaml_key, _label, _placeholder in _ANALYSIS_ROWS:
            existing = tb_data.get(yaml_key)
            if existing is None:
                continue
            for entry in existing if isinstance(existing, list) else [existing]:
                if isinstance(entry, dict):
                    signal = str(entry.get("signal") or "")
                    alias = str(entry.get("alias") or "")
                else:
                    signal, alias = str(entry), ""
                self._add_signal_row(sig_grid, signal_rows, yaml_key, signal, alias)
        add_s.clicked.connect(
            lambda _=False, g=sig_grid, rows=signal_rows:
                self._add_signal_row(g, rows, "transient_signals", "", "", focus=True))
        v.addLayout(sig_grid)

        self.test_vars.append({
            "tb_name": _Var(name_e),
            "engine": _ComboVar(engine_combo),
            "source": _ComboVar(source_combo),
            "values": test_val_vars,
            "signal_rows": signal_rows,
        })
        return card

    def _add_signal_row(self, grid: QGridLayout, rows: list[dict], kind: str,
                        signal: str, alias: str, focus: bool = False) -> None:
        """Append one captured signal (analysis, testbench name, alias) to a card.

        Added and removed in place, without rebuilding the form: an empty row
        is written nowhere, so a rebuild would drop it before it is filled.
        """
        type_combo = autoclose_combo(QComboBox())
        for key, label, _placeholder in _ANALYSIS_ROWS:
            type_combo.addItem(label, key)
        type_combo.setCurrentIndex(max(0, type_combo.findData(kind)))
        type_combo.setToolTip("The analysis whose waveforms this signal is captured from.")
        sig_e = QLineEdit(signal)
        sig_e.setToolTip("The signal as the testbench names it.")
        alias_e = QLineEdit(alias)
        alias_e.setPlaceholderText("as in the testbench")
        alias_e.setToolTip(_ALIAS_TIP)

        def show_placeholder(*_a) -> None:
            sig_e.setPlaceholderText(_SIGNAL_PLACEHOLDERS.get(type_combo.currentData(), ""))

        show_placeholder()
        type_combo.currentIndexChanged.connect(show_placeholder)
        row = {"kind": _ComboDataVar(type_combo), "signal": _Var(sig_e),
               "alias": _Var(alias_e)}
        widgets = [type_combo, sig_e, alias_e]

        def remove(_checked: bool = False) -> None:
            for w in widgets:
                grid.removeWidget(w)
                w.deleteLater()
            rows.remove(row)

        row["delete_button"] = self._del_button(remove)
        widgets.append(row["delete_button"])
        r = grid.rowCount()
        for col, w in enumerate(widgets):
            grid.addWidget(w, r, col)
        rows.append(row)
        if focus:
            sig_e.setFocus()

    def _del_button(self, slot) -> QToolButton:
        btn = QToolButton()
        btn.setText("✕")
        btn.clicked.connect(slot)
        return btn

    # ── Form ↔ state ──────────────────────────────────────────────────────────

    def _sync_to_state(self) -> None:
        if not isinstance(self.current_yaml_data, dict):
            self.current_yaml_data = {}
        self.current_yaml_data = _ye.sync_form_to_yaml(
            self.current_yaml_data, self.param_key, self.test_key,
            self.param_vars, self.test_vars, QuotedString,
        )
        self.current_yaml_data = _ye.set_description(
            self.current_yaml_data, self.desc_edit.text())

    def _action_add_param(self) -> None:
        self._sync_to_state()
        params = self.current_yaml_data.setdefault(self.param_key, {})
        # A free name: a second "new_param" replaced the first one.
        name, n = "new_param", 1
        while name in params:
            name = f"new_param_{n}"
            n += 1
        params[name] = [1, 2]
        self._build_form()

    def _action_del_param(self, idx: int) -> None:
        self._sync_to_state()
        keys = list(self.current_yaml_data.get(self.param_key, {}).keys())
        if idx < len(keys):
            del self.current_yaml_data[self.param_key][keys[idx]]
        self._build_form()

    def _action_add_test(self) -> None:
        self._sync_to_state()
        self.current_yaml_data.setdefault(self.test_key, {})["new_testbench"] = {}
        self._build_form()

    def _action_del_test(self, idx: int) -> None:
        self._sync_to_state()
        keys = list(self.current_yaml_data.get(self.test_key, {}).keys())
        if idx < len(keys):
            del self.current_yaml_data[self.test_key][keys[idx]]
        self._build_form()

    def _action_add_value(self, test_idx: int) -> None:
        self._sync_to_state()
        keys = list(self.current_yaml_data.get(self.test_key, {}).keys())
        if test_idx < len(keys):
            tb = self.current_yaml_data[self.test_key][keys[test_idx]]
            name, n = "new_measurement", 1
            while name in tb:
                name = f"new_measurement_{n}"
                n += 1
            tb[name] = {}
        self._build_form()

    def _action_del_value(self, test_idx: int, val_name: str) -> None:
        self._sync_to_state()
        keys = list(self.current_yaml_data.get(self.test_key, {}).keys())
        if test_idx < len(keys):
            tb = self.current_yaml_data[self.test_key][keys[test_idx]]
            tb.pop(val_name, None)
        self._build_form()

    # ── Mode switch ───────────────────────────────────────────────────────────

    def _on_mode_change(self, *_a) -> None:
        # Asked while the stack still shows the old view. A switch converts the
        # content (the raw text may be re-dumped), which is not an edit, so a
        # clean editor stays clean and a dirty one stays dirty.
        was_clean = not self.has_unsaved_changes()
        if self.mode_combo.currentText() == "Form View":
            try:
                self.current_yaml_data = yaml.safe_load(self.raw_editor.toPlainText()) or {}
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "YAML Error", f"Syntax error:\n{exc}")
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentText("Raw YAML")
                self.mode_combo.blockSignals(False)
                return
            self._build_form()
            # The raw text may have changed equations: or reports: too.
            self.equations_panel.reload()
            self.reports_panel.reload()
            self.stack.setCurrentIndex(0)
        else:
            self._sync_to_state()
            if not self._raw_matches_state():
                self.raw_editor.setPlainText(self._dump())
            self.stack.setCurrentIndex(1)
        if was_clean:
            self._mark_clean()

    def _on_section_changed(self, index: int) -> None:
        # The Reports tab offers the names the other tabs define, so a
        # measurement or alias added a moment ago is listed.
        if self.sections.widget(index) is self.reports_panel:
            self.reports_panel.refresh_choices()

    def _raw_matches_state(self) -> bool:
        try:
            text = self.raw_editor.toPlainText()
            return bool(text.strip()) and yaml.safe_load(text) == self.current_yaml_data
        except Exception:  # noqa: BLE001
            return False

    def _dump(self) -> str:
        return yaml.dump(self.current_yaml_data, Dumper=ChipifyDumper,
                         default_flow_style=False, sort_keys=False)

    # ── New / Save ────────────────────────────────────────────────────────────

    def _action_new(self) -> None:
        from chipify.gui_qt.widgets.new_datasheet_dialog import NewDatasheetDialog

        # The selector's list, not a rescan: refresh_datasheets() rebuilds the
        # combo and could leave it showing another datasheet than the editor.
        combo = self._window.datasheet_combo
        existing = [combo.itemText(i) for i in range(combo.count())
                    if combo.itemText(i) != self._window.NO_DATASHEETS]
        dlg = NewDatasheetDialog(self, existing)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.name():
            return
        # Before the copy is taken: saving here puts the edits into a copy of
        # the open datasheet, and Cancel leaves no new file behind.
        if not self.confirm_unsaved_changes():
            return
        source = dlg.source()
        try:
            path = _ye.create_datasheet(
                settings.IN_DIR, dlg.name(),
                source=str(Path(settings.IN_DIR) / source) if source else None)
        except (ValueError, FileExistsError, OSError) as exc:
            QMessageBox.critical(self, "New Datasheet", str(exc))
            return
        self._window.set_active_datasheet(Path(path).name)
        origin = f" from {source}" if source else ""
        self._window.set_status(f"Created {Path(path).name}{origin}", "#2ecc71")

    def _compute_save_text(self) -> str:
        """Return the YAML text to persist for the current editor state.

        Form view dumps the synced dict (preserving the original raw text when
        the form didn't change the data, so comments survive); raw view returns
        the editor text after validating it parses. Raises on malformed raw YAML.
        """
        if self.mode_combo.currentText() == "Form View":
            self._sync_to_state()
            if self._raw_matches_state():
                return self.raw_editor.toPlainText()
            text = self._dump()
            self.raw_editor.setPlainText(text)  # keep the raw view in sync
            return text
        text = self.raw_editor.toPlainText()
        yaml.safe_load(text)  # validate — raises on malformed YAML
        return text

    def _save(self) -> bool:
        """Write the editor's state to the datasheet; False when nothing was saved."""
        if not self.current_yaml_path:
            QMessageBox.warning(self, "Save", "No datasheet selected.")
            return False
        try:
            text = self._compute_save_text()
            with open(self.current_yaml_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Save Error", f"Could not save datasheet:\n{exc}")
            return False
        self.raw_text = text
        self._mark_clean()
        self._window.set_status("Datasheet saved.", "#2ecc71")
        return True

    def _form_document(self) -> dict:
        """The form's data synced onto a copy of the document (nothing changes)."""
        data = self.current_yaml_data if isinstance(self.current_yaml_data, dict) else {}
        data = _ye.sync_form_to_yaml(
            copy.deepcopy(data), self.param_key, self.test_key,
            self.param_vars, self.test_vars, QuotedString,
        )
        return _ye.set_description(data, self.desc_edit.text())

    def current_document(self) -> dict:
        """The datasheet as the visible view holds it, without syncing or saving.

        Other parts of the window derive their testbench and name lists from it,
        so they offer names before they are saved. In Raw view, text that
        does not parse yields the document as last synced.
        """
        if self.stack.currentIndex() != 1:
            return self._form_document()
        try:
            data = yaml.safe_load(self.raw_editor.toPlainText())
        except Exception:  # noqa: BLE001 — half-typed YAML
            data = None
        return data if isinstance(data, dict) else copy.deepcopy(self.current_yaml_data or {})

    def _view_snapshot(self) -> object:
        """What the visible view holds: the form's data, or the raw text.

        Keyed on the stack, not the mode combo: while a mode switch is pending
        the combo already names the new view but the old one is still shown.
        """
        if self.stack.currentIndex() == 0:
            return self._form_document()
        return self.raw_editor.toPlainText()

    def _mark_clean(self) -> None:
        """Record the visible view as matching the file (after load or save)."""
        try:
            self._clean_snapshot = self._view_snapshot()
        except Exception:  # noqa: BLE001
            self._clean_snapshot = _UNKNOWN

    def has_unsaved_changes(self) -> bool:
        """True when the visible view differs from when it last matched the file.

        Not "would Save write something else": the form's own round trip
        changes some untouched values (a sweep value ``1.0e-14`` comes back
        as the string ``'1e-14'``, a bound written ``2.1e9`` as a float),
        which would flag 3 of 150 real datasheets checked on 2026-11-10 as
        edited right after loading. Raw text that does not parse is compared
        as text, so it counts as unsaved once typed.
        """
        if not self.current_yaml_path:
            return False
        try:
            return self._view_snapshot() != self._clean_snapshot
        except Exception:  # noqa: BLE001
            return True

    def confirm_unsaved_changes(self) -> bool:
        """Ask to save or discard unsaved edits before another datasheet loads.

        Loading rereads the file, so switching datasheets (or New…, which
        switches to the new one) used to drop form and raw edits without a
        word. Returns True when the caller may go on: nothing was unsaved, the
        edits were saved, or the user discarded them. False on Cancel or a
        failed save, and the editor keeps its edits.
        """
        if not self.has_unsaved_changes():
            return True
        choice = QMessageBox.question(
            self, "Unsaved Changes",
            f"{Path(self.current_yaml_path).name} has unsaved changes.\n"
            "Save them before switching?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if choice == QMessageBox.Save:
            return self._save()
        return choice == QMessageBox.Discard

    def set_document_key(self, key: str, value) -> bool:
        """Set (or remove, when *value* is None) a top-level YAML key and save.

        Used by the embedded equations panel to persist ``equations:`` /
        ``transient_equations:`` without clobbering concurrent edits: the
        current view's state (form widgets or raw text) is synced into the
        document first, then the key is applied and the file written. Returns
        True on success; failures surface a dialog and return False.
        """
        if not self.current_yaml_path:
            QMessageBox.warning(self, "Save", "No datasheet selected.")
            return False
        if self.mode_combo.currentText() == "Form View":
            self._sync_to_state()
        else:
            try:
                self.current_yaml_data = yaml.safe_load(self.raw_editor.toPlainText()) or {}
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "YAML Error",
                                     f"Raw view has invalid YAML:\n{exc}")
                return False
        if value is None:
            self.current_yaml_data.pop(key, None)
        else:
            self.current_yaml_data[key] = value
        text = self._dump()
        try:
            with open(self.current_yaml_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Save Error", f"Could not save datasheet:\n{exc}")
            return False
        self.raw_text = text
        self.raw_editor.setPlainText(text)
        if self.mode_combo.currentText() == "Form View":
            self._build_form()  # reflect any raw-synced changes
        self._mark_clean()
        self._window.set_status("Datasheet saved.", "#2ecc71")
        return True

    def set_signals(self, testbench: str, kind: str, nets: Sequence[str],
                    on: bool) -> bool:
        """Add or remove *nets* in the signals *testbench* captures.

        The change stays unsaved, like a typed one; Run saves it. In Raw view
        the text is written anew from the data, as :meth:`set_document_key`
        does, so its comments are lost; text that is not valid YAML is left
        alone. True when the document changed.
        """
        raw = self.stack.currentIndex() == 1
        if raw:
            try:
                data = yaml.safe_load(self.raw_editor.toPlainText())
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "YAML Error",
                                     f"Raw view has invalid YAML:\n{exc}")
                return False
            self.current_yaml_data = data if isinstance(data, dict) else {}
        else:
            self._sync_to_state()
        # A list, not a generator: any() would stop at the first change.
        if not any([_probe.set_signal(self.current_yaml_data, testbench, kind, net, on)
                    for net in nets]):
            return False
        if raw:
            self.raw_editor.setPlainText(self._dump())
        else:
            self._build_form()
        return True

    def window_reapply_equations(self) -> None:
        """Delegate for the embedded equations panel."""
        self._window.reapply_equations()

    def autosave_for_run(self, yaml_path: str) -> bool:
        """Persist unsaved edits for the datasheet about to be simulated.

        Called by the simulation controller before a run so the sweep uses what
        the user currently sees in the editor. Returns True when it's safe to
        proceed — saved, nothing edited, or the editor isn't showing
        *yaml_path*. Returns False only when the current content is invalid
        (e.g. malformed raw YAML), so the caller can cancel rather than
        silently run stale data.
        """
        if not self.current_yaml_path or self.current_yaml_path != yaml_path:
            return True  # editor isn't showing the datasheet being run
        if not self.has_unsaved_changes():
            # The file already holds what the view shows. Writing "what Save
            # would write" here rewrote untouched datasheets on every Run: the
            # form's round trip is lossy for some (comments dropped, a sweep
            # value 1.0e-14 written as 1e-14, which YAML 1.1 reads as a string).
            return True
        try:
            text = self._compute_save_text()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(
                self, "Auto-save",
                "The datasheet has unsaved changes that aren't valid YAML, so "
                f"the run was canceled:\n{exc}",
            )
            return False
        if text == self.raw_text:
            self._mark_clean()  # the file already holds what the view shows
            return True  # nothing changed — don't rewrite the file
        try:
            with open(self.current_yaml_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            QMessageBox.critical(self, "Auto-save", f"Could not save datasheet:\n{exc}")
            return False
        self.raw_text = text
        self._mark_clean()
        self._window.set_status("Datasheet auto-saved before run.", "#2ecc71")
        return True
