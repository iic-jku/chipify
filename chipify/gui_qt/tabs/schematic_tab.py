# Copyright (c) 2026 Santiago Hofwimmer
"""
schematic_tab.py – The Schematic tab: the datasheet's testbenches as xschem
draws them, with a tree of the schematics below each one.

The picture is xschem's own SVG export (``xschem print svg``), drawn by QtSvg;
the tree comes from the ``** sch_path:`` lines of a SPICE netlist, so every
sub-schematic can be shown although one export holds one schematic. Both run
xschem, on the worker of :mod:`chipify.gui_qt.services.schematic_loader`.

Two rules shape this tab:

* **It loads only when shown.** Every load starts xschem. The plot tabs also
  draw in a window that was never shown; doing that here would run xschem while
  the main window is being built, at startup.
  The tab rereads the testbenches on every show; a datasheet or theme change
  reloads it when visible and marks it stale otherwise. On show, and when the
  window becomes active again (the user comes back from xschem), it redraws if
  a file of the tree changed; the check runs on the worker, as stats are slow
  on a mounted project folder.
* **QtSvg is optional.** It ships in PySide6-Essentials, but some builds lack
  Qt's SVG library (an MSYS2 PySide6 fails with "DLL load failed"), so it is
  imported here, guarded, and the tab says so instead of breaking the GUI.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, QProcess, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chipify import settings
from chipify.engines.xschem import SchematicNode
from chipify.gui_qt import theme
from chipify.gui_qt.services.schematic_loader import SchematicLoader
from chipify.gui_qt.widgets.helpers import autoclose_combo, elide_horizontally
from chipify.uikit.services import schematic_preview as svc

log = logging.getLogger("chipify.gui_qt.tabs.schematic_tab")

XSCHEM_MISSING = (
    "xschem is not on PATH. The schematic preview runs xschem to draw the "
    "testbench; start chipify where xschem is installed, for example in the "
    "IIC-OSIC-TOOLS container."
)
NO_TESTBENCHES = "This datasheet has no testbenches."

_LEFT_WIDTH = 280
#: Zoom per wheel step of 120 (one notch): 1.0015 ** 120 ≈ 1.2.
_WHEEL_BASE = 1.0015


def _place(node: SchematicNode) -> tuple[str, Path | None]:
    """What finds *node* again in a reloaded tree: its instance path, or its
    schematic when it is not simulated and has none."""
    return node.path, None if node.simulated else node.sch


def _where(node: SchematicNode) -> str:
    return node.path or ("top level" if node.simulated else "not simulated")


def svg_classes() -> tuple[Any, Any] | str:
    """``(QSvgRenderer, QGraphicsSvgItem)``, or why QtSvg cannot be used."""
    try:
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtSvgWidgets import QGraphicsSvgItem
    except ImportError as exc:
        return (f"Qt's SVG module cannot be loaded in this PySide6 installation "
                f"({exc}). The PySide6-Essentials package from PyPI includes it.")
    return QSvgRenderer, QGraphicsSvgItem


def start_xschem(sch: Path) -> bool:
    """Open *sch* in xschem's own window, from the project root so symbols
    resolve as they do in the preview and in a run."""
    res = QProcess.startDetached("xschem", [str(sch)], str(settings.PROJECT_ROOT))
    return bool(res[0] if isinstance(res, tuple) else res)


class SvgView(QGraphicsView):
    """A zoomable, pannable view of one SVG picture.

    It fits the picture on load and on resize until the user zooms; Fit or a
    double click fits it again.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing
                            | QPainter.SmoothPixmapTransform)
        self._item: Any = None
        self._renderer: Any = None
        self.auto_fit = True

    @property
    def item(self) -> Any:
        return self._item

    def show_svg(self, renderer: Any, item_cls: Any, dark: bool,
                 keep_view: bool = False) -> None:
        """Show a picture, fitted unless *keep_view* and the user has zoomed."""
        scene = self.scene()
        scene.clear()
        # The renderer must outlive the item, which only borrows it.
        self._renderer = renderer
        item = item_cls()
        item.setSharedRenderer(renderer)
        scene.addItem(item)
        scene.setSceneRect(item.boundingRect())
        self._item = item
        self.setBackgroundBrush(QColor("#000000" if dark else "#ffffff"))
        if self.auto_fit or not keep_view:
            self.fit()

    def clear(self) -> None:
        self.scene().clear()
        self._item = None
        self._renderer = None

    def fit(self) -> None:
        self.auto_fit = True
        if self._item is not None:
            self.fitInView(self._item, Qt.KeepAspectRatio)

    def zoom(self, factor: float) -> None:
        self.auto_fit = False
        self.scale(factor, factor)

    def wheelEvent(self, event) -> None:  # noqa: N802 — Qt API
        dy = event.angleDelta().y()
        if dy and self._item is not None:
            self.zoom(_WHEEL_BASE ** dy)
            event.accept()
        else:
            super().wheelEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 — Qt API
        self.fit()
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().resizeEvent(event)
        if self.auto_fit and self._item is not None:
            self.fitInView(self._item, Qt.KeepAspectRatio)


class SchematicTab(QWidget):
    """Testbench selector and hierarchy tree on the left, the picture right."""

    def __init__(self, window, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._window = window
        self._dark = not theme.is_light(
            getattr(window, "theme_name", theme.DEFAULT_THEME))
        #: True until loaded, and whenever a change arrived while hidden.
        self._stale = True
        self._benches: list[svc.BenchSchematic] = []
        #: The tree's nodes and their items; an item stores its index here.
        self._nodes: list[SchematicNode] = []
        self._items: list[QTreeWidgetItem] = []
        #: The testbench schematic that is loaded or loading.
        self._loaded: Path | None = None
        #: The schematic the picture shows or is loading.
        self._shown: SchematicNode | None = None
        #: The schematic the view holds a picture of.
        self._pictured: Path | None = None
        self._svg_loader = SchematicLoader(self)
        self._svg_loader.loaded.connect(self._on_svg_loaded)
        self._svg_loader.failed.connect(self._on_svg_failed)
        self._tree_loader = SchematicLoader(self)
        self._tree_loader.loaded.connect(self._on_tree_loaded)
        self._tree_loader.failed.connect(self._on_tree_failed)
        self._check_loader = SchematicLoader(self)
        self._check_loader.loaded.connect(self._on_checked)
        self._build_ui()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        left = QFrame()
        left.setFixedWidth(_LEFT_WIDTH)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self._section("TESTBENCH"))
        self.bench_combo = QComboBox()
        autoclose_combo(self.bench_combo)
        self.bench_combo.currentIndexChanged.connect(self._on_bench_changed)
        lv.addWidget(self.bench_combo)
        lv.addSpacing(6)
        lv.addWidget(self._section("HIERARCHY"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setToolTip("Every schematic below the testbench; select one "
                             "to show it.")
        self.tree.currentItemChanged.connect(self._on_tree_item)
        lv.addWidget(self.tree, stretch=1)
        btns = QHBoxLayout()
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.setToolTip(
            "Draw again and rebuild the tree. Edited schematics and their "
            "symbols are redrawn by themselves; this is for changes to the "
            "xschemrc or a library.")
        self.btn_refresh.clicked.connect(lambda: self.reload(refresh=True))
        btns.addWidget(self.btn_refresh)
        self.btn_open = QPushButton("Open in xschem")
        self.btn_open.setToolTip("Open the shown schematic in xschem, from the "
                                 "project root.")
        self.btn_open.clicked.connect(self._open_in_xschem)
        btns.addWidget(self.btn_open)
        lv.addLayout(btns)
        root.addWidget(left)

        right = QVBoxLayout()
        self.warning_label = QLabel("")
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet(f"color: {theme.STATUS_ERROR};")
        self.warning_label.hide()
        right.addWidget(self.warning_label)
        self.stack = QStackedWidget()
        self.view = SvgView()
        self.message = QLabel("")
        self.message.setObjectName("Muted")
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.message)
        right.addWidget(self.stack, stretch=1)
        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        elide_horizontally(self.status_label)
        bottom.addWidget(self.status_label, stretch=1)
        self.btn_fit = QPushButton("Fit")
        self.btn_fit.setToolTip("Fit the picture into the view (or double-click "
                                "it). Wheel zooms, dragging pans.")
        self.btn_fit.clicked.connect(self.view.fit)
        bottom.addWidget(self.btn_fit)
        right.addLayout(bottom)
        root.addLayout(right, stretch=1)
        self._update_buttons()

    @staticmethod
    def _section(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Section")
        return lbl

    # ── When to load ──────────────────────────────────────────────────────────

    def showEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().showEvent(event)
        if self._stale:
            self.reload()
        else:
            self._refresh_benches_only()

    def event(self, event) -> bool:  # noqa: D102 — Qt API
        if event.type() == QEvent.WindowActivate:
            self._check_files()
        return super().event(event)

    def _check_files(self) -> None:
        """Redraw if a shown file was edited, e.g. in xschem meanwhile."""
        if self._loaded is None or not self.isVisible() or self._tree_loader.busy:
            return
        sch = self._loaded
        self._check_loader.request(sch, lambda _stop: svc.changed(sch))

    def _on_checked(self, sch: object, changed: object) -> None:
        # Hidden meanwhile: the next show checks again.
        if changed and sch == self._loaded and self.isVisible():
            self._load_bench()

    def on_datasheet_changed(self) -> None:
        """The main window loaded another datasheet."""
        if self.isVisible():
            self.reload()
        else:
            self._stale = True

    def set_dark(self, dark: bool) -> None:
        """The theme changed; *dark* picks xschem's dark or light colours."""
        if dark == self._dark:
            return
        self._dark = dark
        if not self.isVisible():
            self._stale = True
        elif self._shown is not None:
            self._request_svg(self._shown)

    @property
    def dark(self) -> bool:
        return self._dark

    # ── Loading ───────────────────────────────────────────────────────────────

    def _read_benches(self) -> list[svc.BenchSchematic]:
        return svc.testbench_schematics(self._window.editor_tab.current_document())

    def _fill_combo(self, benches: list[svc.BenchSchematic]) -> bool:
        """Show *benches*; True when the selected testbench changed."""
        before = self.current_bench()
        self._benches = benches
        prev = self.bench_combo.currentText()
        names = [b.name for b in benches]
        self.bench_combo.blockSignals(True)
        self.bench_combo.clear()
        self.bench_combo.addItems(names)
        if prev in names:
            self.bench_combo.setCurrentIndex(names.index(prev))
        self.bench_combo.blockSignals(False)
        return before != self.current_bench()

    def _refresh_benches_only(self) -> None:
        """Pick up testbenches edited in the Datasheet Editor since the last
        show; reload only if the selected one or one of its files changed."""
        if self._fill_combo(self._read_benches()):
            self._load_bench()
        else:
            self._check_files()

    def reload(self, refresh: bool = False) -> None:
        """Reread the testbenches and draw the selected one.

        *refresh* also rebuilds its tree instead of taking it from the cache.
        """
        self._stale = False
        self._fill_combo(self._read_benches())
        self._load_bench(refresh=refresh)

    def current_bench(self) -> svc.BenchSchematic | None:
        idx = self.bench_combo.currentIndex()
        return self._benches[idx] if 0 <= idx < len(self._benches) else None

    def _on_bench_changed(self, _index: int) -> None:
        self._load_bench()

    def _load_bench(self, refresh: bool = False) -> None:
        """Draw the selected testbench and load its tree. The testbench that is
        already loaded keeps its place: the schematic shown, the zoom, the tree
        (until the new one arrives)."""
        for loader in (self._svg_loader, self._tree_loader, self._check_loader):
            loader.cancel()
        bench = self.current_bench()
        problem = self._why_nothing(bench)
        sch = bench.sch if bench is not None and not problem else None
        keep = self._shown if sch is not None and sch == self._loaded else None
        self._loaded = sch
        if keep is None:
            self._clear_tree()
            self._shown = None
            self._set_warning("")
        if sch is None:
            self._show_message(problem)
        else:
            # The picture first: the tree's netlist can take a second.
            self._request_svg(keep or SchematicNode(sch.stem, sch.stem, sch))
            self._tree_loader.request(
                sch, lambda stop: svc.hierarchy(sch, refresh=refresh, should_stop=stop))
        self._update_buttons()

    @staticmethod
    def _why_nothing(bench: svc.BenchSchematic | None) -> str:
        """Why *bench* cannot be drawn; empty when it can."""
        if bench is None:
            return NO_TESTBENCHES
        if bench.sch is None:
            return bench.note
        svg = svg_classes()
        if isinstance(svg, str):
            return svg
        return "" if svc.xschem_available() else XSCHEM_MISSING

    def _request_svg(self, node: SchematicNode) -> None:
        self._shown = node
        sch, dark = node.sch, self._dark
        self.status_label.setText(f"Drawing {sch.name} …")
        self._svg_loader.request(
            (node, dark),
            lambda stop: svc.render_svg(sch, dark=dark, should_stop=stop))
        self._update_buttons()

    def _on_svg_loaded(self, tag: object, data: object) -> None:
        node, dark = tag  # type: ignore[misc]
        svg = svg_classes()
        if isinstance(svg, str):
            self._show_message(svg)
            return
        renderer_cls, item_cls = svg
        renderer = renderer_cls(QByteArray(bytes(data)))  # type: ignore[arg-type]
        if not renderer.isValid():
            self._show_message(f"Qt could not read xschem's picture of {node.sch}.")
            return
        self.view.show_svg(renderer, item_cls, dark,
                           keep_view=node.sch == self._pictured)
        self._pictured = node.sch
        self.stack.setCurrentWidget(self.view)
        self.status_label.setText(f"{_where(node)} · {node.sch}")
        self.status_label.setToolTip(str(node.sch))

    def _on_svg_failed(self, tag: object, message: str) -> None:
        self._show_message(message)

    def _clear_tree(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self.tree.blockSignals(False)
        self._nodes, self._items = [], []

    def _on_tree_loaded(self, _tag: object, hier: object) -> None:
        assert isinstance(hier, svc.Hierarchy) and self._shown is not None
        expanded = {_place(n) for n, item in zip(self._nodes, self._items)
                    if item.isExpanded()}
        self._clear_tree()
        self.tree.blockSignals(True)
        self._add_node(None, hier.root)
        places = [_place(n) for n in self._nodes]
        here = _place(self._shown)
        idx = places.index(here) if here in places else 0
        for place, item in zip(places, self._items):
            item.setExpanded(place in expanded)
        self._items[0].setExpanded(True)
        parent = self._items[idx].parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.setCurrentItem(self._items[idx])
        self.tree.blockSignals(False)
        node = self._nodes[idx]
        # The entry is gone (back to the top level), or it is another cell now.
        if places[idx] != here or (idx and node.sch != self._shown.sch):
            self._request_svg(node)
        self._set_warning("" if not hier.missing else (
            f"xschem cannot find the symbol of {', '.join(hier.missing)}. A run "
            f"of this testbench with ngspice, or with VACASK through ng2vc, stops "
            f"with this error; VACASK's direct xschem netlist leaves the instance "
            f"out without one. Symbols resolve against the project root "
            f"({settings.PROJECT_ROOT})."))

    def _on_tree_failed(self, _tag: object, message: str) -> None:
        self._clear_tree()
        self._set_warning(f"No hierarchy: {message}")

    def _add_node(self, parent: QTreeWidgetItem | None, node: SchematicNode) -> None:
        # The root and a schematic nothing uses have no instance to name.
        label = node.cell if node.instance == node.cell else f"{node.instance} · {node.cell}"
        tip = f"{_where(node)}\n{node.sch}"
        if not node.simulated:
            label += " (not simulated)"
            tip += ("\nNo instance in the testbench's netlist uses this schematic, "
                    "for example because\nan extracted (PEX) netlist replaces it.")
        item = QTreeWidgetItem([label])
        if not node.simulated:
            font = item.font(0)
            font.setItalic(True)
            item.setFont(0, font)
        item.setData(0, Qt.UserRole, len(self._nodes))
        item.setToolTip(0, tip)
        self._nodes.append(node)
        self._items.append(item)
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        for child in node.children:
            self._add_node(item, child)

    def _on_tree_item(self, current: QTreeWidgetItem | None, _previous) -> None:
        if current is None:
            return
        idx = current.data(0, Qt.UserRole)
        if isinstance(idx, int) and 0 <= idx < len(self._nodes):
            self._request_svg(self._nodes[idx])

    # ── Actions and state ─────────────────────────────────────────────────────

    def _open_in_xschem(self) -> None:
        if self._shown is None:
            return
        sch = self._shown.sch
        if not start_xschem(sch):
            self.status_label.setText(f"Could not start xschem for {sch}.")

    def _show_message(self, text: str) -> None:
        self.view.clear()
        self._pictured = None
        self.message.setText(text)
        self.stack.setCurrentWidget(self.message)
        self.status_label.setText("")

    def _set_warning(self, text: str) -> None:
        self.warning_label.setText(text)
        self.warning_label.setVisible(bool(text))

    def _update_buttons(self) -> None:
        bench = self.current_bench()
        has_sch = bench is not None and bench.sch is not None
        self.btn_refresh.setEnabled(bench is not None)
        self.btn_open.setEnabled(has_sch and svc.xschem_available())
        self.btn_fit.setEnabled(has_sch)
