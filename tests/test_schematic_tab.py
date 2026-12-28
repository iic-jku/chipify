# Copyright (c) 2026 Santiago Hofwimmer
"""The Schematic tab (offscreen): when it runs xschem, what it shows.

The service is stubbed, so no xschem runs. Tests that draw a picture need
QtSvg, which some PySide6 builds lack (an MSYS2 build fails with "DLL load
failed"); they skip there and run in CI, which installs the pip wheels.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QByteArray, QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame, QGraphicsRectItem  # noqa: E402

from chipify.engines import xschem  # noqa: E402
from chipify.engines.xschem import NetShape, SchematicNode  # noqa: E402
from chipify.gui_qt.tabs import schematic_tab as st  # noqa: E402
from chipify.gui_qt.widgets.helpers import wait_until  # noqa: E402
from chipify.uikit.services import schematic_preview as svc  # noqa: E402

_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">'
        b'<style type="text/css">.l4{stroke: #88dd00;}</style>'
        b'<rect x="0" y="0" width="1000" height="700"/>'
        b'<path class="l4" d="M10 10L900 600"/></svg>')


def _needs_qtsvg() -> None:
    if isinstance(st.svg_classes(), str):
        pytest.skip("QtSvg cannot be loaded in this PySide6")


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def window(qt_app, monkeypatch):
    from chipify import app_config
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    yield win
    win.close()


@pytest.fixture()
def calls(monkeypatch):
    """Record every xschem job the tab starts (render, tree)."""
    seen: list[tuple] = []

    def _render(sch, *, dark, should_stop=None):
        seen.append(("render", Path(sch), dark))
        return svc.Picture(_SVG)

    def _tree(sch, *, refresh=False, should_stop=None):
        seen.append(("tree", Path(sch), refresh))
        child = SchematicNode("x1", "amp", Path("/p/amp.sch"), "x1",
                              [SchematicNode("x7", "inv", Path("/p/inv.sch"), "x1.x7")])
        return svc.Hierarchy(SchematicNode(sch.stem, sch.stem, sch, "", [child]),
                             ("x9 (foo) in tb_a.sch",))
    monkeypatch.setattr(svc, "render_svg", _render)
    monkeypatch.setattr(svc, "hierarchy", _tree)
    monkeypatch.setattr(svc, "xschem_available", lambda: True)
    return seen


def _with_benches(monkeypatch, window, tmp_path, tests: dict) -> Path:
    from chipify import settings
    monkeypatch.setattr(settings, "TB_DIR", tmp_path)
    for name in tests:
        (tmp_path / f"{name}.sch").write_text("v {}\n", encoding="utf-8")
    doc = {"tests": tests}
    monkeypatch.setattr(window.editor_tab, "current_document", lambda: doc)
    return tmp_path


def test_tab_sits_after_the_editor(window) -> None:
    titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert titles[:2] == ["Datasheet Editor", "Schematic"]
    assert window.tabs.widget(1) is window.schematic_tab


def test_a_hidden_tab_never_starts_xschem(window, calls, monkeypatch, tmp_path) -> None:
    """Every load runs xschem: not while the window is built, nor on a
    datasheet or theme change while another tab is shown."""
    _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})
    tab = window.schematic_tab
    tab.on_datasheet_changed()
    tab.set_dark(not tab.dark)
    assert calls == []


def test_a_testbench_is_listed_before_it_is_saved(window, monkeypatch, tmp_path) -> None:
    from chipify import settings
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))
    (tmp_path / "d.yaml").write_text(
        "parameters:\n  temp: [27]\ntests:\n  tb_a:\n    gain: {min: 1}\n", encoding="utf-8")
    window.set_active_datasheet("d.yaml")
    window.editor_tab._action_add_test()
    names = [b.name for b in window.schematic_tab._read_benches()]
    assert names == ["tb_a", "new_testbench"]


def test_imported_netlist_and_missing_tools_show_a_message(
    window, calls, monkeypatch, tmp_path,
) -> None:
    from chipify import settings
    monkeypatch.setattr(settings, "TB_DIR", tmp_path)
    tab = window.schematic_tab
    monkeypatch.setattr(window.editor_tab, "current_document",
                        lambda: {"tests": {"tb_net": {"source": "netlist"}}})
    tab.reload()
    assert tab.stack.currentWidget() is tab.message
    assert "imported netlist" in tab.message.text()

    _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})
    monkeypatch.setattr(st, "svg_classes", lambda: (object, object))
    monkeypatch.setattr(svc, "xschem_available", lambda: False)
    tab.reload()
    assert tab.message.text() == st.XSCHEM_MISSING
    assert not tab.btn_open.isEnabled()

    monkeypatch.setattr(st, "svg_classes", lambda: "no QtSvg here")
    monkeypatch.setattr(svc, "xschem_available", lambda: True)
    tab.reload()
    assert tab.message.text() == "no QtSvg here"
    assert calls == []

    monkeypatch.setattr(window.editor_tab, "current_document", lambda: {})
    tab.reload()
    assert tab.message.text() == st.NO_TESTBENCHES


def test_picture_tree_and_warning(window, calls, monkeypatch, tmp_path) -> None:
    _needs_qtsvg()
    tb = _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}, "tb_b": {}})
    tab = window.schematic_tab
    tab.reload()
    assert wait_until(lambda: tab.view.item is not None and tab.tree.topLevelItemCount() == 1)
    assert calls[:2] == [("render", tb / "tb_a.sch", tab.dark),
                         ("tree", tb / "tb_a.sch", False)]
    assert tab.stack.currentWidget() is tab.view
    top = tab.tree.topLevelItem(0)
    assert top.text(0) == "tb_a" and top.child(0).text(0) == "x1 · amp"
    assert top.child(0).child(0).text(0) == "x7 · inv"
    assert "x9 (foo) in tb_a.sch" in tab.warning_label.text()

    tab.tree.setCurrentItem(top.child(0).child(0))       # a sub-schematic
    assert wait_until(lambda: calls[-1][:2] == ("render", Path("/p/inv.sch")))
    assert wait_until(lambda: tab.status_label.text().startswith("x1.x7"))

    tab.bench_combo.setCurrentText("tb_b")
    assert wait_until(lambda: ("tree", tb / "tb_b.sch", False) in calls)


def test_theme_refresh_and_open_in_xschem(window, calls, monkeypatch, tmp_path) -> None:
    _needs_qtsvg()
    tb = _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})
    tab = window.schematic_tab
    tab.reload()
    assert wait_until(lambda: tab.view.item is not None)
    monkeypatch.setattr(tab, "isVisible", lambda: True)
    tab.set_dark(not tab.dark)
    assert wait_until(lambda: calls[-1] == ("render", tb / "tb_a.sch", tab.dark))

    tab.btn_refresh.click()
    assert wait_until(lambda: ("tree", tb / "tb_a.sch", True) in calls)

    opened: list[Path] = []
    monkeypatch.setattr(st, "start_xschem", lambda sch: opened.append(sch) or True)
    assert tab.btn_open.isEnabled()
    tab.btn_open.click()
    assert opened == [tb / "tb_a.sch"]


#: Lines as xschem 3.4.8RC exports them on the preview's canvas: a wire, a bus
#: (its width inline) and a dashed line.
_LINES = """<svg xmlns="http://www.w3.org/2000/svg" width="40000" height="28000" version="1.1">
<style type="text/css">
.l0{
  fill: #000000;
  stroke: #000000;
  stroke-width: 0.24;
}
.l1{
  fill: #00ddff;
  stroke: #00ddff;
  stroke-linecap:round;
  stroke-linejoin:round;
  stroke-width: 0.24;
}
</style>
<rect class="l0" x="0" y="0" width="40000" height="28000"/>
<path class="l1" d="M4000 14000L36000 14000"/>
<path class="l1" style="stroke-width:0.96; " d="M4000 14800L36000 14800"/>
<path class="l1" stroke-dasharray="200.813,200.813" d="M4000 13200L36000 13200"/>
</svg>"""


@pytest.mark.parametrize("zoom", [1, 5])
def test_lines_are_visible_at_every_zoom(qt_app, zoom) -> None:
    """The raw export's lines are 0.24 of 40000 wide: nothing to see. Before
    Qt 6.10 a bus or a dashed line also needs its colour inline."""
    _needs_qtsvg()
    renderer_cls, item_cls = st.svg_classes()
    view = st.SvgView()
    view.setFrameShape(QFrame.NoFrame)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    view.resize(1000, 700)
    view.show()

    def _measure(svg: str) -> tuple[float, float, int]:
        view.show_svg(renderer_cls(QByteArray(svg.encode())), item_cls, True)
        view.zoom(zoom)
        view.centerOn(20000, 14000)
        image = view.grab().toImage()

        def _lit(x: int, y: int) -> float:
            return image.pixelColor(x, y).blue() / 255

        def _width(scene_y: int) -> float:
            y = view.mapFromScene(20000, scene_y).y()
            return sum(_lit(500, v) for v in range(y - 8, y + 9))
        y = view.mapFromScene(20000, 13200).y()
        dashed = [max(_lit(x, v) for v in range(y - 2, y + 3)) > 0.4
                  for x in range(200, 800)]
        gaps = sum(a and not b for a, b in zip(dashed, dashed[1:]))
        return _width(14000), _width(14800), gaps

    wire, bus, gaps = _measure(svc.screen_lines(_LINES))
    assert wire == pytest.approx(1.5, abs=0.3)
    assert bus == pytest.approx(3, abs=0.4)
    assert gaps > 30
    assert _measure(_LINES)[0] < 0.3


def _load_inv(window, calls, monkeypatch, tmp_path) -> Path:
    """Show the tab's sub-schematic x1.x7, zoomed in."""
    _needs_qtsvg()
    tb = _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})
    tab = window.schematic_tab
    monkeypatch.setattr(tab, "isVisible", lambda: True)
    tab.reload()
    assert wait_until(lambda: tab.tree.topLevelItemCount() == 1)
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0).child(0).child(0))
    assert wait_until(lambda: tab.status_label.text().startswith("x1.x7"))
    tab.view.zoom(3)
    return tb


def _settle(tab) -> None:
    assert wait_until(lambda: not (tab._svg_loader.busy or tab._tree_loader.busy
                                   or tab._check_loader.busy))


def test_reloads_keep_the_schematic_and_the_zoom(
    window, calls, monkeypatch, tmp_path,
) -> None:
    tb = _load_inv(window, calls, monkeypatch, tmp_path)
    tab = window.schematic_tab
    scale = tab.view.transform().m11()

    def _again(action) -> None:
        calls.clear()
        action()
        _settle(tab)
        assert [c[1] for c in calls if c[0] == "render"] == [Path("/p/inv.sch")]
        assert tab.tree.currentItem().text(0) == "x7 · inv"
        assert tab.status_label.text().startswith("x1.x7")
        assert tab.view.transform().m11() == pytest.approx(scale)
    _again(tab.btn_refresh.click)
    _again(lambda: tab.set_dark(not tab.dark))
    _again(tab.reload)                  # also how a theme change while hidden ends

    # x1 is gone: back to the top level, fitted.
    monkeypatch.setattr(svc, "hierarchy", lambda sch, **_k: svc.Hierarchy(
        SchematicNode(sch.stem, sch.stem, sch)))
    tab.btn_refresh.click()
    _settle(tab)
    assert calls[-1][:2] == ("render", tb / "tb_a.sch")
    assert tab.status_label.text().startswith("top level")
    assert tab.view.auto_fit and tab.warning_label.text() == ""


def test_an_entry_that_is_another_cell_now_is_drawn_again(
    window, calls, monkeypatch, tmp_path,
) -> None:
    _load_inv(window, calls, monkeypatch, tmp_path)
    tab = window.schematic_tab
    monkeypatch.setattr(svc, "hierarchy", lambda sch, **_k: svc.Hierarchy(
        SchematicNode(sch.stem, sch.stem, sch, "", [
            SchematicNode("x1", "amp", Path("/p/amp.sch"), "x1", [
                SchematicNode("x7", "nand", Path("/p/nand.sch"), "x1.x7")])])))
    tab.btn_refresh.click()
    _settle(tab)
    assert calls[-1][:2] == ("render", Path("/p/nand.sch"))
    assert tab.tree.currentItem().text(0) == "x7 · nand"


def test_returning_to_the_window_redraws_only_edited_files(
    window, calls, monkeypatch, tmp_path,
) -> None:
    _load_inv(window, calls, monkeypatch, tmp_path)
    tab = window.schematic_tab
    checks: list[Path] = []
    edited = [False]
    monkeypatch.setattr(svc, "changed", lambda sch: checks.append(sch) or edited[0])

    def _activate() -> None:
        calls.clear()
        QApplication.sendEvent(tab, QEvent(QEvent.WindowActivate))
        _settle(tab)
    _activate()
    assert len(checks) == 1 and calls == []
    edited[0] = True
    _activate()
    assert [c[0] for c in calls] == ["render", "tree"]
    assert calls[0][1] == Path("/p/inv.sch")

    checks.clear()
    monkeypatch.setattr(tab, "isVisible", lambda: False)
    _activate()
    monkeypatch.setattr(tab, "isVisible", lambda: True)
    monkeypatch.setattr(tab._tree_loader, "_busy", True)
    QApplication.sendEvent(tab, QEvent(QEvent.WindowActivate))
    assert checks == [] and not tab._check_loader.busy


def test_a_schematic_that_is_not_simulated_is_marked(
    window, calls, monkeypatch, tmp_path,
) -> None:
    _needs_qtsvg()
    _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})
    monkeypatch.setattr(svc, "hierarchy", lambda sch, **_k: svc.Hierarchy(
        SchematicNode(sch.stem, sch.stem, sch, "", [
            SchematicNode("ota", "ota", Path("/p/ota.sch"), simulated=False)])))
    tab = window.schematic_tab
    tab.reload()
    assert wait_until(lambda: tab.tree.topLevelItemCount() == 1)
    item = tab.tree.topLevelItem(0).child(0)
    assert item.text(0) == "ota (not simulated)" and item.font(0).italic()
    assert "extracted" in item.toolTip(0)
    tab.tree.setCurrentItem(item)
    assert wait_until(lambda: tab.status_label.text().startswith("not simulated"))
    tab.btn_refresh.click()
    _settle(tab)
    assert tab.tree.currentItem().text(0) == "ota (not simulated)"


def test_a_failed_export_shows_xschems_message(window, calls, monkeypatch, tmp_path) -> None:
    _needs_qtsvg()
    _with_benches(monkeypatch, window, tmp_path, {"tb_a": {}})

    def _fail(sch, *, dark, should_stop=None):
        raise RuntimeError("Xschem exported an empty picture of tb_a.sch")
    monkeypatch.setattr(svc, "render_svg", _fail)
    tab = window.schematic_tab
    tab.reload()
    assert wait_until(lambda: "empty picture" in tab.message.text())
    assert tab.stack.currentWidget() is tab.message


# ── Nets: highlight, capture, plot ───────────────────────────────────────────

class _Renderer:
    def __init__(self, _data) -> None:
        pass

    def isValid(self) -> bool:  # noqa: N802 — Qt API
        return True


class _Item(QGraphicsRectItem):
    """A picture without QtSvg, so these tests run where it is missing."""

    def __init__(self) -> None:
        super().__init__(0, 0, 40000, 28000)

    def setSharedRenderer(self, _renderer) -> None:  # noqa: N802 — Qt API
        pass


def _wire(net: str, y: float) -> NetShape:
    return NetShape("wire", tuple(net.split(",")), 4000, y, 36000, y)


_SHEETS = {
    "": [_wire("outp", 4000), _wire("x1.tail", 8000), _wire("GND", 12000),
         _wire("ghost", 16000), _wire("D[1],D[0]", 20000),
         NetShape("pin", ("outp",), 36000, 4000, 36000, 4000)],
    "x1": [_wire("OUTP", 14000), _wire("x1.tail", 24000)],
}
_NETS = xschem.NetlistNets("x1 outp GND amp\nR1 D[1] D[0] 1\n.subckt amp o g\nR1 o tail 1\n.ends\n")


@pytest.fixture()
def probe(window, monkeypatch, tmp_path):
    """The tab on a saved datasheet with one testbench, shown, nets loaded."""
    from chipify import settings
    monkeypatch.setattr(settings, "TB_DIR", tmp_path)
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))
    (tmp_path / "tb_a.sch").write_text("v {}\n", encoding="utf-8")
    (tmp_path / "d.yaml").write_text(
        "# kept until captured\nparameters:\n  temp: [27]\ntests:\n  tb_a:\n    gain: {min: 1}\n",
        encoding="utf-8")
    monkeypatch.setattr(st, "svg_classes", lambda: (_Renderer, _Item))
    monkeypatch.setattr(svc, "xschem_available", lambda: True)
    monkeypatch.setattr(svc, "render_svg",
                        lambda sch, **_k: svc.Picture(b"", (0.0, 0.0, 1.0, 1.0)))
    tab = window.schematic_tab
    tab.analyses = ("transient",)
    child = SchematicNode("x1", "amp", tmp_path / "amp.sch", "x1")
    unused = SchematicNode("amp_old", "amp_old", tmp_path / "old.sch", "", simulated=False)
    monkeypatch.setattr(svc, "hierarchy", lambda sch, **_k: svc.Hierarchy(
        SchematicNode(sch.stem, sch.stem, sch, "", [child, unused]), (), _NETS, tab.analyses))
    tab.jobs = []

    def _shapes(_bench, node, _area, **_k):
        tab.jobs.append(node.path)
        return _SHEETS[node.path]
    monkeypatch.setattr(svc, "net_shapes", _shapes)
    window.set_active_datasheet("d.yaml")
    window.resize(1200, 900)
    window.tabs.setCurrentWidget(tab)
    window.show()
    _nets_ready(tab)
    return tab


def _nets_ready(tab) -> None:
    assert wait_until(lambda: tab._hier is not None and not (
        tab._svg_loader.busy or tab._tree_loader.busy or tab._nets_loader.busy))


def _at(tab, y: float, x: float = 20000) -> QPoint:
    return tab.view.mapFromScene(x, y)


def _click(tab, y: float, x: float = 20000, modifiers=Qt.NoModifier) -> None:
    QTest.mouseClick(tab.view.viewport(), Qt.LeftButton, modifiers, _at(tab, y, x))


def _hover(tab, y: float) -> None:
    pos = QPointF(_at(tab, y))
    vp = tab.view.viewport()
    QApplication.sendEvent(vp, QMouseEvent(
        QEvent.MouseMove, pos, QPointF(vp.mapToGlobal(pos.toPoint())),
        Qt.NoButton, Qt.NoButton, Qt.NoModifier))


def _marked(tab, which: str) -> int:
    return sum(i.path().elementCount() // 2 for i in tab.view._marks[which])


def test_hover_highlights_the_whole_net_and_names_it(probe) -> None:
    _hover(probe, 4000)
    assert probe.net_label.text() == "v(outp): not captured"
    assert _marked(probe, "hover") == 2                     # the wire and the pin
    assert probe.view.viewport().cursor().shape() == Qt.PointingHandCursor
    _hover(probe, 12000)
    assert "always 0 V" in probe.net_label.text()
    _hover(probe, 16000)
    assert "nothing simulated connects" in probe.net_label.text()
    _hover(probe, 26000)
    assert _marked(probe, "hover") == 0 and probe.net_label.text() == ""
    assert not probe.btn_capture.isVisible()


def test_click_selects_and_a_drag_does_not(probe) -> None:
    vp = probe.view.viewport()
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, _at(probe, 4000))
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, _at(probe, 4000) + QPoint(60, 0))
    assert probe.selected_nets() == []
    _click(probe, 4000)
    assert probe.selected_nets() == ["outp"] and _marked(probe, "selected") == 2
    _click(probe, 8000, modifiers=Qt.ControlModifier)
    assert probe.selected_nets() == ["outp", "x1.tail"]
    _click(probe, 4000, modifiers=Qt.ControlModifier)
    assert probe.selected_nets() == ["x1.tail"]
    _click(probe, 26000)                                    # beside every net
    assert probe.selected_nets() == ["x1.tail"]
    QTest.keyClick(probe.view, Qt.Key_Escape)
    assert probe.selected_nets() == [] and _marked(probe, "selected") == 0


def test_double_click_fits_only_beside_a_net(probe) -> None:
    vp = probe.view.viewport()
    probe.view.zoom(1.01)
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, _at(probe, 4000))
    assert not probe.view.auto_fit
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, _at(probe, 26000))
    assert probe.view.auto_fit


def test_a_bus_asks_which_bit(probe) -> None:
    _click(probe, 20000)
    assert probe.selected_nets() == []
    actions = probe.bus_menu.actions()
    assert [a.text() for a in actions] == ["All 2 bits", "", "D[1]", "D[0]"]
    actions[3].trigger()
    probe.bus_menu.close()
    assert probe.selected_nets() == ["D[0]"] and _marked(probe, "selected") == 1


def test_a_whole_bus_is_captured_and_plotted_as_one(probe, window, tmp_path) -> None:
    builds = []
    build = window.editor_tab._build_form
    window.editor_tab._build_form = lambda: (builds.append(1), build())
    _click(probe, 20000)
    probe.bus_menu.actions()[0].trigger()
    probe.bus_menu.close()
    assert probe.selected_nets() == ["D[1]", "D[0]"]
    assert probe.net_label.text() == "D[1:0]: not captured"
    assert probe.btn_capture.text() == "Capture D[1:0]"
    window.editor_tab.set_signals("tb_a", "transient", ["D[0]"], True)
    probe._update_net_line()
    assert probe.net_label.text() == "D[1:0]: 1 of 2 bits captured"
    builds.clear()
    probe.btn_capture.click()
    tb = window.editor_tab.current_document()["tests"]["tb_a"]
    assert tb["transient_signals"] == ["v(D[0])", "v(D[1])"] and len(builds) == 1

    _load_run(window, tmp_path, "time,v(D[1]),v(D[0])", "a")
    probe._show_waveforms()
    panel = probe.panel
    assert panel.isVisible() and panel.layout_combo.currentData() == "stacked"
    assert [g.name for g in panel._request()[0].groups] == ["D[1:0]"]
    assert panel.plot.wait_idle()
    # The user's choice stays when the nets are plotted again.
    panel.layout_combo.setCurrentIndex(0)
    probe._show_waveforms()
    assert panel._request()[0].groups == () and panel.plot.wait_idle()

    probe.btn_capture.click()                               # stop capturing
    assert "transient_signals" not in window.editor_tab.current_document()["tests"]["tb_a"]
    _click(probe, 4000)
    assert probe.btn_capture.text() == "Capture v(outp)"


def test_a_selection_is_kept_on_another_sheet(probe) -> None:
    _click(probe, 4000)
    top = probe.tree.topLevelItem(0)
    probe.tree.setCurrentItem(top.child(0))
    _nets_ready(probe)
    assert probe.jobs == ["", "x1"]
    assert probe.selected_nets() == ["outp"] and _marked(probe, "selected") == 1
    probe.tree.setCurrentItem(top.child(1))                 # not simulated: no nets
    _nets_ready(probe)
    assert probe.jobs == ["", "x1"] and _marked(probe, "selected") == 0


def test_failed_nets_leave_the_picture(probe, monkeypatch) -> None:
    def _fail(*_a, **_k):
        raise RuntimeError("no resolved_net")
    monkeypatch.setattr(svc, "net_shapes", _fail)
    probe.btn_refresh.click()
    _nets_ready(probe)
    assert probe.stack.currentWidget() is probe.view and probe.view.item is not None
    assert "no resolved_net" in probe.net_label.text()


@pytest.mark.parametrize("raw", [False, True])
def test_capture_and_stop_in_both_views(probe, window, tmp_path, raw) -> None:
    editor = window.editor_tab
    if raw:
        editor.mode_combo.setCurrentText("Raw YAML")
        assert wait_until(lambda: editor.stack.currentIndex() == 1)
    before = (tmp_path / "d.yaml").read_text(encoding="utf-8")
    _click(probe, 8000)
    assert probe.btn_capture.text() == "Capture v(x1.tail)"
    probe.btn_capture.click()
    tb = editor.current_document()["tests"]["tb_a"]
    assert tb["transient_signals"] == ["v(x1.tail)"] and tb["gain"]
    assert probe.net_label.text() == (
        "v(x1.tail): captured (transient), the next run records it")
    # Unsaved like a typed edit; Run saves it.
    assert editor.has_unsaved_changes()
    assert (tmp_path / "d.yaml").read_text(encoding="utf-8") == before
    assert editor.autosave_for_run(editor.current_yaml_path)
    assert "v(x1.tail)" in (tmp_path / "d.yaml").read_text(encoding="utf-8")

    assert probe.btn_capture.text() == "Stop capturing v(x1.tail)"
    probe.btn_capture.click()
    assert "transient_signals" not in editor.current_document()["tests"]["tb_a"]


def test_capture_leaves_invalid_yaml_alone(probe, window, monkeypatch) -> None:
    from chipify.gui_qt.tabs import editor_tab
    said: list[str] = []
    monkeypatch.setattr(editor_tab.QMessageBox, "critical", lambda *a: said.append(a[2]))
    editor = window.editor_tab
    editor.mode_combo.setCurrentText("Raw YAML")
    assert wait_until(lambda: editor.stack.currentIndex() == 1)
    editor.raw_editor.setPlainText("tests: [")
    assert not editor.set_signals("tb_a", "transient", ["outp"], True)
    assert editor.raw_editor.toPlainText() == "tests: [" and said


def test_several_analyses_offer_a_menu_and_none_no_button(probe, window) -> None:
    probe.analyses = ("transient", "ac")
    probe.btn_refresh.click()
    _nets_ready(probe)
    _click(probe, 4000)
    probe.btn_capture.click()
    actions = probe.capture_menu.actions()
    assert [(a.text(), a.isChecked()) for a in actions] == [("Transient", False), ("AC", False)]
    actions[1].trigger()
    probe.capture_menu.close()
    assert window.editor_tab.current_document()["tests"]["tb_a"]["ac_signals"] == ["v(outp)"]
    assert probe.net_label.text().startswith("v(outp): captured (AC)")

    probe._set_captured(("outp",), "ac", False)
    probe.analyses = ()
    probe.btn_refresh.click()
    _nets_ready(probe)
    assert "no waveforms in this testbench" in probe.net_label.text()
    assert not probe.btn_capture.isVisible()


def test_a_captured_net_the_netlist_lost_can_be_removed(probe, window) -> None:
    window.editor_tab.set_signals("tb_a", "transient", ["ghost"], True)
    _click(probe, 16000)
    assert "nothing simulated connects" in probe.net_label.text()
    assert probe.btn_capture.text() == "Stop capturing v(ghost)"


def _load_run(window, tmp_path, columns: str, stamp: str) -> None:
    folder = tmp_path / "out" / "analysis_data" / "transient" / stamp
    folder.mkdir(parents=True)
    n = columns.count(",")
    for tb in ("tb_a", "tb_b"):
        for run in (1, 2):
            rows = "\n".join(",".join([f"{t}e-6"] + [str(run)] * n) for t in range(5))
            (folder / f"run_{run:06d}__{tb}.csv").write_text(
                f"{columns}\n{rows}\n", encoding="utf-8")
    df = pd.DataFrame({"run_id": [1, 2], "temp": [27, 85], "global_pass": [True, True]})
    df.attrs["analysis_dirs"] = {"transient": str(folder)}
    window.show_results(df, window.app_state.current_stim, switch_tab=False)


def _lines(panel) -> int:
    assert panel.plot.wait_idle()
    return sum(len(ax.lines) for ax in panel.canvas.figure.axes)


def test_a_recorded_net_is_plotted(probe, window, tmp_path) -> None:
    panel = probe.panel
    _load_run(window, tmp_path, "time,v(outp)", "a")
    _click(probe, 8000)                                     # not recorded
    assert panel.isHidden()
    _click(probe, 4000)
    assert panel.isVisible() and _lines(panel) == 2         # two runs, one testbench
    assert not panel.kind_combo.isVisible() and panel.btn_latex.isEnabled()
    picture, plot = probe.splitter.sizes()
    assert picture > plot > 200

    _click(probe, 8000, modifiers=Qt.ControlModifier)
    assert _lines(panel) == 2
    assert "did not record v(x1.tail)" in panel.note_label.text()
    _click(probe, 8000)
    assert _lines(panel) == 0 and not panel.btn_latex.isEnabled()

    # The next run records it: plotted without another click.
    _load_run(window, tmp_path, "time,v(outp),v(x1.tail)", "b")
    assert _lines(panel) == 2 and panel.btn_latex.isEnabled()
    panel.btn_close.click()
    assert panel.isHidden() and probe.selected_nets() == ["x1.tail"]


def test_a_run_that_finishes_behind_another_tab_is_plotted_on_return(
    probe, window, tmp_path,
) -> None:
    """A finished run switches to its results."""
    _load_run(window, tmp_path, "time,v(outp)", "a")
    _click(probe, 8000)
    window.tabs.setCurrentWidget(window.measurements_tab)
    _load_run(window, tmp_path, "time,v(outp),v(x1.tail)", "b")
    assert probe.panel.isHidden()
    window.tabs.setCurrentWidget(probe)
    assert _lines(probe.panel) == 2


def test_run_selection_grouping_and_export(probe, window, tmp_path, monkeypatch) -> None:
    from chipify.gui_qt.services import figure_export, latex_export
    panel = probe.panel
    _load_run(window, tmp_path, "time,v(outp),v(x1.tail)", "a")
    _click(probe, 4000)
    _click(probe, 8000, modifiers=Qt.ControlModifier)
    assert _lines(panel) == 4
    panel.mode_combo.setCurrentText("Custom IDs")
    panel.n_edit.setText("2")
    panel._on_mode()
    assert _lines(panel) == 2
    images, tex = [], []
    monkeypatch.setattr(figure_export, "export_figure", lambda *a: images.append(a[2]))
    monkeypatch.setattr(latex_export, "export_overlay_latex",
                        lambda *a, **k: tex.append((a, k)))
    panel.btn_export.click()
    panel.btn_latex.click()
    assert images == ["nets"]
    (args, kwargs), = tex
    assert args[3:5] == (["000002"], ["v(outp)", "v(x1.tail)"])
    # The curves on screen: read again, they would include the other testbench.
    assert [Path(f).name for _, f in kwargs["data"].files] == ["run_000002__tb_a.csv"]


def test_an_edited_schematic_is_mentioned(probe, window, tmp_path) -> None:
    from chipify.gui_qt.widgets import probe_panel
    _load_run(window, tmp_path, "time,v(outp)", "a")
    os.utime(tmp_path / "tb_a.sch", (1, 1))
    _click(probe, 4000)
    assert wait_until(lambda: not probe.panel._age.busy)
    assert probe.panel.note_label.text() == ""
    later = time.time() + 60
    os.utime(tmp_path / "tb_a.sch", (later, later))
    probe.panel.redraw()
    assert wait_until(lambda: not probe.panel._age.busy)
    assert probe.panel.note_label.text() == probe_panel.NEWER


def test_another_testbench_clears_the_selection(probe, window, tmp_path) -> None:
    _load_run(window, tmp_path, "time,v(outp)", "a")
    _click(probe, 4000)
    assert probe.panel.isVisible()
    window.editor_tab._action_add_test()
    probe.reload()
    probe.bench_combo.setCurrentIndex(1)
    assert probe.selected_nets() == [] and probe.panel.isHidden()
    assert probe.net_label.text() == ""


def test_pointing_does_not_work_out_the_selected_bus_again(probe, monkeypatch) -> None:
    _click(probe, 20000)
    probe.bus_menu.actions()[0].trigger()
    probe.bus_menu.close()
    asked: list[str] = []
    state = probe._net_state
    monkeypatch.setattr(probe, "_net_state",
                        lambda net, doc=None: (asked.append(net), state(net, doc))[1])
    _hover(probe, 8000)
    assert probe.net_label.text().startswith("v(x1.tail)") and asked == ["x1.tail"]
    assert probe.btn_capture.text() == "Capture D[1:0]"
