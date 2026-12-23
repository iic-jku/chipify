# Copyright (c) 2026 Santiago Hofwimmer
"""Every plot exports PNG, SVG and LaTeX, groups where it makes sense, and
behaves the same in the main window and the dashboard.

Before, only the scatter, the histogram and the waveform overlays had a TeX
export, the tornado and the distribution plots could not group, the
distribution plots were no report types, the histogram TeX lacked its spec
lines and the ungrouped overlay TeX its red failing runs. The figures and the
new TeX files read the same ``plot_data`` / panel computations; these tests
pin that and the registries the windows and reports share.
"""
from __future__ import annotations

import re
import shutil
import subprocess

import numpy as np
import pandas as pd
import pytest

from chipify import data_loader as dl
from chipify import export_latex as el
from chipify import palette, plot_data
from chipify.plot_manager import PlotManager, mode_supports_group
from chipify.reports import PLOT_TYPES


class _V:
    def __init__(self, name, lo, hi):
        self.name, self.vmin, self.vmax, self.unit = name, lo, hi, ""


class _T:
    name = "tb"
    measure: dict = {}

    def __init__(self):
        self.value_lst = [_V("gain", 9.0, 11.0), _V("bw", 1.5e6, None),
                          _V("off", -2e-3, 2e-3)]


class _S:
    def __init__(self):
        self.tests = [_T()]
        self.params = {"temp": [-40, 27, 85], "corner": ["ss", "tt", "ff"],
                       "vdd": [1.7, 1.8, 1.9]}


def _df(seed=5):
    rng = np.random.default_rng(seed)
    rows = []
    grid = [(t, c, v) for t in (-40, 27, 85) for c in ("ss", "tt", "ff")
            for v in (1.7, 1.8, 1.9)] * 4
    for i, (t, c, v) in enumerate(grid):
        gain = 10 + 0.01 * t - 0.5 * (c == "ss") + 2 * (v - 1.8) + rng.normal(0, 0.3)
        bw = 2e6 + 1e4 * t + rng.normal(0, 2e5)
        off = rng.normal(0, 1.5e-3)
        rows.append(dict(run_id=i, temp=t, corner=c, vdd=v, gain=gain, bw=bw, off=off,
                         gain_pass=9 <= gain <= 11, bw_pass=bw >= 1.5e6,
                         off_pass=abs(off) <= 2e-3, sim_error="None"))
    df = pd.DataFrame(rows)
    df["global_pass"] = df.gain_pass & df.bw_pass & df.off_pass
    return df


# ── plot_data ─────────────────────────────────────────────────────────────────

def test_corner_yield_is_the_pass_fraction_per_block():
    df = _df()
    m = plot_data.corner_yield(df, "temp", "corner")
    block = df[(df.temp == 27) & (df.corner == "ss")]
    assert m.table.loc["ss", 27] == pytest.approx(block.global_pass.mean())
    assert list(m.table.columns) == [-40, 27, 85]
    with pytest.raises(plot_data.TooManyValues):
        plot_data.corner_yield(df, "gain", "corner")
    assert plot_data.corner_yield(df, "nope", "corner") is None


def test_tornado_grouped_per_group_and_without_the_group_parameter():
    df = _df()
    flat = plot_data.tornado(df, _S(), "gain")
    assert flat.groups == [None] and {p for p, _ in flat.bars} == {"temp", "corner", "vdd"}
    by = plot_data.tornado(df, _S(), "gain", "corner")
    assert by.groups == ["ff", "ss", "tt"]
    assert {p for p, _ in by.bars} == {"temp", "vdd"}        # corner left out
    vdd = dict(by.bars)["vdd"]
    ss = df[df.corner == "ss"]
    assert vdd[1] == pytest.approx(ss.vdd.corr(ss.gain))
    # Smallest impact first, the order barh stacks them bottom-up.
    impact = [np.nanmax(np.abs(v)) for _, v in by.bars]
    assert impact == sorted(impact)


def test_tornado_text_parameter_correlates_on_its_own_rows():
    """A text sweep is factorised with the rows' own index: a positional
    index paired factor codes with the wrong rows once rows were filtered."""
    df = _df()
    part = df[df.temp == 27]
    got = dict(plot_data.tornado(part, _S(), "gain").bars)["corner"][0]
    codes = pd.Series(pd.factorize(part.corner)[0], index=part.index)
    assert got == pytest.approx(codes.corr(part.gain))


def test_fail_breakdown_counts_and_messages():
    df = _df()
    fb = plot_data.fail_breakdown(df, _S())
    assert fb.counts["gain"] == int((~df.gain_pass).sum())
    ok = df.assign(gain_pass=True, bw_pass=True, off_pass=True, global_pass=True)
    fb = plot_data.fail_breakdown(ok, _S())
    assert fb.counts == {} and fb.status == "ok"


# ── palette ───────────────────────────────────────────────────────────────────

def test_matrix_colours_follow_matplotlib():
    import matplotlib
    xs = np.linspace(0, 1, 101)
    for name, fn in (("RdYlGn", palette.rdylgn), ("coolwarm", palette.coolwarm)):
        ref = matplotlib.colormaps[name](xs)[:, :3]
        got = np.array([fn(x) for x in xs])
        assert np.abs(ref - got).max() < 0.02, name
    for n in (1, 2, 3, 7, 12):
        ref = matplotlib.colormaps["Pastel1"](np.linspace(0, 1, n))[:, :3]
        assert np.allclose(ref, palette.pastel1_samples(n), atol=1e-6)


# ── Registries ────────────────────────────────────────────────────────────────

def test_report_types_and_tex_registries_agree():
    for name, ptype in PLOT_TYPES.items():
        if ptype.is_waveform:
            assert ptype.supports_latex == (ptype.waveform_view in el.OVERLAY_LATEX_EXPORTS), name
        elif ptype.adv_mode:
            assert ptype.supports_latex == el.adv_latex_available(ptype.adv_mode), name
    # Every plot type has a TeX export now.
    assert all(t.supports_latex for t in PLOT_TYPES.values())


def test_grouping_where_it_makes_sense():
    for mode in ("Scatter Plot", "Sensitivity (Tornado)", "QQ Plot (Normality)",
                 "ECDF + Spec Limits", "Yield vs Spec Curve"):
        assert mode_supports_group(mode), mode
    for mode in ("Corner Yield Matrix", "Correlation Heatmap",
                 "Fail Breakdown (Pie Chart)"):
        assert not mode_supports_group(mode), mode
    assert "group" in PLOT_TYPES["tornado"].optional
    for name in ("qq", "ecdf", "yield_vs_spec"):
        assert {"param", "group"} <= set(PLOT_TYPES[name].optional)


# ── TeX generators ────────────────────────────────────────────────────────────

def _tex(tmp_path, name, mode, **kw):
    csv, tex = el.generate_adv_latex_export(str(tmp_path), name, mode, _df(), _S(), **kw)
    return csv, tex.read_text(encoding="utf-8")


def test_yield_matrix_tex_has_every_cell_and_its_percentage(tmp_path):
    csv, tex = _tex(tmp_path, "m", "Corner Yield Matrix", x_col="temp", y_col="corner")
    m = plot_data.corner_yield(_df(), "temp", "corner")
    assert tex.count("rectangle") == m.table.size
    for v in m.table.to_numpy().ravel():
        assert f"{{{v * 100:.0f}\\%}}" in tex
    assert "xticklabels={{-40},{27},{85}}" in tex and "y dir=reverse" in tex
    assert len(pd.read_csv(csv)) == m.table.size


def test_correlation_tex_greys_the_diagonal(tmp_path):
    csv, tex = _tex(tmp_path, "c", "Correlation Heatmap")
    corr = plot_data.correlation(_df())
    n = len(corr)
    grey = el._xcolor("#7f7f7f")
    assert tex.count(f"fill={grey}") == n
    assert tex.count("rectangle") == n * n                  # n² - n coloured + n grey
    assert pd.read_csv(csv, index_col=0).shape == (n, n)


def test_tornado_tex_ungrouped_and_grouped(tmp_path):
    _csv, tex = _tex(tmp_path, "t", "Sensitivity (Tornado)", target="gain")
    assert tex.count("rectangle") == 3 and "addlegendentry" not in tex
    _csv, tex = _tex(tmp_path, "tg", "Sensitivity (Tornado)", target="gain",
                     group_col="corner")
    assert re.findall(r"\\addlegendentry\{([^}]*)\}", tex) == [
        "corner=ff", "corner=ss", "corner=tt"]
    assert tex.count("rectangle") == 2 * 3                    # temp, vdd × 3 corners
    assert "grouped by corner" in tex


def test_fail_pie_tex_slices_add_up(tmp_path):
    _csv, tex = _tex(tmp_path, "p", "Fail Breakdown (Pie Chart)")
    pcts = [float(p) for p in re.findall(r"\{([0-9.]+)\\%\}", tex)]
    assert len(pcts) == 3 and sum(pcts) == pytest.approx(100, abs=0.2)
    assert tex.count("arc[") == 3
    ok = _df().assign(gain_pass=True, bw_pass=True, off_pass=True, global_pass=True)
    _csv, tex = el.generate_adv_latex_export(str(tmp_path), "ok",
                                             "Fail Breakdown (Pie Chart)", ok, _S())
    assert "100\\% Yield!" in tex.read_text(encoding="utf-8")


def test_histogram_tex_draws_the_spec_limits(tmp_path):
    df = _df()
    for group in (None, df["corner"]):
        csv, tex = el.generate_latex_export(
            "gain", df["gain"], "Gauss (Normal)", "auto", str(tmp_path),
            group_series=group, spec_limits=dl.spec_limits(_S(), "gain"))
        text = tex.read_text(encoding="utf-8")
        assert "\\addlegendentry{Min Spec (9)}" in text
        assert "\\addlegendentry{Max Spec (11)}" in text
        assert text.count(r"\draw [color=cfSpec, dashed") == 2
    csv, tex = el.generate_latex_export("bw", df["bw"], "None", "auto", str(tmp_path),
                                        spec_limits=dl.spec_limits(_S(), "bw"))
    text = tex.read_text(encoding="utf-8")
    assert "Min Spec" in text and "Max Spec" not in text
    assert dl.spec_limits(_S(), "unknown") == (None, None)


def test_distribution_plot_tex_follows_its_panels(tmp_path):
    _csv, tex = _tex(tmp_path, "e", "ECDF + Spec Limits", target="gain",
                     plugin_param="gain", group_col="temp")
    assert tex.count("const plot") == 3
    entries = re.findall(r"\\addlegendentry\{([^}]*)\}", tex)
    assert [e.split(" ")[0] for e in entries] == ["temp=-40", "temp=27", "temp=85"]
    _csv, tex = _tex(tmp_path, "q", "QQ Plot (Normality)", target="gain")
    assert tex.count("\\nextgroupplot") == 3                 # every measurement
    assert "$\\sigma$" in tex


def test_grouped_distribution_figures_have_a_legend_per_group():
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    for mode in ("QQ Plot (Normality)", "ECDF + Spec Limits", "Yield vs Spec Curve"):
        fig = Figure()
        PlotManager.draw_adv_plot(fig, None, FigureCanvasAgg(fig), _df(), _S(), mode,
                                  "-", "-", "gain", plugin_param="gain",
                                  group_col="corner")
        texts = [t.get_text() for t in fig.axes[0].get_legend().get_texts()]
        assert [t.split(" ")[0] for t in texts] == ["corner=ff", "corner=ss",
                                                     "corner=tt"], mode


def test_grouped_tornado_figure_draws_a_bar_per_group():
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    fig = Figure()
    PlotManager.draw_adv_plot(fig, None, FigureCanvasAgg(fig), _df(), _S(),
                              "Sensitivity (Tornado)", "-", "-", "gain",
                              group_col="corner")
    ax = fig.axes[0]
    assert len(ax.containers) == 3
    assert [t.get_text() for t in ax.get_yticklabels()] == ["vdd", "temp"]
    assert "grouped by corner" in ax.get_title()


def test_tex_escape_handles_the_plot_symbols():
    assert el._tex_escape("Theoretical quantiles (σ), r²") == \
        "Theoretical quantiles ($\\sigma$), r$^2$"


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex not installed")
def test_every_new_tex_compiles(tmp_path):
    exports = [("m", "Corner Yield Matrix", dict(x_col="temp", y_col="corner")),
               ("c", "Correlation Heatmap", {}),
               ("t", "Sensitivity (Tornado)", dict(target="gain", group_col="corner")),
               ("p", "Fail Breakdown (Pie Chart)", {}),
               ("q", "QQ Plot (Normality)", dict(target="gain", group_col="vdd")),
               ("e", "ECDF + Spec Limits", dict(target="gain")),
               ("y", "Yield vs Spec Curve", dict(target="off", plugin_param="off",
                                                group_col="corner"))]
    for name, mode, kw in exports:
        el.generate_adv_latex_export(str(tmp_path), name, mode, _df(), _S(), **kw)
    df = _df()
    el.generate_latex_export("h", df["gain"], "Gauss (Normal)", "auto", str(tmp_path),
                             group_series=df["corner"],
                             spec_limits=dl.spec_limits(_S(), "gain"))
    for tex in sorted(tmp_path.glob("*_plot.tex")):
        doc = tmp_path / f"doc_{tex.stem}.tex"
        doc.write_text("\\documentclass{article}\n\\usepackage{pgfplots}\n"
                       "\\usepgfplotslibrary{groupplots}\n\\pgfplotsset{compat=1.18}\n"
                       f"\\begin{{document}}\n\\input{{{tex.name}}}\n\\end{{document}}\n",
                       encoding="utf-8")
        run = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error",
                              doc.name], cwd=tmp_path, capture_output=True, text=True,
                             timeout=120)
        assert run.returncode == 0, (tex.name, run.stdout[-1500:])


# ── GUI: the same in both windows ─────────────────────────────────────────────

@pytest.fixture()
def gui(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from chipify import app_config, settings
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    from chipify.gui_qt.services import latex_export
    monkeypatch.setattr(latex_export.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(latex_export.QMessageBox, "critical", lambda *a, **k: None)
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    win.show_results(_df(), _S(), switch_tab=False)
    yield win
    win.close()


def test_grouped_tornado_tex_is_the_same_from_both_windows(gui, tmp_path):
    from chipify.gui_qt.multiplot_window import PlotCell
    at = gui.analytics_tab
    at.mode_combo.setCurrentText("Sensitivity (Tornado)")
    at._on_mode_change()
    assert at.group_combo.isVisibleTo(at) and at.btn_latex.isEnabled()
    at.target_combo.setCurrentText("gain")
    at.group_combo.setCurrentText("corner")
    at._redraw()
    assert len(at.canvas.figure.axes[0].containers) == 3
    at._export_latex()
    tex = tmp_path / "latex" / "tornado_gain_by_corner_plot.tex"
    from_tab = tex.read_text(encoding="utf-8")
    tex.unlink()

    cell = PlotCell(gui.app_state, gui.plot_theme, lambda _c: None)
    try:
        cell.mode_combo.setCurrentText("Sensitivity (Tornado)")
        cell._apply_mode_visibility()
        df, stim = gui.app_state.current_df, gui.app_state.current_stim
        cell.redraw(df, stim, dl.compute_plot_cols(df, stim).sweep_params, [])
        assert cell.group_combo.isVisibleTo(cell) and cell.act_latex.isEnabled()
        cell.target_combo.setCurrentText("gain")
        cell.group_combo.setCurrentText("corner")
        cell._export_latex()
        assert tex.read_text(encoding="utf-8") == from_tab
    finally:
        cell.deleteLater()


def test_reports_dialog_offers_sweeps_for_the_yield_matrix_axes(gui):
    from chipify.gui_qt.widgets.reports_dialog import _Choices, ReportsDialog  # noqa: F401
    from chipify.reports import PlotSpec
    dialog = ReportsDialog.__new__(ReportsDialog)
    dialog._choices = _Choices(_df(), _S())
    from PySide6.QtWidgets import QComboBox
    combo = ReportsDialog._make_field(dialog, PlotSpec("corner_yield", options={"x": "temp"}), "x")
    assert isinstance(combo, QComboBox)
    items = [combo.itemText(i) for i in range(combo.count())]
    assert set(items) == set(_Choices(_df(), _S()).sweeps)
    assert "gain" not in items
    scatter = ReportsDialog._make_field(dialog, PlotSpec("scatter", options={}), "x")
    assert "gain" in [scatter.itemText(i) for i in range(scatter.count())]


def test_dashboard_spectrum_window_is_used_and_persisted(gui):
    from chipify.gui_qt.multiplot_window import PlotCell
    cell = PlotCell(gui.app_state, gui.plot_theme, lambda _c: None)
    try:
        cell.apply_config({"mode": "Plots", "kind": "Spectrum",
                           "window": "blackman_harris"})
        assert cell.window_combo.isVisibleTo(cell)
        assert cell._waveform_request(gui.app_state.current_stim).window == "blackman_harris"
        assert cell.get_config()["window"] == "blackman_harris"
    finally:
        cell.deleteLater()


def test_ungrouped_overlay_tex_draws_failing_runs_red(tmp_path):
    d = tmp_path / "tran"
    d.mkdir()
    t = np.linspace(0, 1e-6, 50)
    for r in range(3):
        pd.DataFrame({"time": t, "v(out)": t * r}).to_csv(d / f"run_{r:06d}__tb.csv",
                                                           index=False)
    ids = ["000000", "000001", "000002"]
    passed = {"000000": True, "000001": False, "000002": True}
    _csv, tex = el.generate_transient_latex_export(str(tmp_path), "t", str(d), ids,
                                                   ["v(out)"], pass_map=passed)
    text = tex.read_text(encoding="utf-8")
    assert "\\definecolor{cfFail}" in text and "\\addlegendentry{Failing run}" in text
    assert len(re.findall(r"color=cfFail, no marks", text)) == 1
    # Grouped, colour is the group: no red, as in the figure.
    _csv, tex = el.generate_transient_latex_export(
        str(tmp_path), "g", str(d), ids, ["v(out)"], pass_map=passed,
        group_map={i: "tt" for i in ids}, group_label="corner")
    assert "cfFail" not in tex.read_text(encoding="utf-8")


def test_a_figure_too_large_for_pdflatex_says_so(tmp_path):
    """pdflatex's fixed memory failed on a 24,000-point overlay (three runs of
    a real 8000-sample transient): the .tex, the GUI message and the report
    warnings point to lualatex instead of leaving a cryptic TeX error."""
    d = tmp_path / "tran"
    d.mkdir()
    t = np.linspace(0, 1e-6, 4000)
    for r in range(3):          # 3 runs x 2 signals x 4000 samples
        pd.DataFrame({"time": t, "v(a)": t * r, "v(b)": -t * r}).to_csv(
            d / f"run_{r:06d}__tb.csv", index=False)
    ids = ["000000", "000001", "000002"]
    _csv, tex = el.generate_transient_latex_export(str(tmp_path), "big", str(d), ids,
                                                   ["v(a)", "v(b)"])
    assert tex.read_text(encoding="utf-8").startswith("% Note: this figure has 24,000 data")
    assert el.large_figure_points(tex) == 24_000
    _csv, tex = el.generate_transient_latex_export(str(tmp_path), "small", str(d),
                                                   ids[:1], ["v(a)"])
    assert el.large_figure_points(tex) == 0
    assert not tex.read_text(encoding="utf-8").startswith("% Note")
