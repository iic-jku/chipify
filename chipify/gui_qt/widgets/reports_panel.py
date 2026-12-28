# Copyright (c) 2026 Santiago Hofwimmer
"""
reports_panel.py – The Datasheet Editor's Reports tab: the ``reports:`` block.

Chipify's paradigm is that a datasheet is fully buildable from the GUI; this is
the form for the block that declares which figures and reports a run produces.

Edits write through into the editor's document (``current_yaml_data``), like
every other tab of the form, and are saved with **Save Datasheet**; so the
unsaved-changes prompt and the save before a run cover them as well. Only edits
the user makes write through: filling a field with the value a combo shows
(``_commit_displayed``) changes the panel's own config, so looking at a plot
never marks the datasheet edited.

The per-plot form is **generated from** :data:`chipify.reports.PLOT_TYPES`
rather than hand-written per type: the registry already declares each type's
required and optional keys, so a new plot type gets a GUI for free and this
panel never becomes a second place that knows the plot vocabulary.
"""
from __future__ import annotations

import logging
from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chipify import data_loader as _dl
from chipify import spectrum as _spectrum
from chipify.buses import LAYOUTS
from chipify.reports import PLOT_TYPES, PlotSpec, ReportsConfig
from chipify.uikit.services import transient_loader as _tl
from chipify.uikit.services import yaml_editor_service as _ye

log = logging.getLogger("chipify.gui_qt.reports_panel")

_FIT_CURVES = ["Gauss (Normal)", "KDE (Smoothed)", "Uniform",
               "Log-Normal", "Exponential", "Chi-Squared", "None"]
_BINS = ["Auto", "10", "20", "50", "100", "200"]

#: How each option key is edited. Keyed by option name rather than by plot
#: type, so the ten keys across all types need ten entries, not one per
#: (type, key) pair.
_FIELD_KIND: dict[str, str] = {
    "x": "column", "y": "column",
    "param": "measurement", "target": "measurement",
    "group": "sweep",
    "signals": "signals",
    "runs": "runs",
    "fit": "fit",
    "bins": "bins",
    "zoom": "bool",
    "window": "window",
    "layout": "layout",
}


class _Choices:
    """Names offered by the panel's dropdowns.

    Takes the loaded results (so the lists hold what a plot can actually
    reference) and the datasheet as the editor shows it (*draft*), because a
    `reports:` block must be buildable before the first simulation has ever
    run, and a measurement or alias just added in the Testbenches tab must be
    offered before the next run.
    """

    def __init__(self, df, stim, draft=None) -> None:
        self._stims = [s for s in (draft, stim) if s is not None]
        self.stim = self._stims[0] if self._stims else None
        self.measurements: list[str] = []
        for source in self._stims:
            for test in getattr(source, "tests", None) or []:
                values = getattr(test, "value_lst", None) or []
                for val in values:
                    if val.name not in self.measurements:
                        self.measurements.append(val.name)
                # A measure: entry named like a value's testbench name defines
                # that value (stored under its alias), so it has no column.
                defining = {getattr(v, "source", v.name) for v in values}
                for name in (getattr(test, "measure", None) or {}):
                    if name not in self.measurements and name not in defining:
                        self.measurements.append(name)

        self.sweeps = list(dict.fromkeys(
            str(p) for source in self._stims for p in (getattr(source, "params", None) or {})))
        if df is not None and stim is not None:
            cols = _dl.compute_plot_cols(df, stim)
            if cols.sweep_params:
                # A parameter only the draft has is not in the run yet.
                new = [p for p in (getattr(draft, "params", None) or {})
                       if p not in (getattr(stim, "params", None) or {})]
                self.sweeps = list(dict.fromkeys(cols.sweep_params + new))
            for c in cols.output_cols:
                if c not in self.measurements:
                    self.measurements.append(c)
        # Scalar-equation results are plottable too. A loaded run carries them
        # as columns (above); before the first run they come from the datasheet.
        for source in self._stims:
            for eq in getattr(source, "equations", None) or []:
                name = str((eq or {}).get("name") or "").strip()
                if name and name not in self.measurements:
                    self.measurements.append(name)
        self.columns = list(dict.fromkeys(self.sweeps + self.measurements))

    def signals(self, plot_type: str) -> list[str]:
        kind = PLOT_TYPES[plot_type].kind
        if not kind:
            return []
        return list(dict.fromkeys(
            sig for source in self._stims for sig in _tl.list_kind_signals(source, kind)))


def _format_names() -> list[str]:
    from chipify.plugin_loader import get_exporter_plugins
    from chipify.reports import LATEX_FORMAT
    exts = [e.extension.lstrip(".").lower() for e in get_exporter_plugins()]
    return sorted(dict.fromkeys(exts)) + [LATEX_FORMAT]


class ReportsPanel(QWidget):
    """The Reports tab: the datasheet's ``reports:`` block."""

    def __init__(self, editor_tab, app_state, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editor = editor_tab
        self._state = app_state
        self._choices = _Choices(None, None)
        self._config = ReportsConfig()
        self._fields: dict[str, QWidget] = {}
        #: Set while the panel fills its own widgets: those are not edits.
        self._loading = False
        self._build_ui()
        self.reload()
        app_state.data_changed.connect(self._on_data_changed)

    def _draft_stim(self):
        """The datasheet as the editor shows it, through the schema validator.

        Names then match what a run would see, aliases included. None while the
        draft is invalid: the panel still opens and offers what it can.
        """
        try:
            from chipify.schema import validate_datasheet
            return validate_datasheet(self._editor.current_document())
        except Exception as exc:  # noqa: BLE001 — an invalid draft still opens
            log.debug("Could not derive names from the datasheet: %s", exc)
            return None

    # ── Load / write through ──────────────────────────────────────────────────

    def reload(self) -> None:
        """Show the document's ``reports:`` block (after a load or Raw→Form)."""
        self._loading = True
        try:
            self._config = self._load_config()
            self._choices = _Choices(self._state.current_df, self._state.current_stim,
                                     self._draft_stim())
            for fmt, box in self.format_checks.items():
                box.setChecked(fmt in self._config.formats)
            self.chk_pdf.setChecked(self._config.pdf)
            self.chk_md.setChecked(self._config.markdown)
            self.per_page_combo.setCurrentText(str(self._config.plots_per_page))
            self._refresh_plot_list()
        finally:
            self._loading = False

    def refresh_choices(self) -> None:
        """Rebuild the dropdown names (tab shown, results loaded)."""
        self._loading = True
        try:
            self._choices = _Choices(self._state.current_df, self._state.current_stim,
                                     self._draft_stim())
            self._build_detail(self._current())
        finally:
            self._loading = False

    def _on_data_changed(self, *_a, **_kw) -> None:
        self.refresh_choices()

    def _load_config(self) -> ReportsConfig:
        try:
            config = _ye.reports_to_config(self._editor.current_yaml_data or {})
        except Exception as exc:  # noqa: BLE001 — a bad block must still open
            log.warning("Could not parse the reports block: %s", exc)
            self.message.setText(
                "The datasheet's 'reports:' block could not be read. Your next "
                f"change here replaces it.\n{exc}")
            self.message.show()
            return ReportsConfig()
        self.message.hide()
        return config

    def _write_through(self) -> None:
        """Put the panel's block into the editor's document (saved with it)."""
        if self._loading:
            return
        data = self._editor.current_yaml_data
        if not isinstance(data, dict):
            return
        block = _ye.config_to_reports(self._collect())
        if block is None:
            data.pop("reports", None)
        else:
            data["reports"] = block
        self.message.hide()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)

        hdr = QHBoxLayout()
        title = QLabel("REPORTS")
        title.setObjectName("Heading")
        hdr.addWidget(title)
        hint = QLabel("Plots and documents a run generates. Saved with the datasheet.")
        hint.setObjectName("Muted")
        hdr.addWidget(hint)
        hdr.addStretch(1)
        self.btn_generate = QPushButton("Generate now")
        self.btn_generate.setToolTip(
            "Save the datasheet, then render these reports for the loaded results.")
        self.btn_generate.clicked.connect(self._generate_now)
        hdr.addWidget(self.btn_generate)
        root.addLayout(hdr)

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setObjectName("Muted")
        self.message.hide()
        root.addWidget(self.message)

        body = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(QLabel("Plots"))
        self.plot_list = QListWidget()
        self.plot_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.plot_list.setFixedWidth(240)
        self.plot_list.currentRowChanged.connect(self._on_select)
        left.addWidget(self.plot_list, stretch=1)

        btn_row = QHBoxLayout()
        self.btn_add = QPushButton("+ Add")
        self.btn_add.clicked.connect(self._add_plot)
        self.btn_del = QPushButton("✕ Remove")
        self.btn_del.clicked.connect(self._remove_plot)
        btn_row.addWidget(self.btn_add)
        btn_row.addWidget(self.btn_del)
        left.addLayout(btn_row)
        body.addLayout(left)

        self.detail = QGroupBox("Plot settings")
        self.detail_form = QFormLayout(self.detail)
        body.addWidget(self.detail, stretch=1)
        root.addLayout(body, stretch=1)

        # Defaults applied to every plot that does not override them.
        defaults = QGroupBox("Default formats")
        drow = QHBoxLayout(defaults)
        self.format_checks: dict[str, QCheckBox] = {}
        for fmt in _format_names():
            box = QCheckBox(fmt)
            box.toggled.connect(self._write_through)
            drow.addWidget(box)
            self.format_checks[fmt] = box
        drow.addStretch(1)
        root.addWidget(defaults)

        docs = QGroupBox("Documents")
        drow2 = QHBoxLayout(docs)
        self.chk_pdf = QCheckBox("PDF report")
        self.chk_pdf.toggled.connect(self._write_through)
        self.chk_md = QCheckBox("Markdown report")
        self.chk_md.toggled.connect(self._write_through)
        drow2.addWidget(self.chk_pdf)
        drow2.addWidget(self.chk_md)
        drow2.addSpacing(20)
        drow2.addWidget(QLabel("Plots per PDF page"))
        self.per_page_combo = QComboBox()
        self.per_page_combo.addItems(["1", "2"])
        self.per_page_combo.setToolTip(
            "2 stacks two plots on each portrait page, each at reduced height.")
        self.per_page_combo.currentTextChanged.connect(self._write_through)
        drow2.addWidget(self.per_page_combo)
        drow2.addStretch(1)
        root.addWidget(docs)

    # ── Plot list ─────────────────────────────────────────────────────────────

    def _refresh_plot_list(self, select: int = 0) -> None:
        self.plot_list.blockSignals(True)
        self.plot_list.clear()
        for spec in self._config.plots:
            self.plot_list.addItem(self._label(spec))
        self.plot_list.blockSignals(False)
        if self._config.plots:
            self.plot_list.setCurrentRow(min(select, len(self._config.plots) - 1))
        else:
            self._build_detail(None)

    @staticmethod
    def _label(spec: PlotSpec) -> str:
        from chipify.report_service import default_plot_name
        return f"{spec.type}  ·  {default_plot_name(spec)}"

    def _current(self) -> PlotSpec | None:
        row = self.plot_list.currentRow()
        if 0 <= row < len(self._config.plots):
            return self._config.plots[row]
        return None

    def _add_plot(self) -> None:
        self._config.plots.append(PlotSpec("scatter", options={}))
        self._refresh_plot_list(select=len(self._config.plots) - 1)
        self._write_through()

    def _remove_plot(self) -> None:
        row = self.plot_list.currentRow()
        if 0 <= row < len(self._config.plots):
            del self._config.plots[row]
            self._refresh_plot_list(select=max(0, row - 1))
            self._write_through()

    def _on_select(self, _row: int) -> None:
        self._build_detail(self._current())

    # ── Per-plot form, generated from PLOT_TYPES ──────────────────────────────

    def _build_detail(self, spec: PlotSpec | None) -> None:
        while self.detail_form.count():
            item = self.detail_form.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._fields.clear()
        if spec is None:
            self.detail_form.addRow(QLabel("Add a plot to configure it."))
            return

        type_combo = QComboBox()
        type_combo.addItems(sorted(PLOT_TYPES))
        type_combo.setCurrentText(spec.type)
        type_combo.currentTextChanged.connect(self._on_type_changed)
        self.detail_form.addRow("Type", type_combo)
        self._fields["type"] = type_combo

        name_edit = QLineEdit(spec.name)
        name_edit.setPlaceholderText("(derived from the settings below)")
        name_edit.textChanged.connect(lambda t: self._set_name(t))
        self.detail_form.addRow("File name", name_edit)
        self._fields["name"] = name_edit

        ptype = PLOT_TYPES[spec.type]
        for key in list(ptype.required) + list(ptype.optional):
            widget = self._make_field(spec, key)
            label = key.replace("_", " ").capitalize()
            if key in ptype.required:
                label += " *"
            self.detail_form.addRow(label, widget)
            self._fields[key] = widget
            # A combo shows its first item immediately, so an untouched field
            # would display a value the spec never recorded — and saving would
            # write a plot missing a key the user can plainly see filled in.
            self._commit_displayed(spec, key, widget)

        fmt_row = QWidget()
        fmt_layout = QHBoxLayout(fmt_row)
        fmt_layout.setContentsMargins(0, 0, 0, 0)
        self._fmt_overrides: dict[str, QCheckBox] = {}
        for fmt in _format_names():
            box = QCheckBox(fmt)
            box.setChecked(fmt in spec.formats)
            box.toggled.connect(lambda _c, f=fmt: self._toggle_format(f))
            fmt_layout.addWidget(box)
            self._fmt_overrides[fmt] = box
        fmt_layout.addStretch(1)
        self.detail_form.addRow("Formats", fmt_row)
        self.detail_form.addRow(QLabel(
            "<i>Leave every format unticked to use the defaults below.</i>"))

    @staticmethod
    def _displayed_value(widget: QWidget) -> Any:
        """What the widget currently shows, in the spec's own vocabulary."""
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QLineEdit):
            return [s.strip() for s in widget.text().split(",") if s.strip()]
        return None

    def _commit_displayed(self, spec: PlotSpec, key: str, widget: QWidget) -> None:
        """Record the widget's shown value when the spec has none yet."""
        if key in spec.options:
            return
        value = self._displayed_value(widget)
        if value in (None, "", [], False) or (key, value) == ("layout", LAYOUTS[0]):
            return          # the overlay is what a plot without the key is
        spec.options[key] = value

    def _make_field(self, spec: PlotSpec, key: str) -> QWidget:
        # A type's own kinds first: the yield matrix's x/y are swept inputs,
        # while a scatter's x/y may be any column.
        kind = (spec.plot_type.option_kinds.get(key)
                or _FIELD_KIND.get(key, "text"))
        value = spec.options.get(key)

        if kind == "bool":
            box = QCheckBox()
            box.setChecked(bool(value))
            box.toggled.connect(lambda v, k=key: self._set_option(k, bool(v)))
            return box

        if kind == "signals":
            edit = QLineEdit(", ".join(value or []))
            available = self._choices.signals(spec.type)
            edit.setPlaceholderText(
                ", ".join(available) if available
                else "all signals declared for this analysis")
            edit.textChanged.connect(lambda t, k=key: self._set_option(
                k, [s.strip() for s in t.split(",") if s.strip()] or None))
            return edit

        combo = QComboBox()
        combo.setEditable(kind in ("column", "measurement", "sweep", "axis_sweep"))
        items = {
            "column": self._choices.columns,
            "measurement": self._choices.measurements,
            "sweep": ["", *self._choices.sweeps],
            "axis_sweep": self._choices.sweeps,
            "runs": list(_tl.RUN_MODES),
            "fit": _FIT_CURVES,
            "bins": _BINS,
            "window": list(_spectrum.WINDOWS),
            "layout": list(LAYOUTS),
        }.get(kind, [])
        combo.addItems([str(i) for i in items])
        if value is not None:
            combo.setCurrentText(str(value))
        elif kind == "sweep":
            combo.setCurrentText("")
        combo.currentTextChanged.connect(
            lambda t, k=key: self._set_option(k, t or None))
        return combo

    # ── Edits ─────────────────────────────────────────────────────────────────

    def _set_option(self, key: str, value: Any) -> None:
        spec = self._current()
        if spec is None:
            return
        if value in (None, ""):
            spec.options.pop(key, None)
        else:
            spec.options[key] = value
        self._sync_label()
        self._write_through()

    def _set_name(self, text: str) -> None:
        spec = self._current()
        if spec is not None:
            spec.name = text.strip()
            self._sync_label()
            self._write_through()

    def _toggle_format(self, fmt: str) -> None:
        spec = self._current()
        if spec is None:
            return
        checked = self._fmt_overrides[fmt].isChecked()
        if checked and fmt not in spec.formats:
            spec.formats.append(fmt)
        elif not checked and fmt in spec.formats:
            spec.formats.remove(fmt)
        self._write_through()

    def _on_type_changed(self, new_type: str) -> None:
        spec = self._current()
        if spec is None or new_type == spec.type:
            return
        # Options are type-specific; keep only the ones the new type accepts.
        allowed = set(PLOT_TYPES[new_type].required) | set(PLOT_TYPES[new_type].optional)
        spec.type = new_type
        spec.options = {k: v for k, v in spec.options.items() if k in allowed}
        self._build_detail(spec)
        self._sync_label()
        self._write_through()

    def _sync_label(self) -> None:
        row = self.plot_list.currentRow()
        spec = self._current()
        if spec is not None and 0 <= row < self.plot_list.count():
            self.plot_list.item(row).setText(self._label(spec))

    # ── Collect / generate ────────────────────────────────────────────────────

    def _collect(self) -> ReportsConfig:
        self._config.formats = [f for f, b in self.format_checks.items() if b.isChecked()]
        self._config.pdf = self.chk_pdf.isChecked()
        self._config.markdown = self.chk_md.isChecked()
        self._config.plots_per_page = int(self.per_page_combo.currentText())
        return self._config

    def _generate_now(self) -> None:
        """Save the datasheet, then render its reports for the loaded results."""
        if not self._editor._save():
            return
        window = self._editor.window()
        if hasattr(window, "generate_reports"):
            window.generate_reports()
