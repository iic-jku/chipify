# Copyright (c) 2026 Santiago Hofwimmer
"""The Schematic tab (offscreen): when it runs xschem, what it shows.

The service is stubbed, so no xschem runs. Tests that draw a picture need
QtSvg, which some PySide6 builds lack (an MSYS2 build fails with "DLL load
failed"); they skip there and run in CI, which installs the pip wheels.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QByteArray, QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame  # noqa: E402

from chipify.engines.xschem import SchematicNode  # noqa: E402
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
        return _SVG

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
