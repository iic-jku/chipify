# Copyright (c) 2026 Santiago Hofwimmer
"""The noise spectrum: a ``.noise`` analysis captured from ``noise_signals``.

Drawn log-log in V/√Hz in the Plots tab, the dashboard cell, a ``type: noise``
report plot and its TeX export. ngspice writes the densities in V/√Hz into its
``noise1`` plot; VACASK writes power densities (V²/Hz), which are stored as
their square roots, so the CSVs of both engines read the same.

The numbers below come from real runs of a 10 kΩ / 1 nF RC at 27 °C in
IIC-OSIC-TOOLS: ngspice-47 wrote ``onoise_spectrum`` = 1.28748072e-08 V/√Hz,
VACASK ``onoise`` = 1.657608743636023e-16 V²/Hz, both √(4kTR).
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import matplotlib

matplotlib.use("Agg")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from chipify import export_latex  # noqa: E402
from chipify.analyses import (  # noqa: E402
    ANALYSIS_KIND_TO_CLASS,
    SCHEMA_KEY_TO_CLASS,
    CaptureError,
    NoiseAnalysis,
)
from chipify.plot_manager import PRINT_THEME, WAVEFORM_DRAWERS  # noqa: E402
from chipify.reports import PLOT_TYPES  # noqa: E402
from chipify.uikit.services import transient_loader as tl  # noqa: E402

#: ngspice-47's noise1 plot of the RC, as ``wrdata`` writes it (freq sig pairs).
NGSPICE_TAB = (
    " 1.00000000e+00  1.28748072e-08  1.00000000e+00  1.28748072e-08 \n"
    " 1.58489319e+00  1.28748072e-08  1.58489319e+00  1.28748072e-08 \n"
    " 2.51188643e+00  1.28748071e-08  2.51188643e+00  1.28748072e-08 \n"
)

#: VACASK's noise1.raw of the same RC, header and first two points as written.
VACASK_RAW = (
    "Title: RC noise probe\n"
    "Date: Tue Nov 24 15:10:38 2026\n"
    "Plotname: Small-Signal Noise Analysis\n"
    "Flags: real\n"
    "No. Variables: 4\n"
    "No. Points: 2\n"
    "Variables:\n"
    "\t0\tfrequency\tnotype\n"
    "\t1\tonoise\tnotype\n"
    "\t2\tgain\tnotype\n"
    "\t3\tn(rseries)\tnotype\n"
    "Values:\n"
    " 0\t1.000000000000000e+00\n"
    "\t1.657608743636023e-16\n"
    "\t9.999999960521582e-01\n"
    "\t1.657608743636023e-16\n"
    " 1\t1.584893192461114e+00\n"
    "\t1.657608733742273e-16\n"
    "\t9.999999900834700e-01\n"
    "\t1.657608733742273e-16\n"
)

K_B = 1.380649e-23
TEMPS = [27, 127]
RUNS = [f"{i:06d}" for i in range(4)]
GROUP = dict(zip(RUNS, [27, 127, 27, 127]))
RES = dict(zip(RUNS, [1e3, 1e3, 1e4, 1e4]))


def _rgb(c) -> tuple:
    return tuple(round(float(v), 4) for v in tuple(c)[:3])


@pytest.fixture()
def noise_dir(tmp_path):
    """Per-run noise CSVs of an RC: thermal floor √(4kTR), pole at 1/(2πRC)."""
    adir = tmp_path / "noise"
    adir.mkdir()
    f = np.logspace(0, 8, 81)
    for rid in RUNS:
        r, t = RES[rid], GROUP[rid] + 273.15
        floor = np.sqrt(4 * K_B * t * r)
        pole = 1 / (2 * np.pi * r * 1e-9)
        pd.DataFrame({"frequency": f,
                      "onoise_spectrum": floor / np.sqrt(1 + (f / pole) ** 2),
                      "inoise_spectrum": np.full_like(f, floor)}).to_csv(
            adir / f"run_{rid}__rc.csv", index=False)
    return adir


# ── Capture ───────────────────────────────────────────────────────────────────

def test_noise_signals_is_a_captured_analysis():
    from chipify.schema import validate_datasheet

    assert SCHEMA_KEY_TO_CLASS["noise_signals"] is NoiseAnalysis
    assert ANALYSIS_KIND_TO_CLASS["noise"] is NoiseAnalysis
    stim = validate_datasheet({
        "parameters": {"r": [1000]},
        "tests": {"rc": {"noise_signals": ["onoise_spectrum", "inoise_spectrum"],
                         "onoise_tot": {"max": 3e-6}}},
    })
    (an,) = stim.tests[0].analyses
    assert isinstance(an, NoiseAnalysis)
    assert an.signals == ["onoise_spectrum", "inoise_spectrum"]
    assert [v.name for v in stim.tests[0].value_lst] == ["onoise_tot"]


def test_ngspice_capture_reads_noise1_after_the_scalar_echo():
    """After ``noise`` the current plot is noise2 (the integrated totals), where
    the testbench's scalars live; the densities are in noise1."""
    from chipify.engines.ngspice import NgspiceSimulator
    from chipify.util import Test, Value

    test = Test("rc", [Value("onoise_tot", None, None, None)])
    test.analyses = [NoiseAnalysis(["onoise_spectrum", "inoise_spectrum"])]
    deck = (".control\nnoise v(out) V1 dec 10 1 1e8\n"
            "let onoise_tot = onoise_total\nquit\n.endc\n.end\n")
    out = NgspiceSimulator()._finalize_netlist(deck, test)
    echo = out.index("echo MY_DATA:$&onoise_tot")
    capture = out.index("setplot noise1\nwrdata {{ noise_out_path }} "
                        "onoise_spectrum inoise_spectrum")
    assert echo < capture < out.index("quit")


def test_ngspice_noise_tab_becomes_a_frequency_csv(tmp_path):
    tab, csv = tmp_path / "n.tab", tmp_path / "out" / "run.csv"
    tab.write_text(NGSPICE_TAB, encoding="utf-8")
    NoiseAnalysis(["onoise_spectrum", "inoise_spectrum"]).persist_to_csv(
        str(tab), str(csv))
    df = pd.read_csv(csv)
    assert list(df.columns) == ["frequency", "onoise_spectrum", "inoise_spectrum"]
    assert df["frequency"].tolist() == pytest.approx([1.0, 1.58489319, 2.51188643])
    assert df["onoise_spectrum"].tolist() == pytest.approx(
        [1.28748072e-08, 1.28748072e-08, 1.28748071e-08])
    assert not tab.exists()


def test_vacask_noise_raw_is_its_own_bucket_and_stored_in_v_per_sqrt_hz(tmp_path):
    """VACASK's noise plot runs over frequency like an AC plot, and held power
    densities: as an "ac" bucket it captured nothing, and stored as written it
    would have read 1.66e-16 where ngspice reads 1.29e-8 for the same RC."""
    from chipify.engines import rawfile
    from chipify.engines.vacask import _vacask_write_analysis_tabs
    from chipify.util import Test

    raw = tmp_path / "noise1.raw"
    raw.write_text(VACASK_RAW, encoding="utf-8")
    buckets = rawfile.read_raw_file(str(raw))
    assert set(buckets) == {"noise"}

    test = Test("rc_vc", [])
    test.analyses = [NoiseAnalysis(["onoise", "n(rseries)", "gain"])]
    tab, csv = tmp_path / "n.tab", tmp_path / "run.csv"
    errors: dict = {}
    _vacask_write_analysis_tabs(buckets, test, {"noise": str(tab)}, errors=errors)
    assert not errors
    test.analyses[0].persist_to_csv(str(tab), str(csv))
    df = pd.read_csv(csv)
    assert list(df.columns) == ["frequency", "onoise", "n(rseries)", "gain"]
    # The value ngspice wrote for the same circuit (NGSPICE_TAB).
    assert df["onoise"][0] == pytest.approx(1.28748072e-08, rel=1e-8)
    assert df["n(rseries)"][0] == pytest.approx(1.28748072e-08, rel=1e-8)
    assert df["gain"][0] == pytest.approx(np.sqrt(9.999999960521582e-01))


def test_a_frequency_plot_without_onoise_is_still_ac():
    from chipify.engines.rawfile import _analysis_bucket

    kind, _bucket = _analysis_bucket({"frequency": np.array([1.0]),
                                      "vout": np.array([1 + 0j])})
    assert kind == "ac"


def test_vacask_missing_noise_signal_is_a_capture_error(tmp_path):
    bucket = {"__x__": np.array([1.0]), "frequency": np.array([1.0]),
              "onoise": np.array([1e-16])}
    tab = tmp_path / "n.tab"
    with pytest.raises(CaptureError, match="inoise"):
        NoiseAnalysis(["inoise"]).write_tab_from_raw(bucket, str(tab))
    assert not tab.exists()


def test_a_run_gets_a_noise_waveform_directory(tmp_path):
    from chipify.simulator import _create_analysis_dirs

    stim = SimpleNamespace(tests=[SimpleNamespace(
        analyses=[NoiseAnalysis(["onoise_spectrum"])])])
    dirs = _create_analysis_dirs(stim, tmp_path, "20261124_120000")
    assert dirs == {"noise": str(tmp_path / "analysis_data" / "noise"
                                 / "20261124_120000")}
    assert (tmp_path / "analysis_data" / "noise" / "20261124_120000").is_dir()


# ── Every analysis kind is wired up everywhere ────────────────────────────────

@pytest.mark.parametrize("kind", list(ANALYSIS_KIND_TO_CLASS))
def test_every_analysis_kind_has_a_view_a_drawer_a_report_type_and_tex(kind):
    """A kind added to the capture registry alone cannot be plotted anywhere."""
    views = [v for v, k in tl.VIEW_KINDS.items() if k == kind]
    assert kind in views
    assert kind in tl.KIND_LABELS.values()
    assert kind in WAVEFORM_DRAWERS
    assert any(pt.kind == kind and pt.waveform_view == kind and pt.supports_latex
               for pt in PLOT_TYPES.values())
    assert kind in export_latex.OVERLAY_LATEX_EXPORTS


# ── Figure and TeX ────────────────────────────────────────────────────────────

def test_noise_figure_is_log_log_in_v_per_sqrt_hz(noise_dir):
    fig = Figure()
    signals = ["onoise_spectrum", "inoise_spectrum"]
    line_map = WAVEFORM_DRAWERS[tl.view_for_label("Noise")](
        fig, FigureCanvasAgg(fig), str(noise_dir), RUNS, signals,
        theme=PRINT_THEME)
    (ax,) = fig.axes
    assert (ax.get_xscale(), ax.get_yscale()) == ("log", "log")
    assert ax.get_ylabel() == "Noise density (V/√Hz)"
    assert ax.get_title().startswith("Noise Spectrum")
    assert len(line_map) == len(RUNS) * len(signals)
    # The captured densities as they are: no dB, no squaring.
    for line, (rid, sig) in line_map.items():
        csv = pd.read_csv(noise_dir / f"run_{rid}__rc.csv")
        assert list(line.get_ydata()) == pytest.approx(csv[sig].tolist())


def test_grouped_noise_tex_matches_the_figure(tmp_path, noise_dir):
    from chipify.plot_manager import PlotManager

    fig = Figure()
    line_map = PlotManager.draw_noise_plot(
        fig, FigureCanvasAgg(fig), str(noise_dir), RUNS, ["onoise_spectrum"],
        theme=PRINT_THEME, group_map=GROUP, group_label="temp")
    csv_path, tex_path = export_latex.generate_noise_latex_export(
        str(tmp_path / "latex"), "noise", str(noise_dir), RUNS,
        ["onoise_spectrum"], group_map=GROUP, group_label="temp")
    tex = tex_path.read_text(encoding="utf-8")
    colours = {name: tuple(round(float(v), 4) for v in rgb.split(","))
               for name, rgb in re.findall(
                   r"\\definecolor\{(\w+)\}\{rgb\}\{([^}]*)\}", tex)}
    curves = dict((y, name) for name, y in re.findall(
        r"\\addplot\+ \[color=(\w+)[^\]]*\] table \[x=\w+, y=(\w+)\]", tex))
    for line, (rid, _sig) in line_map.items():
        assert colours[curves[f"r_{rid}_onoise_spectrum"]] == _rgb(line.get_color())
    fig_legend = [t.get_text() for t in fig.axes[0].get_legend().get_texts()]
    assert fig_legend == ["temp=27", "temp=127"]
    assert re.findall(r"\\addlegendentry\{(.*)\}", tex) == fig_legend
    assert "grouped by temp" in tex
    # Log axes keep pgfplots' 10^n labels; the fixed-point style printed 0.000.
    assert "xmode=log," in tex and "ymode=log," in tex
    assert "fixed, precision" not in tex
    data = pd.read_csv(csv_path)
    src = pd.read_csv(noise_dir / f"run_{RUNS[2]}__rc.csv")
    assert data[f"r_{RUNS[2]}_onoise_spectrum"].tolist() == pytest.approx(
        src["onoise_spectrum"].tolist())


def test_linear_overlay_tex_keeps_its_fixed_tick_labels(tmp_path):
    """The transient and DC exports did not change with the log axes."""
    adir = tmp_path / "dc"
    adir.mkdir()
    pd.DataFrame({"sweep": [0.0, 0.9, 1.8], "v(out)": [0.0, 0.5, 1.0]}).to_csv(
        adir / "run_000000__tb.csv", index=False)
    _csv, tex_path = export_latex.generate_dc_sweep_latex_export(
        str(tmp_path / "latex"), "dc", str(adir), ["000000"], ["v(out)"])
    tex = tex_path.read_text(encoding="utf-8")
    assert ("    scaled x ticks=false, scaled y ticks=false,\n"
            "    x tick label style={/pgf/number format/.cd, fixed, precision=3},\n"
            "    y tick label style={/pgf/number format/.cd, fixed, precision=4},\n"
            "    legend cell align={left},\n") in tex
    assert "mode=" not in tex


# ── The report ────────────────────────────────────────────────────────────────

def test_noise_report_plot_writes_png_svg_and_grouped_tex(tmp_path, noise_dir):
    from chipify import report_service as rs
    from chipify.schema import validate_datasheet

    stim = validate_datasheet({
        "parameters": {"temp": TEMPS},
        "tests": {"rc": {"noise_signals": ["onoise_spectrum", "inoise_spectrum"],
                         "onoise_tot": {"max": 3e-6}}},
        "reports": {"formats": ["png", "svg", "latex"],
                    "plots": [{"type": "noise", "signals": ["onoise_spectrum"],
                               "group": "temp"}]},
    })
    df = pd.DataFrame({
        "run_id": [int(r) for r in RUNS], "temp": [GROUP[r] for r in RUNS],
        "sim_error": ["None"] * 4, "rc__error": ["None"] * 4,
        "onoise_tot": [2.0e-6] * 4, "onoise_tot_pass": [True] * 4,
        "rc_overall_pass": [True] * 4, "global_pass": [True] * 4,
    })
    df.attrs["analysis_dirs"] = {"noise": str(noise_dir)}
    result = rs.generate_reports(df, stim, "d.yaml", tmp_path)
    assert not result.warnings, result.warnings
    assert sorted(f.name for f in result.files) == [
        "noise_onoise_spectrum_by_temp.png", "noise_onoise_spectrum_by_temp.svg",
        "noise_onoise_spectrum_by_temp_plot.csv",
        "noise_onoise_spectrum_by_temp_plot.tex"]
    tex = next(f for f in result.files if f.suffix == ".tex").read_text(
        encoding="utf-8")
    assert re.findall(r"\\addlegendentry\{(.*)\}", tex) == ["temp=27", "temp=127"]
