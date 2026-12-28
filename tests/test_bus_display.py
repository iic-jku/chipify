# Copyright (c) 2026 Santiago Hofwimmer
"""Stacked waveform plots with buses: the lanes, every export, and the same
choice in the Plots tab, the dashboard, the Schematic tab's panel and reports.
"""
from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from chipify import buses, export_latex, overlay_data, plot_manager  # noqa: E402

SIGNALS = ["vin"] + [f"v(out{k})" for k in (3, 2, 1, 0)] + [f"v(x1.b{k})" for k in range(8)]
SHEET = """\
parameters:
  VDD: [1.2, 1.5]
tests:
  tb:
    gain: {min: 0}
    transient_signals: [vin, 'v(out3)', 'v(out2)', 'v(out1)', 'v(out0)', %s]
""" % ", ".join(f"'v(x1.b{k})'" for k in range(8))


def _waveforms(folder: Path, runs: int, points: int = 801) -> Path:
    """A ramp, a 4-bit code 0…15 of it, and an 8-bit comparator bank."""
    folder.mkdir(parents=True, exist_ok=True)
    t = np.linspace(0, 1e-3, points)
    ramp = t / t[-1]
    code = np.minimum((ramp * 16).astype(int), 15)
    for r in range(runs):
        vdd = (1.2, 1.5)[r % 2]
        cols = {"time": t, "vin": ramp * vdd}
        cols |= {f"v(out{k})": (code >> k & 1) * vdd for k in (3, 2, 1, 0)}
        cols |= {f"v(x1.b{k})": (ramp > (k + 1) / 9) * vdd for k in range(8)}
        pd.DataFrame(cols).to_csv(folder / f"run_{r:06d}__tb.csv", index=False)
    return folder


def _ids(n: int) -> list[str]:
    return [f"{r:06d}" for r in range(n)]


def _load(folder, n, names, settings=None, thresholds=None):
    return overlay_data.load_overlay(
        "transient", str(folder), _ids(n), buses.expand(names, SIGNALS),
        groups=buses.make_groups(names, SIGNALS, settings or {}, thresholds))


NAMES = ["vin", "out[3:0]", "x1.b[7:0]"]


def _draw(data, n, **kw):
    fig = Figure((9, 6), dpi=100)
    FigureCanvasAgg(fig)
    plot_manager.draw_waveform("transient", fig, fig.canvas, "-", _ids(n), [], data=data, **kw)
    fig.canvas.draw()
    return fig


# ── Lanes ─────────────────────────────────────────────────────────────────────

def test_lanes_follow_the_selection_with_the_digital_block_last(tmp_path):
    data = _load(_waveforms(tmp_path / "w", 2), 2, NAMES)
    assert [(ln.kind, ln.label) for ln in data.lanes] == [
        ("wave", "vin"), ("bus", "x1.b[7:0]"), ("digital", "")]
    assert data.lanes[-1].rows == ["out[3:0] hex  #0", "  #1"]
    boxes = [t.text for t in data.texts]
    assert boxes == [f"{v:X}" for v in range(16)] * 2
    assert sum(c.pane == "x1.b[7:0]" for c in data.curves) == 16


def test_rows_up_to_eight_runs_then_staircases_of_every_run(tmp_path):
    folder = _waveforms(tmp_path / "w", 9)
    assert [ln.kind for ln in _load(folder, 8, ["out[3:0]"]).lanes] == ["digital"]
    data = _load(folder, 9, ["out[3:0]"])
    assert [ln.kind for ln in data.lanes] == ["value"] and not data.texts
    assert len(data.curves) == 9
    for c in data.curves:
        assert sorted(set(c.y)) == list(range(16))
    signed = _load(folder, 9, ["out[3:0]"], {"out": buses.BusSettings("signed")})
    assert min(signed.curves[0].y) == -8 and max(signed.curves[0].y) == 7


def test_formats_bits_logic_and_threshold(tmp_path):
    folder = _waveforms(tmp_path / "w", 1)
    bits = _load(folder, 1, ["out[3:0]"], {"out": buses.BusSettings("bits")})
    assert [ln.label for ln in bits.lanes] == [f"v(out{k})" for k in (3, 2, 1, 0)]
    logic = _load(folder, 1, ["out[3:0]", "vin"], {
        "out": buses.BusSettings("logic"), "vin": buses.BusSettings("logic")})
    assert logic.lanes[0].rows == [f"v(out{k})" for k in (3, 2, 1, 0)] + ["vin"]
    # Above every level: all zeros.
    zero = _load(folder, 1, ["out[3:0]"], thresholds={"out": {"000000": 5.0}})
    assert [t.text for t in zero.texts] == ["0"]


def test_an_overlay_has_no_lanes_and_the_same_curves_as_the_csv(tmp_path):
    folder = _waveforms(tmp_path / "w", 2)
    data = overlay_data.load_overlay("transient", str(folder), _ids(2), SIGNALS)
    assert not data.stacked and data.panes == ("",)
    assert [(c.run_id, c.signal) for c in data.curves] == [
        (r, s) for r in _ids(2) for s in SIGNALS]
    frame = pd.read_csv(folder / "run_000001__tb.csv")
    for c in data.curves[len(SIGNALS):]:
        np.testing.assert_allclose(c.y, frame[c.signal], rtol=1e-14)


# ── The figure ────────────────────────────────────────────────────────────────

def test_figure_lanes_share_the_axis_and_texts_follow_the_zoom(tmp_path):
    data = _load(_waveforms(tmp_path / "w", 3), 3, NAMES)
    fig = _draw(data, 3)
    lanes = [ax for ax in fig.axes if ax.lines]
    assert len(lanes) == 3
    digital = lanes[-1]

    texts, = [a for a in digital.get_children() if hasattr(a, "shown")]
    assert len(texts.shown) == 48
    lanes[0].set_xlim(0.2, 0.3)                             # codes 3 and 4 of 16
    fig.canvas.draw()
    assert digital.get_xlim() == pytest.approx((0.2, 0.3))
    assert sorted(texts.shown) == ["3"] * 3 + ["4"] * 3


def test_hover_reads_the_value_of_a_box(tmp_path):
    data = _load(_waveforms(tmp_path / "w", 2), 2, ["out[3:0]"])
    fig = Figure((9, 4))
    FigureCanvasAgg(fig)
    painter = plot_manager.OverlayPainter(fig, data)
    painter.setup()
    painter.add(len(data.curves))
    painter.finish()
    (ax, pick), = painter.pick.items()
    x = 10.5 / 16 * 1e-3 * data.x_scale
    hit = pick(x, 1.5)                                      # the upper row: run 0
    assert hit is not None
    line = hit[0]
    assert painter.line_map[line] == ("000000", "out[3:0]")
    assert painter.value_text[line](x) == "0xA"


@pytest.mark.parametrize("n", [1, 8, 9])
def test_grouping_colours_runs_and_every_format_is_written(tmp_path, n):
    data = _load(_waveforms(tmp_path / "w", n), n, NAMES)
    groups = {r: (1.2, 1.5)[i % 2] for i, r in enumerate(_ids(n))}
    fig = _draw(data, n, group_map=groups, group_label="VDD")
    for ext in ("png", "svg"):
        fig.savefig(tmp_path / f"p.{ext}")
        assert (tmp_path / f"p.{ext}").stat().st_size > 5000
    texts = [t.get_text() for ax in fig.axes if ax.get_legend()
             for t in ax.get_legend().get_texts()]
    assert "VDD=1.2" in texts and ("VDD=1.5" in texts) == (n > 1)


# ── TeX ───────────────────────────────────────────────────────────────────────

def _tex(tmp_path, data, n, name, **kw) -> tuple[str, list[dict]]:
    export_latex.generate_transient_latex_export(
        str(tmp_path), name, "", _ids(n), [], data=data, **kw)
    text = next(tmp_path.glob(f"{name}*.tex")).read_text(encoding="utf-8")
    with next(tmp_path.glob(f"{name}*.csv")).open(encoding="utf-8") as fh:
        return text, list(csv.DictReader(fh))


def test_tex_has_the_lanes_and_values_of_the_figure(tmp_path):
    data = _load(_waveforms(tmp_path / "w", 2), 2, NAMES)
    text, rows = _tex(tmp_path, data, 2, "stack")
    assert text.count("\\nextgroupplot") == 3 and "groupplots" in text
    assert text.count("\\addplot") == len(data.curves)
    assert re.findall(r"\\node\[font=\\tiny\].*?\{(\w)\};", text).count("A") == 2
    assert text.count("\\node") == 32                      # every box has its text
    assert rows and not any(set("[]{},") & set(name) for name in rows[0])


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex not installed")
def test_stacked_tex_compiles(tmp_path):
    body = []
    for n in (2, 9):
        data = _load(_waveforms(tmp_path / f"w{n}", n, 101), n, NAMES)
        _tex(tmp_path, data, n, f"stack{n}", group_map=dict.fromkeys(_ids(n), "a_b"),
             group_label="c_d")
        body.append(f"\\input{{{next(tmp_path.glob(f'stack{n}*.tex')).name}}}")
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\usepackage{pgfplots,xcolor}\\pgfplotsset{compat=1.16}"
        "\\usepgfplotslibrary{groupplots}\\begin{document}" + "\n".join(body)
        + "\\end{document}", encoding="utf-8")
    done = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "main.tex"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-2000:]


# ── Reports ───────────────────────────────────────────────────────────────────

def _results(folder: Path, n: int) -> pd.DataFrame:
    df = pd.DataFrame({"run_id": _ids(n), "VDD": [(1.2, 1.5)[r % 2] for r in range(n)],
                       "gain": [1.0] * n, "gain_pass": [True] * n,
                       "tb_overall_pass": [True] * n, "tb__error": ["None"] * n,
                       "global_pass": [True] * n, "sim_error": ["None"] * n})
    df.attrs["analysis_dirs"] = {"transient": str(folder)}
    return df


def _sheet(tmp_path: Path, more: str = "") -> Path:
    path = tmp_path / "d.yaml"
    path.write_text(SHEET + more, encoding="utf-8")
    return path


def test_a_stacked_report_plot_with_a_bus_by_name(tmp_path):
    from chipify import report_service, util
    stim = util.Stimuli(str(_sheet(tmp_path, """\
buses:
  out: {format: unsigned, threshold: VDD/2}
reports:
  formats: [png, svg, latex]
  plots:
    - {type: transient, signals: [vin, 'out[3:0]'], layout: stacked}
""")))
    result = report_service.generate_reports(
        _results(_waveforms(tmp_path / "w", 2), 2), stim, "d.yaml", tmp_path)
    assert not result.warnings
    assert {f.suffix for f in result.files} >= {".png", ".svg", ".tex"}
    tex = next(f for f in result.files if f.suffix == ".tex").read_text(encoding="utf-8")
    assert "{15};" in tex and tex.count("\\nextgroupplot") == 2


def test_a_threshold_that_cannot_be_computed_is_a_message():
    from types import SimpleNamespace

    from chipify.uikit.services import transient_loader as tl
    stim = SimpleNamespace(tests=[], buses={"out": buses.BusSettings(threshold="VDDX/2")})
    df = pd.DataFrame({"run_id": ["000000"], "VDD": [1.2]})
    got = tl.waveform_selection(stim, df, "dc", ["out[3:0]"], ["000000"], True, SIGNALS)
    assert "VDDX/2" in got["error"]
    stim.buses = {"out": buses.BusSettings(threshold="VDD/2")}
    got = tl.waveform_selection(stim, df, "dc", ["out[3:0]"], ["000000"], True, SIGNALS)
    assert not got["error"] and got["groups"][0].thresholds == (("000000", 0.6),)


# ── The windows ───────────────────────────────────────────────────────────────

@pytest.fixture()
def window(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from chipify import app_config, settings, util
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)
    for name in ("IN_DIR", "OUT_DIR", "TB_DIR"):
        monkeypatch.setattr(settings, name, str(tmp_path))
    from chipify.gui_qt.main_window import MainWindow
    path = _sheet(tmp_path)
    win = MainWindow()
    win.set_active_datasheet("d.yaml")
    win.show_results(_results(_waveforms(tmp_path / "w", 3), 3), util.Stimuli(str(path)))
    yield win
    win.close()
    app.processEvents()


def _top(tab, name):
    return next(i for i in tab._signal_items() if i.text(0) == name)


def test_the_list_shows_buses_and_keeps_the_selection(window):
    tab = window.plots_tab
    assert tab.selected_signals() == NAMES                  # everything, once
    assert [_top(tab, "out[3:0]").child(k).text(0) for k in range(4)] == [
        f"v(out{k})" for k in (3, 2, 1, 0)]
    # An overlay draws the bits in the datasheet's order, as without buses.
    assert list(tab._current_request().signals) == SIGNALS
    assert tab._current_request().groups == ()

    tab.signal_list.clearSelection()
    _top(tab, "v(out2)").setSelected(True)
    _top(tab, "out[3:0]").setExpanded(True)
    tab._refresh_signal_list()
    assert tab.selected_signals() == ["v(out2)"] and _top(tab, "out[3:0]").isExpanded()
    _top(tab, "out[3:0]").setSelected(True)
    assert tab.selected_signals() == ["out[3:0]"]           # stands for its bits
    tab.btn_select_all.click()
    assert tab.selected_signals() == NAMES


def test_layout_belongs_to_the_views_that_can_be_stacked(window):
    tab = window.plots_tab
    for label, on in (("Transient", True), ("DC Sweep", True), ("Bode", False),
                      ("Noise", False), ("Spectrum", False)):
        tab.kind_combo.setCurrentText(label)
        tab._on_kind_change()
        assert tab.layout_combo.isVisibleTo(tab) == on
        tab.layout_combo.setCurrentIndex(1)
        assert not on or tab.layout_combo.currentData() == "stacked"
        if not on:
            assert tab._current_request().groups == ()


def _menu(tab, name) -> dict:
    return {a.text(): a for a in tab._build_signal_menu(_top(tab, name)).actions() if a.text()}


def test_the_menu_writes_the_datasheet_and_every_view_follows(window, tmp_path):
    from chipify.gui_qt.multiplot_window import PlotCell
    tab = window.plots_tab
    menu = _menu(tab, "out[3:0]")
    assert menu["Automatic"].isChecked()
    menu["Binary"].trigger()
    assert tab.layout_combo.currentData() == "stacked"
    assert "buses:" in (tmp_path / "d.yaml").read_text(encoding="utf-8")
    assert window.app_state.current_stim.buses["out"].format == "binary"
    tab._redraw()
    assert tab.wait_idle()
    request = tab._current_request()
    assert [t.text for t in tab._plot.data_for(request).texts][:2] == ["0000", "0001"]

    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        cell.apply_config({"mode": "Plots", "tran_run_mode": "All Valid", "layout": "stacked"})
        df, stim = window.app_state.current_df, window.app_state.current_stim
        cell.redraw(df, stim, [], [])
        tab.mode_combo.setCurrentText("All Valid")
        assert cell._waveform_request(stim) == tab._current_request()
        assert cell.get_config()["layout"] == "stacked"
        assert not cell.window_combo.isVisibleTo(cell) and cell.layout_combo.isVisibleTo(cell)
        assert cell.tran_signal_combo.findText("out[3:0]") >= 0
        cell.wait_idle()
    finally:
        cell.deleteLater()

    # Back to the default: nothing is left in the file.
    _menu(tab, "out[3:0]")["Automatic"].trigger()
    assert "buses:" not in (tmp_path / "d.yaml").read_text(encoding="utf-8")
    _menu(tab, "out[3:0]")["Reverse bit order"].trigger()
    assert window.app_state.current_stim.buses["out"].reverse


def test_a_single_signal_is_analog_or_logic(window):
    tab = window.plots_tab
    menu = _menu(tab, "vin")
    assert [t for t in menu if not t.startswith("Threshold")] == ["Analog", "Logic"]
    menu["Logic"].trigger()
    assert window.app_state.current_stim.buses["vin"].format == "logic"


def test_the_threshold_is_checked_before_it_is_stored(window, monkeypatch):
    from chipify.gui_qt.tabs import plots_tab
    tab, said = window.plots_tab, []
    monkeypatch.setattr(plots_tab.QMessageBox, "warning", lambda *a: said.append(a[2]))
    for text, ok in (("nope/2", False), ("VDD/2", True), ("0.4", True), ("", True)):
        monkeypatch.setattr(plots_tab.QInputDialog, "getText",
                            lambda *a, t=text, **k: (t, True))
        said.clear()
        before = dict(window.app_state.current_stim.buses)
        next(a for t, a in _menu(tab, "out[3:0]").items() if t.startswith("Threshold")).trigger()
        after = window.app_state.current_stim.buses
        if ok:
            assert not said and (after["out"].threshold if text else "out" not in after) == (
                text if text else True)
        else:
            assert said and after == before


def test_another_datasheet_or_a_running_simulation_is_refused(window, tmp_path, monkeypatch):
    from chipify.gui_qt import main_window
    said = []
    monkeypatch.setattr(main_window.QMessageBox, "information", lambda *a: said.append(a[2]))
    tab = window.plots_tab
    (tmp_path / "other.yaml").write_text(SHEET, encoding="utf-8")
    files = [(tmp_path / n).read_text(encoding="utf-8") for n in ("d.yaml", "other.yaml")]
    window.editor_tab.current_yaml_path = str(tmp_path / "other.yaml")
    _menu(tab, "out[3:0]")["Binary"].trigger()
    assert "d.yaml" in said[0] and tab.layout_combo.currentData() == "overlay"
    window.editor_tab.current_yaml_path = str(tmp_path / "d.yaml")
    window.app_state.simulation_active = True
    _menu(tab, "out[3:0]")["Binary"].trigger()
    assert len(said) == 2 and window.app_state.simulation_active
    window.app_state.simulation_active = False
    assert files == [(tmp_path / n).read_text(encoding="utf-8")
                     for n in ("d.yaml", "other.yaml")]


def test_dashboard_cells_with_the_layout_choice_still_fit(window):
    from chipify.gui_qt.multiplot_window import PlotCell
    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        cell.mode_combo.setCurrentText("Plots")
        cell._apply_mode_visibility()
        width = cell.minimumSizeHint().width()
        cell.kind_combo.setCurrentText("Spectrum")
        cell._apply_mode_visibility()
        assert width <= cell.minimumSizeHint().width()
    finally:
        cell.deleteLater()
