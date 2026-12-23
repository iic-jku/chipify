# Copyright (c) 2026 Santiago Hofwimmer
"""
param_rows.py – The rows of the Datasheet Editor's Sweep Parameters tab.

Each row edits one ``parameters:`` entry: its name, its role (condition or
design parameter), its type (List, Step, Linear, Logarithmic) and the fields of
that type, with a preview of the values it sweeps. The user picks a type
instead of typing ``range(…)`` or ``linspace(…)``.

The conversion between the YAML value and the fields is pure logic in
:mod:`chipify.uikit.services.yaml_editor_service` (``ParamForm``); the preview
calls :func:`chipify.schema.expand_parameter`, the same expansion a run uses.

A row whose fields still show what it was loaded with hands back the loaded
YAML value itself, not a re-rendering of it: the form must never change a
datasheet the user did not edit (an untouched ``range(10)`` stays
``range(10)``, and an untouched datasheet is not marked unsaved).
"""
from __future__ import annotations

import copy
import re
from typing import Any, Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QWidget,
)

from chipify.gui_qt import theme
from chipify.gui_qt.widgets.flow_layout import FlowLayout
from chipify.gui_qt.widgets.helpers import autoclose_combo
from chipify.schema import ROLE_CONDITION, ROLE_DESIGN, SchemaError, expand_parameter
from chipify.uikit.services import yaml_editor_service as _ye
from chipify.uikit.widgets.yaml_dumper import FlowDict

#: Role combo: label → role.
ROLE_LABELS = {"Condition": ROLE_CONDITION, "Design parameter": ROLE_DESIGN}
_ROLE_TIP = (
    "Condition: an operating condition every design has to survive "
    "(temperature, supply, corner, seed).\n"
    "Design parameter: a design choice such as a device's W or L. Every "
    "combination of the design parameters' values is one design point, and the "
    "Measurements tab and the report show the yield of each.")
_TYPE_TIP = (
    "List: the values one by one.\n"
    "Step: from, to (included) and the step between values.\n"
    "Linear: from, to and the number of evenly spaced points.\n"
    "Logarithmic: from, to and the number of points, evenly spaced on a log scale.")
#: Page of the field stack per type.
_LIST_PAGE, _RANGE_PAGE, _TEXT_PAGE = 0, 1, 2
_PREFIX = re.compile(r"^Parameter '.*?': ")
_INVALID_STYLE = f"border: 1px solid {theme.STATUS_FAIL};"


class ValueListEditor(QWidget):
    """A List parameter's values: one small field per value, wrapping, + and ✕."""

    changed = Signal()

    def __init__(self, values: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._flow = FlowLayout(self)
        self.fields: list[QLineEdit] = []
        self.add_button = QToolButton()
        self.add_button.setText("+")
        self.add_button.setToolTip("Add a value")
        self.add_button.clicked.connect(self._on_add)
        for text in values:
            self._append(text)
        self._flow.addWidget(self.add_button)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def values(self) -> list[str]:
        return [f.text() for f in self.fields]

    def add_value(self, text: str = "") -> QLineEdit:
        """Append a value field (before the + button) and report the change."""
        self._flow.removeWidget(self.add_button)
        edit = self._append(text)
        self._flow.addWidget(self.add_button)
        self.changed.emit()
        return edit

    def remove_value(self, index: int) -> None:
        edit = self.fields.pop(index)
        box = edit.parentWidget()
        self._flow.removeWidget(box)
        box.setParent(None)
        box.deleteLater()
        self.changed.emit()

    def _on_add(self) -> None:
        self.add_value().setFocus()

    def _append(self, text: str) -> QLineEdit:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        edit = QLineEdit(text)
        edit.setPlaceholderText("value")
        self._fit(edit)
        edit.textChanged.connect(lambda _t, e=edit: self._on_text(e))
        remove = QToolButton()
        remove.setText("✕")
        remove.setAutoRaise(True)
        remove.setToolTip("Remove this value")
        remove.clicked.connect(lambda _=False, e=edit: self.remove_value(self.fields.index(e)))
        row.addWidget(edit)
        row.addWidget(remove)
        self.fields.append(edit)
        self._flow.addWidget(box)
        return edit

    def _on_text(self, edit: QLineEdit) -> None:
        self._fit(edit)
        self.changed.emit()

    @staticmethod
    def _fit(edit: QLineEdit) -> None:
        """Size a field to its text, so short values stay small and none is cut."""
        edit.ensurePolished()  # the theme's stylesheet sets the font size
        metrics = edit.fontMetrics()
        text = edit.text() or edit.placeholderText()
        edit.setFixedWidth(max(56, metrics.horizontalAdvance(text) + 22))


class ParamRow:
    """One parameter's widgets; ``get()`` returns its YAML value.

    The widgets are laid out by the editor (one grid row each, so the columns
    line up): ``name_edit``, ``role_combo``, ``type_combo``, ``fields``,
    ``count_label`` and ``delete_button``.
    """

    def __init__(self, name: str, raw: Any,
                 on_change: Callable[[], None] | None = None) -> None:
        self._raw = raw
        self._loaded = _ye.param_form_from_yaml(raw)
        self._on_change = on_change
        form = self._loaded

        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("name")
        self.name_edit.setToolTip("Used in the testbench as {{ name }}.")

        self.role_combo = autoclose_combo(QComboBox())
        for label, role in ROLE_LABELS.items():
            self.role_combo.addItem(label, role)
        self.role_combo.setCurrentIndex(
            max(0, self.role_combo.findData(form.role)))
        self.role_combo.setToolTip(_ROLE_TIP)

        self.type_combo = autoclose_combo(QComboBox())
        kinds = list(_ye.PARAM_TYPES)
        if form.kind == _ye.PARAM_EXPRESSION:
            kinds.append(_ye.PARAM_EXPRESSION)
        self.type_combo.addItems(kinds)
        self.type_combo.setCurrentText(form.kind)
        self.type_combo.setToolTip(_TYPE_TIP)

        self.fields = QStackedWidget()
        self.value_list = ValueListEditor(form.values)
        self.fields.addWidget(self.value_list)
        self.fields.addWidget(self._build_range_page(form))
        self.text_edit = QLineEdit(form.text)
        self.text_edit.setToolTip(
            "A value none of the types can show, kept as written. Pick a type "
            "to replace it.")
        self.fields.addWidget(self.text_edit)

        self.count_label = QLabel()
        self.count_label.setObjectName("Muted")
        # Wraps instead of widening the editor: a long error message must not
        # push the window wider than the screen.
        self.count_label.setWordWrap(True)
        self.count_label.setMinimumWidth(150)
        self.count_label.setMaximumWidth(320)
        self.delete_button = QToolButton()
        self.delete_button.setText("✕")
        self.delete_button.setToolTip("Delete this parameter")

        self._show_type()
        self.name_edit.textChanged.connect(self._changed)
        self.role_combo.currentIndexChanged.connect(self._changed)
        self.type_combo.currentIndexChanged.connect(self._on_type)
        self.value_list.changed.connect(self._changed)
        for edit in (self.from_edit, self.to_edit, self.step_edit,
                     self.points_edit, self.text_edit):
            edit.textChanged.connect(self._changed)
        self.refresh()

    def _build_range_page(self, form: _ye.ParamForm) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        self.from_edit = QLineEdit(form.start)
        self.from_edit.setPlaceholderText("e.g. 1e-6")
        self.to_edit = QLineEdit(form.stop)
        self.to_edit.setPlaceholderText("e.g. 5e-6")
        self.step_edit = QLineEdit(form.step)
        self.step_edit.setPlaceholderText("e.g. 1e-6")
        self.points_edit = QLineEdit(form.points)
        self.points_edit.setPlaceholderText("e.g. 5")
        self.step_label = QLabel("Step")
        self.points_label = QLabel("Points")
        for label, edit in ((QLabel("From"), self.from_edit), (QLabel("To"), self.to_edit),
                            (self.step_label, self.step_edit),
                            (self.points_label, self.points_edit)):
            label.setObjectName("Muted")
            row.addWidget(label)
            row.addWidget(edit, stretch=1)
        return page

    # ── State ─────────────────────────────────────────────────────────────────

    def form(self) -> _ye.ParamForm:
        """What the row's fields show."""
        return _ye.ParamForm(
            role=self.role_combo.currentData() or ROLE_CONDITION,
            kind=self.type_combo.currentText(),
            values=self.value_list.values(),
            start=self.from_edit.text(),
            stop=self.to_edit.text(),
            step=self.step_edit.text(),
            points=self.points_edit.text(),
            text=self.text_edit.text(),
        )

    def get(self) -> Any:
        """The parameter's YAML value: the loaded one while the fields show it."""
        form = self.form()
        if form == self._loaded:
            raw = copy.deepcopy(self._raw)
            # Equal to the loaded mapping, but dumped inline like a new one.
            return FlowDict(raw) if isinstance(raw, dict) else raw
        return _ye.param_form_to_yaml(form)

    def name(self) -> str:
        return self.name_edit.text().strip()

    def expand(self) -> tuple[list[Any] | None, str]:
        """(values a run would sweep, "") or (None, the reason it cannot)."""
        try:
            values, _ = expand_parameter(self.name() or "parameter", self.get())
        except SchemaError as exc:
            return None, _PREFIX.sub("", str(exc))
        return values, ""

    # ── Reactions ─────────────────────────────────────────────────────────────

    def _on_type(self, *_a) -> None:
        self._show_type()
        self._changed()

    def _show_type(self) -> None:
        kind = self.type_combo.currentText()
        if kind == _ye.PARAM_LIST:
            self.fields.setCurrentIndex(_LIST_PAGE)
        elif kind == _ye.PARAM_EXPRESSION:
            self.fields.setCurrentIndex(_TEXT_PAGE)
        else:
            self.fields.setCurrentIndex(_RANGE_PAGE)
            stepped = kind == _ye.PARAM_STEP
            self.step_label.setVisible(stepped)
            self.step_edit.setVisible(stepped)
            self.points_label.setVisible(not stepped)
            self.points_edit.setVisible(not stepped)

    def _changed(self, *_a) -> None:
        self.refresh()
        if self._on_change is not None:
            self._on_change()

    def refresh(self) -> None:
        """Update the value preview and mark range fields that hold no number."""
        kind = self.type_combo.currentText()
        if kind in (_ye.PARAM_STEP, _ye.PARAM_LINEAR, _ye.PARAM_LOG):
            last = self.step_edit if kind == _ye.PARAM_STEP else self.points_edit
            for edit in (self.from_edit, self.to_edit, last):
                bad = isinstance(_ye.parse_field_value(edit.text()), str)
                edit.setStyleSheet(_INVALID_STYLE if bad else "")
        values, error = self.expand()
        if values is None:
            self.count_label.setText("⚠ " + error)
            self.count_label.setToolTip(error)
            self.count_label.setStyleSheet(f"color: {theme.STATUS_FAIL};")
            return
        self.count_label.setStyleSheet("")
        shown = [f"{v:.6g}" if isinstance(v, float) else str(v) for v in values]
        if not values:
            text = "no values"
        elif len(values) == 1:
            text = f"1 value: {shown[0]}"
        else:
            text = f"{len(values)} values: {shown[0]} … {shown[-1]}"
        self.count_label.setText(text)
        listed = ", ".join(shown[:40]) + (", …" if len(shown) > 40 else "")
        self.count_label.setToolTip(listed)
