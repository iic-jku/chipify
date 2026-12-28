# Copyright (c) 2026 Santiago Hofwimmer
"""
schematic_tab.py – The Schematic tab: the datasheet's testbenches as xschem
draws them, with a tree of the schematics below each one.

The picture is xschem's own SVG export (``xschem print svg``), drawn by QtSvg;
the tree comes from the ``** sch_path:`` lines of a SPICE netlist, so every
sub-schematic can be shown although one export holds one schematic. Both run
xschem, on the worker of :mod:`chipify.gui_qt.services.schematic_loader`.

A click on a wire selects its net. The nets of a sheet are a third xschem job,
after the picture and the tree, which they need; until it is done, and when it
fails, the picture is only a picture. A selected net can be captured in the
datasheet, and one the loaded run recorded is plotted in the
:class:`~chipify.gui_qt.widgets.probe_panel.ProbePanel` below.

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

from PySide6.QtCore import QByteArray, QEvent, QPoint, QPointF, QProcess, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chipify import app_config, settings
from chipify.buses import find_buses
from chipify.engines.xschem import Area, NetShape, SchematicNode
from chipify.gui_qt import theme
from chipify.gui_qt.services.schematic_loader import SchematicLoader
from chipify.gui_qt.widgets.helpers import autoclose_combo, elide_horizontally
from chipify.gui_qt.widgets.probe_panel import ProbePanel
from chipify.uikit.services import net_probe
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
#: How far from a wire or pin the mouse still picks it, in screen pixels.
_PICK_PX = 6
#: Seen on xschem's black and its white background. The hovered net is fainter.
_NET_COLOUR = "#ff8c1a"
_KIND_TEXT = {"transient": "transient", "dc": "DC sweep", "ac": "AC"}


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
    double click fits it again. With :meth:`set_nets` it also highlights the net
    under the mouse and reports clicks on nets; the picture's coordinates are
    the scene's.
    """

    #: The :class:`NetShape` under the mouse, None when it leaves the net.
    net_hovered = Signal(object)
    #: ``(NetShape or None, screen position, Ctrl held)``
    net_clicked = Signal(object, QPoint, bool)
    escaped = Signal()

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
        self.setMouseTracking(True)
        self._nets: list[NetShape] = []
        self._hovered: NetShape | None = None
        self._selected: tuple[str, ...] = ()
        self._press: QPoint | None = None
        #: The highlights in the scene; ``scene.clear()`` deletes them.
        self._marks: dict[str, list[QGraphicsPathItem]] = {"hover": [], "selected": []}

    @property
    def item(self) -> Any:
        return self._item

    def show_svg(self, renderer: Any, item_cls: Any, dark: bool,
                 keep_view: bool = False) -> None:
        """Show a picture, fitted unless *keep_view* and the user has zoomed."""
        scene = self.scene()
        self._clear_scene()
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

    def _clear_scene(self) -> None:
        self._nets = []
        self._marks = {"hover": [], "selected": []}
        self.scene().clear()
        self._set_hovered(None)

    # ── Nets ──────────────────────────────────────────────────────────────────

    def set_nets(self, shapes: list[NetShape]) -> None:
        """The nets of the picture shown, in its coordinates."""
        self._nets = shapes
        self._mark("selected", self._selected)

    def select_nets(self, nets: tuple[str, ...]) -> None:
        """Highlight *nets*, on this picture and every one shown after it."""
        self._selected = nets
        self._mark("selected", nets)

    def net_at(self, pos: QPoint) -> NetShape | None:
        """The net at *pos* in the viewport."""
        if not self._nets:
            return None
        p = self.mapToScene(pos)
        return net_probe.net_at(self._nets, p.x(), p.y(),
                                _PICK_PX / (self.transform().m11() or 1.0))

    def _mark(self, which: str, nets: tuple[str, ...]) -> None:
        for item in self._marks[which]:
            self.scene().removeItem(item)
        self._marks[which] = []
        shapes = net_probe.shapes_of(self._nets, nets) if nets else []
        for kind, width in (("wire", 5), ("pin", 9)):
            path = QPainterPath()
            for s in shapes:
                if s.kind == kind:
                    path.moveTo(s.x1, s.y1)
                    # A pin is a dot: a line too short to see, with round ends.
                    path.lineTo(QPointF(s.x2 + (kind == "pin"), s.y2))
            if path.isEmpty():
                continue
            colour = QColor(_NET_COLOUR)
            colour.setAlpha(110 if which == "hover" else 190)
            pen = QPen(colour, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            pen.setCosmetic(True)               # the same width at every zoom
            item = QGraphicsPathItem(path)
            item.setPen(pen)
            item.setZValue(1)
            self.scene().addItem(item)
            self._marks[which].append(item)

    def _set_hovered(self, shape: NetShape | None) -> None:
        nets = shape.nets if shape else None
        if nets == (self._hovered.nets if self._hovered else None):
            return
        self._hovered = shape
        self._mark("hover", nets or ())
        self.viewport().setCursor(Qt.PointingHandCursor if shape else Qt.OpenHandCursor)
        self.net_hovered.emit(shape)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().mouseMoveEvent(event)
        if event.buttons() == Qt.NoButton:
            self._set_hovered(self.net_at(event.position().toPoint()))

    def mousePressEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._press = (event.position().toPoint() if event.button() == Qt.LeftButton
                       else None)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().mouseReleaseEvent(event)
        press, self._press = self._press, None
        pos = event.position().toPoint()
        if (press is None or event.button() != Qt.LeftButton
                or (pos - press).manhattanLength() >= QApplication.startDragDistance()):
            return                              # a drag, which pans
        shape = self.net_at(pos)
        if shape is not None:
            self.viewport().setCursor(Qt.PointingHandCursor)
        self.net_clicked.emit(shape, event.globalPosition().toPoint(),
                              bool(event.modifiers() & Qt.ControlModifier))

    def leaveEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._set_hovered(None)
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt API
        if event.key() == Qt.Key_Escape:
            self.escaped.emit()
        else:
            super().keyPressEvent(event)

    # ── Picture and zoom ──────────────────────────────────────────────────────

    def clear(self) -> None:
        self._clear_scene()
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
        # On a net it is two clicks; the first has selected it.
        self._press = None
        if self.net_at(event.position().toPoint()) is None:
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
        #: That picture's schematic and area, None without a picture.
        self._picture: tuple[SchematicNode, Area | None] | None = None
        #: The loaded testbench's tree and nets, None until they are loaded.
        self._hier: svc.Hierarchy | None = None
        #: The selected nets, the last one clicked at the end.
        self._selected: list[str] = []
        #: The bits of the bus picked last as a whole, else empty.
        self._bus: tuple[str, ...] = ()
        self._svg_loader = SchematicLoader(self)
        self._svg_loader.loaded.connect(self._on_svg_loaded)
        self._svg_loader.failed.connect(self._on_svg_failed)
        self._tree_loader = SchematicLoader(self)
        self._tree_loader.loaded.connect(self._on_tree_loaded)
        self._tree_loader.failed.connect(self._on_tree_failed)
        self._check_loader = SchematicLoader(self)
        self._check_loader.loaded.connect(self._on_checked)
        self._nets_loader = SchematicLoader(self)
        self._nets_loader.loaded.connect(self._on_nets_loaded)
        self._nets_loader.failed.connect(self._on_nets_failed)
        self._nets_error = ""
        self._results_stale = False
        self._split = False
        self._build_ui()
        window.app_state.data_changed.connect(self._on_results)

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
        self.view.net_hovered.connect(self._on_net_hovered)
        self.view.net_clicked.connect(self._on_net_clicked)
        self.view.escaped.connect(self.clear_selection)
        self.panel = ProbePanel(self._window.app_state, self._window.plot_theme)
        self.panel.hide()
        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.stack)
        self.splitter.addWidget(self.panel)
        right.addWidget(self.splitter, stretch=1)
        nets = QHBoxLayout()
        self.net_label = QLabel("")
        self.net_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        elide_horizontally(self.net_label)
        nets.addWidget(self.net_label, stretch=1)
        self.btn_capture = QPushButton("")
        self.btn_capture.setToolTip(
            "Change the testbench's captured signals in the Datasheet Editor. "
            "The next run records them and saves the datasheet.")
        self.btn_capture.clicked.connect(self._on_capture)
        self.btn_capture.hide()
        nets.addWidget(self.btn_capture)
        right.addLayout(nets)
        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        elide_horizontally(self.status_label)
        bottom.addWidget(self.status_label, stretch=1)
        self.btn_fit = QPushButton("Fit")
        self.btn_fit.setToolTip("Fit the picture into the view (or double-click "
                                "it). Wheel zooms, dragging pans; a click on a "
                                "wire selects its net.")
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

    def showEvent(self, _event) -> None:  # noqa: N802 — Qt API
        # No super() call: next to an event() override, PySide6 6.7 hands this a
        # plain QEvent, which QWidget.showEvent (it does nothing) refuses with a
        # TypeError, and the first show would load nothing.
        if self._stale:
            self.reload()
        else:
            self._refresh_benches_only()
            if self._results_stale:
                self._show_waveforms()
            self._update_net_line()             # the datasheet may have changed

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
        for loader in (self._svg_loader, self._tree_loader, self._check_loader,
                       self._nets_loader):
            loader.cancel()
        self._hier, self._nets_error = None, ""
        bench = self.current_bench()
        problem = self._why_nothing(bench)
        sch = bench.sch if bench is not None and not problem else None
        keep = self._shown if sch is not None and sch == self._loaded else None
        self._loaded = sch
        if keep is None:
            self.clear_selection()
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
        self._nets_loader.cancel()
        sch, dark = node.sch, self._dark
        self.status_label.setText(f"Drawing {sch.name} …")
        self._svg_loader.request(
            (node, dark),
            lambda stop: svc.render_svg(sch, dark=dark, should_stop=stop))
        self._update_buttons()

    def _on_svg_loaded(self, tag: object, picture: object) -> None:
        node, dark = tag  # type: ignore[misc]
        assert isinstance(picture, svc.Picture)
        svg = svg_classes()
        if isinstance(svg, str):
            self._show_message(svg)
            return
        renderer_cls, item_cls = svg
        renderer = renderer_cls(QByteArray(picture.svg))
        if not renderer.isValid():
            self._show_message(f"Qt could not read xschem's picture of {node.sch}.")
            return
        self.view.show_svg(renderer, item_cls, dark,
                           keep_view=node.sch == self._pictured)
        self._pictured = node.sch
        self._picture = node, picture.area
        self.stack.setCurrentWidget(self.view)
        self.status_label.setText(f"{_where(node)} · {node.sch}")
        self.status_label.setToolTip(str(node.sch))
        self._request_nets()

    def _on_svg_failed(self, tag: object, message: str) -> None:
        self._show_message(message)

    def _clear_tree(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self.tree.blockSignals(False)
        self._nodes, self._items = [], []

    def _on_tree_loaded(self, _tag: object, hier: object) -> None:
        assert isinstance(hier, svc.Hierarchy) and self._shown is not None
        self._hier = hier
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
        self._request_nets()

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

    # ── Nets ──────────────────────────────────────────────────────────────────

    def _request_nets(self) -> None:
        """Load the nets of the picture shown, once picture and tree are there."""
        self._nets_error = ""
        if self._hier is not None and not self._svg_loader.busy and self._picture:
            (node, area), bench = self._picture, self._loaded
            if bench is not None and area is not None and node.simulated:
                self._nets_loader.request(node, lambda stop: svc.net_shapes(
                    bench, node, area, should_stop=stop))
        self._update_net_line()

    def _on_nets_loaded(self, _tag: object, shapes: object) -> None:
        self.view.set_nets(shapes)  # type: ignore[arg-type]
        self._update_net_line()

    def _on_nets_failed(self, _tag: object, message: str) -> None:
        self._nets_error = f"The nets of this sheet cannot be picked: {message}"
        self._update_net_line()

    def _on_net_hovered(self, shape: NetShape | None) -> None:
        self._update_net_line(shape)

    def _on_net_clicked(self, shape: NetShape | None, pos: QPoint, add: bool) -> None:
        if shape is None:
            return
        if len(shape.nets) == 1:
            self.select_net(shape.nets[0], add)
            return
        menu = QMenu(self)                      # a bus: which bit?
        menu.setAttribute(Qt.WA_DeleteOnClose)
        known = self._hier.nets if self._hier is not None else None
        bits = tuple(n for n in dict.fromkeys(shape.nets) if not net_probe.is_ground(n)
                     and (known is None or known.has(n)))
        if len(bits) > 1:
            menu.addAction(f"All {len(bits)} bits").triggered.connect(
                lambda _checked=False: self.select_bus(bits, add))
            menu.addSeparator()
        for net in shape.nets:
            menu.addAction(net).triggered.connect(
                lambda _checked=False, n=net: self.select_net(n, add))
        self.bus_menu = menu
        menu.popup(pos)

    def selected_nets(self) -> list[str]:
        return list(self._selected)

    def select_net(self, net: str, add: bool = False) -> None:
        """Select *net*; *add* keeps the others and takes a selected one out."""
        self._bus = ()
        # One net can be written with two cases on two sheets.
        others = [n for n in self._selected if n.lower() != net.lower()]
        if not add:
            self._selected = [net]
        elif len(others) < len(self._selected):
            self._selected = others
        else:
            self._selected = [*others, net]
        self._on_selected()

    def select_bus(self, bits: tuple[str, ...], add: bool = False) -> None:
        """Select every net of a bus, to capture and plot them as one."""
        taken = {n.lower() for n in bits}
        others = [n for n in self._selected if n.lower() not in taken] if add else []
        self._bus = bits
        self._selected = [*others, *bits]
        self.panel.stack()
        self._on_selected()

    def _on_selected(self) -> None:
        self.view.select_nets(tuple(self._selected))
        self._show_waveforms()
        self._update_net_line()

    def clear_selection(self) -> None:
        self._selected = []
        self._bus = ()
        self.view.select_nets(())
        self.panel.plot.cancel()
        self.panel.hide()
        self._update_net_line()

    def _net_state(self, net: str, doc: dict | None = None,
                   ) -> tuple[str, tuple[str, ...], dict[str, str]]:
        """``(what can be said about net, analyses that can record it, the
        datasheet's names for it per analysis)``. *doc* is the editor's document
        when the caller has it already."""
        bench, hier = self.current_bench(), self._hier
        if net_probe.is_ground(net):
            return "ground, always 0 V", (), {}
        if bench is None or hier is None:
            return "", (), {}
        if doc is None:
            doc = self._window.editor_tab.current_document()
        names = net_probe.captured(doc, bench.name, net)
        simulated = hier.nets is None or hier.nets.has(net)
        if names:
            text = f"captured ({', '.join(_KIND_TEXT[k] for k in names)})"
            if not simulated:
                # Left in the datasheet, it costs a run its waveforms.
                return f"{text}, but nothing simulated connects to it", tuple(names), names
            if set(names) - set(self.panel.recorded(bench.name, net, names)):
                text += ", the next run records it"
        elif not simulated:
            return "nothing simulated connects to it", (), {}
        else:
            text = "not captured"
        kinds = net_probe.bench_analyses(
            doc, bench.name,
            str(app_config.load_config().get("simulator_engine") or "ngspice"),
            hier.ngspice_analyses, hier.vacask_analyses)
        return (text, kinds, names) if kinds else (
            "no waveforms in this testbench: it runs no transient, DC sweep or AC analysis",
            (), {})

    def _bus_state(self) -> tuple[str, tuple[str, ...], dict[str, str]]:
        """:meth:`_net_state` of all bits of the picked bus: a kind counts as
        captured when every bit is."""
        doc = self._window.editor_tab.current_document()
        states = [self._net_state(n, doc) for n in self._bus]
        kinds = tuple(k for k in net_probe.KIND_KEYS if any(k in s[1] for s in states))
        names = {k: "" for k in kinds if all(k in s[2] for s in states)}
        captured = sum(1 for s in states if s[2])
        texts = {s[0] for s in states}
        text = (texts.pop() if len(texts) == 1
                else f"{captured} of {len(states)} bits captured")
        return text, kinds, names

    def _target(self) -> tuple[str, tuple[str, ...]]:
        """What *Capture* acts on: its name and nets, the bus or the last net."""
        if self._bus:
            found = find_buses(self._bus)
            name = (found[0].name if len(found) == 1 and len(found[0].bits) == len(self._bus)
                    else f"{len(self._bus)} bits")
            return name, self._bus
        if not self._selected:
            return "", ()
        return net_probe.signal_name(self._selected[-1]), (self._selected[-1],)

    def _target_state(self) -> tuple[str, tuple[str, ...], dict[str, str]]:
        if self._bus:
            return self._bus_state()
        return self._net_state(self._selected[-1]) if self._selected else ("", (), {})

    def _update_net_line(self, hovered: NetShape | None = None) -> None:
        """The net under the mouse, else the selected one, with its button."""
        name, nets = self._target()
        if hovered is not None and hovered.nets != nets:
            shown = ", ".join(hovered.nets)
            if len(hovered.nets) == 1:
                shown = f"{net_probe.signal_name(shown)}: {self._net_state(shown)[0]}"
            self.net_label.setText(shown.rstrip(": "))
            self.net_label.setToolTip(self.net_label.text())
            # The button belongs to the selection, which costs 5 ms per bit.
            return
        text, kinds, names = self._target_state()
        if nets:
            self.net_label.setText(f"{name}: {text}".rstrip(": "))
        else:
            self.net_label.setText(self._nets_error)
        self.net_label.setToolTip(self.net_label.text())
        self.btn_capture.setVisible(bool(kinds))
        if nets and kinds:
            several = len(kinds) > 1
            verb = "Stop capturing" if names and not several else "Capture"
            self.btn_capture.setText(f"{verb} {name}{' …' if several else ''}")

    def _on_capture(self) -> None:
        if not self._selected:
            return
        nets = self._target()[1]
        _, kinds, names = self._target_state()
        if len(kinds) == 1:
            self._set_captured(nets, kinds[0], kinds[0] not in names)
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        for kind in kinds:
            text = _KIND_TEXT[kind]
            action = QAction(text[0].upper() + text[1:], menu, checkable=True,
                             checked=kind in names)
            # PySide passes no argument to a lambda with defaults.
            action.triggered.connect(lambda _on=False, k=kind, a=action:
                                     self._set_captured(nets, k, a.isChecked()))
            menu.addAction(action)
        self.capture_menu = menu
        menu.popup(self.btn_capture.mapToGlobal(QPoint(0, self.btn_capture.height())))

    def _set_captured(self, nets: tuple[str, ...], kind: str, on: bool) -> None:
        bench = self.current_bench()
        if bench is not None:
            self._window.editor_tab.set_signals(bench.name, kind, nets, on)
            self._update_net_line()

    # ── Waveforms ─────────────────────────────────────────────────────────────

    def _on_results(self, **_kw) -> None:
        """Another run was loaded or finished, or the theme changed."""
        if self.isVisible():
            self._show_waveforms()
            self._update_net_line()
        else:
            self._results_stale = True

    def _show_waveforms(self) -> None:
        """Plot the selected nets. The panel opens for the first one the loaded
        run recorded, and then also says why another has no curve."""
        self._results_stale = False
        bench = self.current_bench()
        if bench is None or not self._selected:
            self.panel.hide()
            return
        doc = self._window.editor_tab.current_document()
        nets = [(n, net_probe.captured(doc, bench.name, n)) for n in self._selected]
        if self.panel.isHidden() and not any(
                self.panel.recorded(bench.name, n, names) for n, names in nets):
            return
        if self.panel.isHidden():
            self.panel.show()
            if not self._split:
                # The canvas would take most of the height; afterwards the
                # splitter keeps what the user set.
                self._split = True
                height = self.splitter.height()
                self.splitter.setSizes([height * 11 // 20, height * 9 // 20])
        self.panel.show_nets(
            bench.name, nets,
            svc.tree_schematics(self._hier.root) if self._hier is not None else [])

    # ── Actions and state ─────────────────────────────────────────────────────

    def _open_in_xschem(self) -> None:
        if self._shown is None:
            return
        sch = self._shown.sch
        if not start_xschem(sch):
            self.status_label.setText(f"Could not start xschem for {sch}.")

    def _show_message(self, text: str) -> None:
        self.view.clear()
        self._pictured = self._picture = None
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
