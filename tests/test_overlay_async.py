# Copyright (c) 2026 Santiago Hofwimmer
"""Waveform overlays load off the GUI thread and draw in batches.

Showing an overlay used to read every CSV and draw every curve inside one call
on the GUI thread (seconds for a large sweep, with the window frozen), and
every tab redrew on every data change, hidden or not. These tests pin the
replacement: the loader drops stale results and can be cancelled, a batched
draw gives the figure a one-pass draw gives, a grouping change does not read
the files again, and hidden views wait until they are shown.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from chipify import overlay_data  # noqa: E402
from chipify.gui_qt.widgets.helpers import wait_until  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


def _tran_dir(tmp_path, n=6, points=300):
    d = tmp_path / "analysis_data" / "transient" / "20261130_120000"
    d.mkdir(parents=True)
    t = np.linspace(0.0, 1e-6, points)
    for r in range(n):
        pd.DataFrame({"time": t, "v(out)": np.sin(2e7 * t + r) * (1 + r / 10),
                      "v(in)": np.cos(2e7 * t)}).to_csv(
            d / f"run_{r:06d}__tb.csv", index=False)
    return d


class _Val:
    def __init__(self, name):
        self.name, self.vmin, self.vmax, self.unit = name, 0.0, 10.0, ""


class _Test:
    def __init__(self):
        from chipify.analyses import TransientAnalysis
        self.name = "tb"
        self.value_lst = [_Val("gain")]
        self.analyses = [TransientAnalysis(["v(out)", "v(in)"])]
        self.measure = {}


class _Stim:
    def __init__(self):
        self.tests = [_Test()]
        self.params = {"temp": [-40, 27, 100]}
        self.transient_equations = []
        self.equations = []


def _results(adir, n=6):
    df = pd.DataFrame({
        "run_id": list(range(n)),
        "temp": [(-40, 27, 100)[i % 3] for i in range(n)],
        "gain": [5.0 + i for i in range(n)],
        "gain_pass": [i != 1 for i in range(n)],
        "global_pass": [i != 1 for i in range(n)],
        "sim_error": ["None"] * n,
    })
    df.attrs["analysis_dirs"] = {"transient": str(adir)}
    return df


@pytest.fixture()
def window(qt_app, tmp_path, monkeypatch):
    from chipify import app_config
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    yield win
    win.close()


@pytest.fixture()
def counted_loads(monkeypatch):
    """Count the overlay loads the worker runs."""
    calls = []
    real = overlay_data.load_overlay

    def _load(*a, **k):
        calls.append(a[0])
        return real(*a, **k)
    monkeypatch.setattr(overlay_data, "load_overlay", _load)
    return calls


# ── Loader ────────────────────────────────────────────────────────────────────

def test_a_newer_request_wins(qt_app, tmp_path):
    from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
    d = _tran_dir(tmp_path)
    loader = OverlayLoader()
    got = []
    loader.loaded.connect(lambda req, data: got.append((req, data)))
    first = OverlayRequest.build("transient", str(d), ["000000"], ["v(out)"])
    second = OverlayRequest.build("transient", str(d), ["000001", "000002"], ["v(out)"])
    loader.request(first)
    loader.request(second)
    assert wait_until(lambda: not loader.busy, 10000)
    wait_until(lambda: False, 100)              # let any late result arrive
    assert [req for req, _ in got] == [second]
    assert got[0][1].n_runs == 2


def test_a_cancelled_load_delivers_nothing(qt_app, tmp_path):
    from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
    d = _tran_dir(tmp_path)
    loader = OverlayLoader()
    got = []
    loader.loaded.connect(lambda *a: got.append(a))
    loader.request(OverlayRequest.build("transient", str(d), ["000000"], ["v(out)"]))
    loader.cancel()
    assert not loader.busy
    wait_until(lambda: False, 300)
    assert got == []


def test_a_failed_load_is_reported(qt_app, tmp_path):
    from chipify.gui_qt.services.overlay_loader import OverlayLoader, OverlayRequest
    d = _tran_dir(tmp_path)
    loader = OverlayLoader()
    failed = []
    loader.failed.connect(lambda req, msg: failed.append(msg))
    loader.request(OverlayRequest.build("spectrum", str(d), ["000000"], ["v(out)"],
                                        window="no_such_window"))
    assert wait_until(lambda: not loader.busy, 10000)
    assert failed and "no_such_window" in failed[0]


# ── Batched drawing ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("group", ["", "temp"])
def test_batched_draw_gives_the_one_pass_figure(qt_app, tmp_path, group):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure

    from chipify.gui_qt.services.overlay_draw import SlicedOverlayDraw
    from chipify.plot_manager import OverlayPainter, draw_waveform
    from chipify.uikit.services import transient_loader as tl

    d = _tran_dir(tmp_path, n=60)
    df = _results(d, 60)
    ids = tl.select_run_ids(df, "all_valid")
    kw = dict(pass_map=tl.run_pass_map(df), group_map=tl.run_group_map(df, group),
              group_label=group)
    data = overlay_data.load_overlay("transient", str(d), ids, ["v(out)", "v(in)"])

    ref = Figure(figsize=(6, 4), dpi=72)
    ref_map = draw_waveform("transient", ref, FigureCanvasAgg(ref), str(d), ids,
                            ["v(out)", "v(in)"], data=data, **kw)

    fig = Figure(figsize=(6, 4), dpi=72)
    canvas = FigureCanvasQTAgg(fig)
    painter = OverlayPainter(fig, data, **kw)
    done = []
    slicer = SlicedOverlayDraw(canvas, painter, on_done=lambda: done.append(1),
                               budget_ms=1.0)         # force many batches
    slicer.start()
    assert wait_until(lambda: bool(done), 10000)

    assert [v for v in painter.line_map.values()] == list(ref_map.values())
    ax, ref_ax = fig.axes[0], ref.axes[0]
    assert ax.get_xlim() == pytest.approx(ref_ax.get_xlim())
    assert ax.get_ylim() == pytest.approx(ref_ax.get_ylim())
    assert ax.get_title() == ref_ax.get_title()
    assert [t.get_text() for t in ax.get_legend().get_texts()] == \
        [t.get_text() for t in ref_ax.get_legend().get_texts()]
    # A later full draw (resize, export) renders what a one-pass draw renders.
    canvas.draw()
    FigureCanvasAgg(ref).draw()
    a = np.asarray(canvas.buffer_rgba())
    b = np.asarray(ref.canvas.buffer_rgba())
    assert a.shape == b.shape
    assert (np.abs(a.astype(int) - b.astype(int)).max(axis=-1) > 8).mean() < 0.001


# ── Plots tab ─────────────────────────────────────────────────────────────────

def _load(window, tmp_path, n=6):
    d = _tran_dir(tmp_path, n)
    window.show_results(_results(d, n), _Stim(), switch_tab=False)
    return d


def test_plots_tab_loads_once_and_regroups_without_reading_again(
        window, tmp_path, counted_loads):
    _load(window, tmp_path)
    pt = window.plots_tab
    assert pt.wait_idle()
    assert counted_loads == ["transient"]
    assert pt._hover_state is not None and len(pt._hover_state.line_map) == 12

    pt.group_combo.setCurrentText("temp")
    pt._redraw()
    assert pt.wait_idle()
    assert counted_loads == ["transient"]           # restyled from the loaded data
    assert "grouped by temp" in pt.canvas.figure.axes[0].get_title()

    pt._refresh()                                   # Refresh reads again
    assert pt.wait_idle()
    assert counted_loads == ["transient", "transient"]


def test_plots_tab_draws_more_than_500_runs(window, tmp_path):
    _load(window, tmp_path, n=520)
    pt = window.plots_tab
    pt.mode_combo.setCurrentText("First N")
    pt.n_edit.setText("510")
    pt.signal_list.clearSelection()
    pt.signal_list.topLevelItem(0).setSelected(True)
    pt._redraw()
    assert pt.wait_idle(60000)
    assert len(pt._hover_state.line_map) == 510
    assert "510 run(s)" in pt.canvas.figure.axes[0].get_title()


def test_plots_tab_keeps_the_old_plot_while_loading_and_can_cancel(
        window, tmp_path, monkeypatch):
    _load(window, tmp_path)
    pt = window.plots_tab
    assert pt.wait_idle()
    title = pt.canvas.figure.axes[0].get_title()

    import threading
    gate = threading.Event()
    real = overlay_data.load_overlay

    def _slow(*a, **k):
        gate.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(overlay_data, "load_overlay", _slow)
    pt._refresh()
    assert pt.busy and pt.btn_cancel.isVisibleTo(pt)
    assert pt.canvas.figure.axes[0].get_title() == title      # still the old plot
    pt._cancel_load()
    gate.set()
    wait_until(lambda: False, 300)
    assert not pt.busy and not pt.btn_cancel.isVisibleTo(pt)
    assert pt.status_label.text() == "Load cancelled."
    assert pt.canvas.figure.axes[0].get_title() == title


def test_hidden_tabs_wait_until_shown(window, tmp_path, counted_loads):
    window.show()
    window.tabs.setCurrentWidget(window.measurements_tab)
    QApplication.processEvents()
    drawn = []
    window.histogram_tab._redraw = lambda *a: drawn.append("hist")
    window.analytics_tab._redraw = lambda *a: drawn.append("analytics")
    _load(window, tmp_path)
    wait_until(lambda: False, 200)
    assert counted_loads == [] and drawn == []
    assert window.plots_tab._stale

    window.tabs.setCurrentWidget(window.plots_tab)
    assert window.plots_tab.wait_idle()
    assert counted_loads == ["transient"]
    window.tabs.setCurrentWidget(window.histogram_tab)
    QApplication.processEvents()
    assert drawn == ["hist"]


# ── Dashboard ─────────────────────────────────────────────────────────────────

def test_dashboard_live_chunks_are_throttled_and_skip_waveform_cells(
        window, tmp_path, monkeypatch):
    from chipify.gui_qt.multiplot_window import MultiPlotWindow
    _load(window, tmp_path)
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        hist = mp._cells[0]
        hist.mode_combo.setCurrentText("Histogram")
        plots = mp._add_cell({"mode": "Plots", "kind": "Transient"})
        assert plots.wait_idle()
        seen = []
        for cell, name in ((hist, "hist"), (plots, "plots")):
            monkeypatch.setattr(cell, "redraw", lambda *a, _n=name: seen.append(_n))
        state = window.app_state
        for _ in range(20):                    # a burst of live chunks
            state.on_data_chunk_added.emit(df=state.current_df,
                                           stim=state.current_stim, chunk_len=1)
        assert seen == ["hist"]                # leading edge only, no waveforms
        state.data_changed.emit(df=state.current_df, stim=state.current_stim,
                                switch_tab=False)
        assert sorted(seen) == ["hist", "hist", "plots"]
    finally:
        mp.close()


def test_closed_dashboard_catches_up_when_shown(window, tmp_path, monkeypatch):
    from chipify.gui_qt.multiplot_window import MultiPlotWindow
    _load(window, tmp_path)
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        mp.show()
        QApplication.processEvents()
        mp.hide()
        seen = []
        monkeypatch.setattr(mp._cells[0], "redraw", lambda *a: seen.append(1))
        state = window.app_state
        state.data_changed.emit(df=state.current_df, stim=state.current_stim,
                                switch_tab=False)
        assert seen == [] and mp._stale
        mp.show()
        QApplication.processEvents()
        assert seen == [1]
    finally:
        mp.close()
