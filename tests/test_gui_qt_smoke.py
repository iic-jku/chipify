# Copyright (c) 2026 Santiago Hofwimmer
"""
Offscreen smoke tests for the PySide6 GUI (chipify.gui_qt).

Run headlessly via the ``offscreen`` Qt platform (set below before any Qt
import). Skipped automatically if PySide6 is not installed.
"""
from __future__ import annotations

import os

import pandas as pd
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Pin matplotlib's Qt binding to PySide6 so it never probes PyQt — chipify ships
# only PySide6 (Essentials), and this keeps the import deterministic when no PyQt
# binding is installed.
os.environ.setdefault("QT_API", "pyside6")

# Importing QtWidgets dlopens Qt's runtime libraries (libEGL.so.1, libGL.so.1,
# …) even under the offscreen platform. When those *system* libs are absent
# (minimal CI images), import raises ImportError; importorskip turns that into a
# clean skip of the whole module rather than a collection error. See install.sh
# for the apt packages that provide them.
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt, QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


# ── Fakes ─────────────────────────────────────────────────────────────────────

class _FakeVal:
    def __init__(self, name, vmin=None, vmax=None, unit=None):
        self.name = name
        self.vmin = vmin
        self.vmax = vmax
        self.unit = unit


class _FakeTest:
    def __init__(self, values, tb_path="tb_fake"):
        self.value_lst = values
        self.tb_path = tb_path


class _FakeStim:
    def __init__(self):
        self.tests = [_FakeTest([_FakeVal("gain", 9.0, 11.0, unit="dB")])]
        self.params = {}


def _sample_df():
    return pd.DataFrame({
        "gain": [10.0, 10.2, 8.5, 10.1],          # one out-of-spec (< vmin 9.0)
        "gain_pass": [True, True, False, True],   # one failure
        "sim_error": ["None", "None", "None", "None"],
    })


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def window(qt_app):
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    yield win
    win.close()


# ── Tests ─────────────────────────────────────────────────────────────────────

def test_window_constructs(window):
    assert window.windowTitle() == "Chipify EDA Dashboard"
    assert window.tabs.count() >= 1
    assert window.tabs.tabText(0) == "Datasheet Editor"


def test_theme_qss_builds_for_all_themes():
    from chipify.gui_qt import theme
    for name in theme.available_themes():
        qss = theme.build_qss(name)
        assert "QPushButton" in qss and theme.ACCENT in qss


def test_show_results_populates_measurements(window):
    window.show_results(_sample_df(), _FakeStim(), switch_tab=True)
    tree = window.measurements_tab.tree
    assert tree.topLevelItemCount() == 1
    item = tree.topLevelItem(0)
    assert item.text(0) == "gain"
    assert item.text(1) == "dB"              # optional unit column
    assert item.text(9) == "-"              # Errors column: none errored
    assert item.text(10) == "FAIL"          # one failing run (Status is last)
    assert "gain" in window.measurements_tab.status_label.text()

    # A clean run leaves the errors section empty and its log panel hidden.
    errors = window.measurements_tab.error_tree
    assert errors.topLevelItemCount() == 1
    assert errors.topLevelItem(0).text(0) == "No simulation errors."
    assert not window.measurements_tab.log_view.isVisible()

    # The out-of-spec failing run shows up under Worst Cases.
    worst = window.measurements_tab.worst_tree
    assert worst.topLevelItemCount() == 1
    assert worst.topLevelItem(0).text(0) == "gain"
    assert worst.topLevelItem(0).text(2).startswith("<")   # violated lower bound


def test_measurement_rows_service():
    from chipify.uikit.services import measurements as meas
    rows = meas.measurement_rows(_sample_df(), _FakeStim())
    assert len(rows) == 1
    r = rows[0]
    assert r.name == "gain" and r.status == "FAIL" and r.fail_n == 1
    assert r.unit == "dB"                    # carried through from the Value
    assert r.cpk_str not in ("-", "")        # finite spread → numeric Cpk


def test_measurements_equation_results(window, monkeypatch):
    from chipify import app_config
    monkeypatch.setattr(
        app_config, "load_config",
        lambda: {"custom_equations": [{"name": "gain_x2", "expr": "gain * 2"}]},
    )
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    et = window.measurements_tab.eq_tree
    names = [et.topLevelItem(i).text(0) for i in range(et.topLevelItemCount())]
    assert "gain_x2" in names
    row = next(et.topLevelItem(i) for i in range(et.topLevelItemCount())
               if et.topLevelItem(i).text(0) == "gain_x2")
    assert row.text(1) == "gain * 2"         # expression column


def test_histogram_latex_export(window, tmp_path, monkeypatch):
    from chipify import settings
    from chipify.gui_qt.services import latex_export
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    monkeypatch.setattr(latex_export.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(latex_export.QMessageBox, "critical", lambda *a, **k: None)

    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    h = window.histogram_tab
    h.param_combo.setCurrentText("gain")
    h._export_latex()

    out = tmp_path / "latex"
    assert (out / "gain_plot.tex").exists()
    assert (out / "gain_plot.csv").exists()


def test_transient_latex_export_no_data_is_graceful(window, monkeypatch):
    # With no loaded data the overlay export must warn, not raise.
    from chipify.gui_qt.services import latex_export
    seen = {}
    monkeypatch.setattr(latex_export.QMessageBox, "information",
                        lambda *a, **k: seen.setdefault("info", a))
    window.plots_tab._export_latex()
    assert "info" in seen


def test_plot_tabs_present(window):
    titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert titles == ["Datasheet Editor", "Schematic", "Measurements",
                      "Histogram", "Analytics", "Plots"]
    # Equations editor is embedded as the editor's third column, not a tab.
    assert window.editor_tab.equations_panel is window.equations_tab


def test_plots_tab_empty_state(window):
    """No waveform CSVs on disk → the tab must render its empty-state safely."""
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    tt = window.plots_tab
    tt._redraw()                              # transient kind, no data
    tt.kind_combo.setCurrentText("DC Sweep")  # exercises the dc plotter path
    tt._redraw()
    tt.wait_idle()
    tt.kind_combo.setCurrentText("Bode")      # exercises the ac/bode path
    tt._redraw()
    tt.wait_idle()
    tt.kind_combo.setCurrentText("Spectrum")  # exercises the spectrum path
    tt._redraw()
    tt.wait_idle()
    assert tt.canvas.figure.axes               # an axes was drawn each time


def test_plots_tab_spectrum_view(window, tmp_path):
    """The spectrum reads the transient CSVs; only it shows the window choice."""
    import numpy as np
    from chipify.analyses import TransientAnalysis

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.tests[0].analyses = [TransientAnalysis(["v(out)"])]
            self.transient_equations = []

    t = np.linspace(0.0, 10e-3, 1000, endpoint=False)
    adir = tmp_path / "transient"
    adir.mkdir()
    pd.DataFrame({"time": t, "v(out)": 0.5 * np.sin(2 * np.pi * 1e3 * t)}).to_csv(
        adir / "run_000000__tb_fake.csv", index=False)
    df = _sample_df().head(1).assign(run_id=["0"])
    df.attrs["analysis_dirs"] = {"transient": str(adir)}
    window.show_results(df, _Stim(), switch_tab=False)

    pt = window.plots_tab
    assert not pt.window_combo.isVisibleTo(pt) and pt.btn_latex.isEnabled()
    pt.kind_combo.setCurrentText("Spectrum")
    pt._on_kind_change()
    assert pt.window_combo.isVisibleTo(pt)
    # The spectrum exports its FFTs as TeX, like every other view.
    assert pt.btn_latex.isEnabled()
    assert [pt.signal_list.item(i).text() for i in range(pt.signal_list.count())] \
        == ["v(out)"]

    pt.window_combo.setCurrentIndex(pt.window_combo.findData("blackman_harris"))
    pt._redraw()
    pt.wait_idle()
    assert pt.wait_idle()
    ax = pt.canvas.figure.axes[0]
    assert ax.get_xlabel() == "Frequency (Hz)"
    assert "Blackman-Harris" in ax.get_title()
    assert len(ax.lines) == 1
    assert pt._hover_state is not None and len(pt._hover_state.line_map) == 1

    pt.kind_combo.setCurrentText("Transient")
    pt._on_kind_change()
    assert not pt.window_combo.isVisibleTo(pt) and pt.btn_latex.isEnabled()


def test_plots_tab_group_by_offers_swept_parameters(window):
    """The Group-by selector must list the genuinely swept inputs."""
    import pandas as pd

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.params = {"temp": [-40, 27, 100], "vdd": [1.8]}

    df = pd.DataFrame({
        "temp": [-40, 27, 100, -40],
        "vdd": [1.8] * 4,                     # constant: not a sweep
        "run_id": ["0", "1", "2", "3"],
        "gain": [10.0, 10.2, 8.5, 10.1],
        "gain_pass": [True, True, False, True],
        "sim_error": ["None"] * 4,
    })
    window.show_results(df, _Stim(), switch_tab=False)

    pt = window.plots_tab
    items = [pt.group_combo.itemText(i) for i in range(pt.group_combo.count())]
    assert items == ["None", "temp"]          # vdd is constant, so not offered

    # Selecting a group must not break the empty-data render path.
    pt.group_combo.setCurrentText("temp")
    pt._redraw()
    pt.wait_idle()
    assert pt.canvas.figure.axes


def test_dashboard_cell_has_kind_and_group_controls(window):
    """The dashboard's waveform cell mirrors the Plots tab's controls."""
    from chipify.gui_qt.multiplot_window import MultiPlotWindow

    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        cell = mp._cells[0]
        cell.mode_combo.setCurrentText("Plots")
        cell._apply_mode_visibility()
        assert cell.kind_combo.isVisibleTo(cell)
        assert cell.group_combo.isVisibleTo(cell)

        # Every waveform view is selectable, not just transient.
        kinds = [cell.kind_combo.itemText(i) for i in range(cell.kind_combo.count())]
        assert kinds == ["Transient", "DC Sweep", "Bode", "Noise", "Spectrum"]

        for kind in ("Bode", "Noise", "Spectrum"):
            cell.kind_combo.setCurrentText(kind)
            cell.redraw(*mp.data_snapshot())
            cell.wait_idle()
            assert cell.canvas.figure.axes

        # A dashboard saved before the rename must still open.
        cell.apply_config({"mode": "Transient", "kind": "Bode"})
        assert cell.mode_combo.currentText() == "Plots"
    finally:
        mp.close()


def test_histogram_and_analytics_redraw(window):
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)

    # Option lists populated from the loaded data.
    assert window.histogram_tab.param_combo.findText("gain") >= 0

    # Histogram renders without error and produces axes.
    window.histogram_tab._redraw()
    assert window.histogram_tab.canvas.figure.axes
    assert "Cpk" in window.histogram_tab.kpi_label.text()

    # Analytics: default pie already drawn; force the interactive scatter mode.
    at = window.analytics_tab
    at.mode_combo.blockSignals(True)
    at.mode_combo.setCurrentText("Scatter Plot")
    at.mode_combo.blockSignals(False)
    at._apply_mode_visibility()
    at._repopulate_options(window.app_state.active_df, window.app_state.current_stim)
    at._redraw()
    assert at._sc_plot is not None          # scatter artist created for hover


def _two_tb_error_df():
    """One healthy testbench and one that failed in every run.

    ``valid_rows`` returns nothing for this frame, which is what used to blank
    every chart in the application.
    """
    err = "tb_ac: NETLIST_ERROR: xschem wrote no netlist"
    return pd.DataFrame({
        "corner": ["tt", "ss", "tt", "ss"],
        "sim_error": [err] * 4,
        "tb_amp__error": ["None"] * 4,
        "tb_ac__error": [err] * 4,
        "gain": [10.0, 10.2, 9.8, 10.1],
        "gain_pass": [True, True, True, True],
        "tb_amp_overall_pass": [True] * 4,
        "bw": [float("nan")] * 4,
        "bw_pass": [False] * 4,
        "tb_ac_overall_pass": [False] * 4,
    })


class _TwoTbStim:
    def __init__(self):
        self.tests = [
            _FakeTest([_FakeVal("gain", 9.0, 11.0, unit="dB")], tb_path="tb_amp"),
            _FakeTest([_FakeVal("bw", 1e6, None, unit="Hz")], tb_path="tb_ac"),
        ]
        self.params = {"corner": ["tt", "ss"]}


def test_plots_survive_a_failing_testbench(window):
    """A broken testbench must cost only its own curves, not every chart."""
    from chipify import data_loader as _dl

    df, stim = _two_tb_error_df(), _TwoTbStim()
    assert _dl.valid_rows(df).empty          # what the plots used to receive
    window.show_results(df, stim, switch_tab=False)

    # Histogram of the healthy testbench's measurement actually draws bars.
    ht = window.histogram_tab
    ht.param_combo.setCurrentText("gain")
    ht._redraw()
    assert ht.ax.patches or ht.ax.lines, "healthy measurement was not plotted"

    # The broken testbench's measurement draws nothing, but does not raise
    # and does not take the rest of the tab down with it.
    ht.param_combo.setCurrentText("bw")
    ht._redraw()
    assert not ht.ax.patches

    # Analytics still renders a scatter of the healthy measurement.
    at = window.analytics_tab
    at.mode_combo.blockSignals(True)
    at.mode_combo.setCurrentText("Scatter Plot")
    at.mode_combo.blockSignals(False)
    at._apply_mode_visibility()
    at._repopulate_options(df, stim)
    at.x_combo.setCurrentText("corner")
    at.y_combo.setCurrentText("gain")
    at._redraw()
    assert at._sc_plot is not None, "scatter blanked by the failing testbench"
    assert len(at._scatter_df) == 4

    # Corner Yield Matrix reports the healthy testbench rather than a flat 0 %.
    at.mode_combo.blockSignals(True)
    at.mode_combo.setCurrentText("Corner Yield Matrix")
    at.mode_combo.blockSignals(False)
    at._apply_mode_visibility()
    at._redraw()
    title = at.canvas.figure.axes[0].get_title()
    assert "tb_ac" in title and "excluded" in title


def test_generate_reports_button(window, monkeypatch, tmp_path):
    """The button renders the datasheet's reports for whatever is loaded."""
    import pandas as pd
    from PySide6.QtWidgets import QMessageBox
    from chipify import settings
    from chipify.reports import PlotSpec, ReportsConfig

    seen = {}
    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: seen.setdefault("info", a[-1]))
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: seen.setdefault("warn", a[-1]))

    # No data loaded -> warns instead of raising.
    window.generate_reports()
    assert "warn" in seen

    seen.clear()
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.reports = ReportsConfig(
                formats=["png"],
                plots=[PlotSpec("histogram", options={"param": "gain"})],
            )

    window.show_results(_sample_df(), _Stim(), switch_tab=False)
    window.generate_reports()
    written = list((tmp_path / "reports").rglob("*.png"))
    assert written, "the button produced no figure"
    assert "info" in seen and "1 file(s)" in seen["info"]


def _alpha_loaded_beta_without_runs(window, monkeypatch, tmp_path):
    """alpha.yaml has one saved run and is selected; beta.yaml has none."""
    from chipify import run_meta, settings

    ds_dir = tmp_path / "datasheets"
    ds_dir.mkdir()
    for name in ("alpha", "beta"):
        (ds_dir / f"{name}.yaml").write_text(
            "parameters:\n  temp: [27]\n"
            "tests:\n  tb_x:\n    gain: {min: 9.0, max: 11.0}\n", encoding="utf-8")
    hist = tmp_path / "out" / "history" / "run_20260101_000000.csv"
    hist.parent.mkdir(parents=True)
    _sample_df().to_csv(hist, index=False)
    run_meta.write_meta(hist, yaml_name="alpha.yaml")
    monkeypatch.setattr(settings, "IN_DIR", str(ds_dir))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))

    window.set_active_datasheet("alpha.yaml")
    assert window.app_state.current_stim.yaml_path.endswith("alpha.yaml")


def test_switching_datasheets_does_not_keep_the_previous_results(
    window, monkeypatch, tmp_path,
):
    """alpha's run stayed on screen under beta's name."""
    _alpha_loaded_beta_without_runs(window, monkeypatch, tmp_path)

    window.datasheet_combo.setCurrentText("beta.yaml")
    window._on_datasheet_changed("beta.yaml")
    assert window.app_state.current_df is None
    assert window.app_state.current_stim is None

    window.datasheet_combo.setCurrentText("alpha.yaml")
    window._on_datasheet_changed("alpha.yaml")
    assert len(window.app_state.current_df) == len(_sample_df())
    assert window.app_state.current_stim.yaml_path.endswith("alpha.yaml")


def test_a_batch_run_shows_up_in_the_history_and_loads(window, monkeypatch, tmp_path):
    """--batch keeps runs under out/<stem>/history, where the GUI never looked."""
    from chipify import run_meta, settings

    ds_dir = tmp_path / "datasheets"
    ds_dir.mkdir()
    (ds_dir / "alpha.yaml").write_text(
        "parameters:\n  temp: [27]\ntests:\n  tb_x:\n    gain: {min: 9.0, max: 11.0}\n",
        encoding="utf-8")
    hist = tmp_path / "out" / "alpha" / "history" / "run_20260101_000000.csv"
    hist.parent.mkdir(parents=True)
    _sample_df().to_csv(hist, index=False)
    run_meta.write_meta(hist, yaml_name="alpha.yaml")
    monkeypatch.setattr(settings, "IN_DIR", str(ds_dir))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))

    window.set_active_datasheet("alpha.yaml")
    assert window.history_combo.itemText(0) == "alpha/run_20260101_000000.csv"
    assert len(window.app_state.current_df) == len(_sample_df())


def test_reports_name_the_datasheet_of_the_loaded_run(window, monkeypatch, tmp_path):
    """A report paired the selected datasheet's path with the loaded run's
    tests. The selection can still change without a reload (the rescan button
    resets the combo), so the report follows the results."""
    from PySide6.QtWidgets import QMessageBox
    from chipify import report_service

    _alpha_loaded_beta_without_runs(window, monkeypatch, tmp_path)
    window.datasheet_combo.setCurrentText("beta.yaml")      # no reload

    seen = {}

    def fake_generate(df, stim, yaml_path, out_dir, **_kw):
        seen["yaml"] = yaml_path
        raise RuntimeError("stop here")

    monkeypatch.setattr(report_service, "generate_reports", fake_generate)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    window._run_report_job()
    assert seen["yaml"].endswith("alpha.yaml")


def test_pdf_export_is_not_a_separate_path(window):
    """The PDF button was a duplicate of the report job; it must stay gone."""
    assert not hasattr(window, "export_pdf")
    assert not hasattr(window, "btn_pdf")
    assert hasattr(window, "_run_report_job")


_DATASHEET = (
    "parameters:\n"
    "  temp: [-40, 27, 100]\n"
    "tests:\n"
    "  tb:\n"
    "    gain: {min: 9, max: 11}\n"
    "    pm: {min: 45}\n"
)


def _open_editor_on(window, tmp_path, monkeypatch, text):
    """Load *text* as the editor's datasheet and return (editor, path)."""
    import yaml
    from chipify import settings

    ds_dir = tmp_path / "datasheets"
    ds_dir.mkdir(exist_ok=True)
    ds = ds_dir / "d.yaml"
    ds.write_text(text, encoding="utf-8")
    monkeypatch.setattr(settings, "IN_DIR", str(ds_dir))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))

    editor = window.editor_tab
    editor.current_yaml_path = str(ds)
    editor.current_yaml_data = yaml.safe_load(text)
    editor.raw_text = text
    editor.mode_combo.setCurrentText("Raw YAML")
    editor.raw_editor.setPlainText(text)
    return editor, ds


def test_description_field_round_trips_through_the_datasheet(window, tmp_path, monkeypatch):
    """The datasheet's description is editable from the form, like the rest."""
    import yaml
    from chipify.util import Stimuli

    editor, ds = _open_editor_on(window, tmp_path, monkeypatch, _DATASHEET)
    editor.mode_combo.blockSignals(True)
    editor.mode_combo.setCurrentText("Form View")
    editor.mode_combo.blockSignals(False)
    editor._on_mode_change()
    assert editor.desc_edit.text() == ""

    editor.desc_edit.setText("loop gain and phase margin")
    editor._save()
    saved = yaml.safe_load(ds.read_text(encoding="utf-8"))
    assert list(saved)[0] == "description"
    assert Stimuli(ds).description == "loop gain and phase margin"

    editor.desc_edit.setText("")
    editor._save()
    assert "description" not in yaml.safe_load(ds.read_text(encoding="utf-8"))


def _form_editor(window, tmp_path, monkeypatch, text, name="d.yaml"):
    """Open *text* in the window's editor the way the user does (Form view)."""
    from chipify import settings

    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))
    ds = tmp_path / name
    ds.write_text(text, encoding="utf-8")
    window.set_active_datasheet(name)
    assert window.editor_tab.current_yaml_path == str(ds)
    return window.editor_tab, ds


def test_reports_tab_round_trips_through_the_datasheet(window, tmp_path, monkeypatch):
    """Build a reports: block from scratch in the Reports tab and read it back."""
    import yaml
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    panel = editor.reports_panel

    # Names come from the datasheet even though no simulation has ever run —
    # a reports: block must be buildable before the first run.
    assert panel._choices.measurements == ["gain", "pm"]
    assert panel._choices.sweeps == ["temp"]

    panel._add_plot()                       # defaults to scatter
    panel._fields["y"].setCurrentText("pm")
    panel.format_checks["png"].setChecked(True)
    panel.chk_pdf.setChecked(True)
    # The block belongs to the datasheet: the edit is unsaved until Save.
    assert editor.has_unsaved_changes()
    assert editor._save()

    block = yaml.safe_load(ds.read_text(encoding="utf-8"))
    assert set(block) == {"parameters", "tests", "reports"}   # nothing clobbered
    assert block["reports"]["pdf"] is True
    assert block["reports"]["formats"] == ["png"]
    assert block["reports"]["plots"][0]["type"] == "scatter"

    # What the form displayed is what it stored, so the block is valid to load.
    assert Stimuli(str(ds)).reports.plots[0].options["y"] == "pm"

    # Reopening shows what was saved.
    window.set_active_datasheet("d.yaml")
    assert len(editor.reports_panel._config.plots) == 1
    assert not editor.has_unsaved_changes()


def test_reports_tab_edits_are_saved_before_a_run(window, tmp_path, monkeypatch):
    import yaml

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    editor.reports_panel.chk_pdf.setChecked(True)
    assert editor.autosave_for_run(editor.current_yaml_path)
    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["reports"] == {"pdf": True}


def test_reports_tab_sets_plots_per_page(window, tmp_path, monkeypatch):
    import yaml
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    panel = editor.reports_panel
    assert panel.per_page_combo.currentText() == "1"
    panel._add_plot()
    panel.chk_pdf.setChecked(True)
    panel.per_page_combo.setCurrentText("2")
    assert editor._save()
    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["reports"]["plots_per_page"] == 2
    assert Stimuli(str(ds)).reports.plots_per_page == 2
    window.set_active_datasheet("d.yaml")
    assert editor.reports_panel.per_page_combo.currentText() == "2"


def test_reports_tab_shown_defaults_are_the_stored_ones(window, tmp_path, monkeypatch):
    """A combo shows its first item; an untouched field must still be recorded.

    Otherwise the tab would display `param: gain` and save a histogram with
    no `param` at all, which the schema then rejects on the next load.
    """
    editor, _ = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    panel = editor.reports_panel
    panel._add_plot()
    panel._on_type_changed("histogram")

    spec = panel._current()
    assert spec.options["param"] == panel._fields["param"].currentText()
    assert spec.options["param"] in ("gain", "pm")
    plot = editor.current_yaml_data["reports"]["plots"][0]
    assert plot["param"] == spec.options["param"]


def test_looking_at_a_report_plot_does_not_edit_the_datasheet(window, tmp_path, monkeypatch):
    """Filling in the values the combos show is the panel's business only."""
    # pdf: false is a value the panel would write differently (it omits it).
    text = (_DATASHEET + "reports:  # figures\n  pdf: false\n  plots:\n"
            "    - {type: histogram, param: gain}\n")
    # Another datasheet first, so that loading this one changes the tab's
    # widgets (the PDF box is unticked), which must not count as an edit.
    _form_editor(window, tmp_path, monkeypatch, _DATASHEET + "reports:\n  pdf: true\n",
                 name="other.yaml")
    editor, ds = _form_editor(window, tmp_path, monkeypatch, text)
    before = ds.read_bytes()
    editor.sections.setCurrentWidget(editor.reports_panel)
    editor.reports_panel.plot_list.setCurrentRow(0)
    assert editor.reports_panel._current().options.get("fit")   # filled in the panel
    assert not editor.has_unsaved_changes()
    assert editor.autosave_for_run(editor.current_yaml_path)
    assert ds.read_bytes() == before
    # Loading the tab wrote nothing into the document, so Save keeps the text.
    assert editor._save()
    assert ds.read_text(encoding="utf-8") == text


def test_reports_tab_offers_names_defined_in_the_other_tabs(window, tmp_path, monkeypatch):
    editor, _ = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    editor.test_vars[0]["values"][0]["alias"]._w.setText("gain_ol")
    editor.sections.setCurrentWidget(editor.reports_panel)
    measurements = editor.reports_panel._choices.measurements
    assert "gain_ol" in measurements and "gain" not in measurements


def test_reports_tab_offers_the_spectrum_windows(window, tmp_path, monkeypatch):
    """The window field is a choice of the plotter's own windows, stored as shown."""
    import yaml
    from chipify import spectrum
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    panel = editor.reports_panel
    panel._add_plot()
    panel._on_type_changed("spectrum")
    combo = panel._fields["window"]
    assert [combo.itemText(i) for i in range(combo.count())] == list(spectrum.WINDOWS)
    assert panel._current().options["window"] == spectrum.DEFAULT_WINDOW

    combo.setCurrentText("rectangular")
    panel.format_checks["png"].setChecked(True)
    assert editor._save()
    plot = yaml.safe_load(ds.read_text(encoding="utf-8"))["reports"]["plots"][0]
    assert plot["type"] == "spectrum" and plot["window"] == "rectangular"
    assert Stimuli(str(ds)).reports.plots[0].options["window"] == "rectangular"


def test_reports_tab_clearing_removes_the_block(window, tmp_path, monkeypatch):
    """Emptying the tab deletes the key rather than leaving an empty husk."""
    import yaml

    editor, ds = _form_editor(
        window, tmp_path, monkeypatch,
        "parameters:\n  temp: [27]\ntests:\n  tb:\n    gain: {min: 1}\n"
        "reports:\n  pdf: true\n")
    panel = editor.reports_panel
    assert panel._config.pdf
    panel.chk_pdf.setChecked(False)
    assert editor._save()
    assert "reports" not in yaml.safe_load(ds.read_text(encoding="utf-8"))


def test_reports_tab_shows_an_unreadable_block_instead_of_a_dialog(window, tmp_path, monkeypatch):
    text = _DATASHEET + "reports:\n  plots:\n    - {type: nonsense}\n"
    editor, _ = _form_editor(window, tmp_path, monkeypatch, text)
    panel = editor.reports_panel
    assert panel.message.isVisibleTo(panel)
    assert "could not be read" in panel.message.text()
    assert not editor.has_unsaved_changes()


def test_generate_now_renders_the_block_just_saved(window, tmp_path, monkeypatch):
    """The loaded run keeps the block it was parsed with; Generate now must
    render the one the tab just saved."""
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    window.app_state.current_df = _sample_df()
    window.app_state.current_stim = Stimuli(str(ds))   # parsed before the edit
    rendered = {}
    monkeypatch.setattr(window, "_run_report_job",
                        lambda config=None, **_k: rendered.setdefault("config", config))
    editor.reports_panel.chk_pdf.setChecked(True)
    editor.reports_panel._generate_now()
    assert rendered["config"].pdf is True
    assert not editor.has_unsaved_changes()


def _editor_with_equations(window, tmp_path, monkeypatch, body):
    """Open the editor on a datasheet and return its equations panel."""
    import yaml
    from chipify import settings

    ds_dir = tmp_path / "datasheets"
    ds_dir.mkdir(exist_ok=True)
    ds = ds_dir / "d.yaml"
    ds.write_text(body, encoding="utf-8")
    monkeypatch.setattr(settings, "IN_DIR", str(ds_dir))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))

    editor = window.editor_tab
    editor.current_yaml_path = str(ds)
    editor.current_yaml_data = yaml.safe_load(body)
    editor.raw_text = body
    editor.mode_combo.setCurrentText("Raw YAML")
    editor.raw_editor.setPlainText(body)
    panel = editor.equations_panel
    panel.reload()
    return panel, ds


_TWO_EQUATIONS = (
    "parameters:\n  temp: [27]\n"
    "tests:\n  tb:\n    gain: {min: 1}\n"
    "equations:\n  vd_tr: outp-outn\n  gain_x2: gain * 2\n"
)


def test_removing_an_equation_persists_without_pressing_apply(window, tmp_path, monkeypatch):
    """Deleting used to revert: the row vanished but the file kept the entry.

    reload() then put it straight back, so the equation could not be deleted.
    """
    import yaml

    panel, ds = _editor_with_equations(window, tmp_path, monkeypatch, _TWO_EQUATIONS)
    assert panel.table.rowCount() == 2

    panel.table.selectRow(0)
    panel._remove_selected()

    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["equations"] == {
        "gain_x2": "gain * 2"}
    panel.reload()
    assert [panel.table.item(r, 0).text()
            for r in range(panel.table.rowCount())] == ["gain_x2"]


def test_removing_the_last_equation_drops_the_key(window, tmp_path, monkeypatch):
    import yaml

    panel, ds = _editor_with_equations(
        window, tmp_path, monkeypatch,
        "parameters:\n  temp: [27]\ntests:\n  tb:\n    gain: {min: 1}\n"
        "equations:\n  vd_tr: outp-outn\n")
    panel.table.selectRow(0)
    panel._remove_selected()
    assert "equations" not in yaml.safe_load(ds.read_text(encoding="utf-8"))
    panel.reload()
    assert panel.table.rowCount() == 0


def test_remove_with_no_selection_says_so(window, tmp_path, monkeypatch):
    """It used to do nothing at all, with no message — it just looked broken."""
    panel, _ = _editor_with_equations(window, tmp_path, monkeypatch, _TWO_EQUATIONS)
    panel.table.clearSelection()
    panel.table.setCurrentCell(-1, -1)

    panel._remove_selected()
    assert panel.table.rowCount() == 2
    assert "select" in panel.log.toPlainText().lower()


def test_remove_falls_back_to_the_focused_row(window, tmp_path, monkeypatch):
    """A row the user has clicked into counts as chosen."""
    panel, _ = _editor_with_equations(window, tmp_path, monkeypatch, _TWO_EQUATIONS)
    panel.table.clearSelection()
    panel.table.setCurrentCell(1, 0)

    panel._remove_selected()
    assert [panel.table.item(r, 0).text()
            for r in range(panel.table.rowCount())] == ["vd_tr"]


def test_removing_a_transient_equation_leaves_the_scalar_block(window, tmp_path,
                                                               monkeypatch):
    import yaml

    panel, ds = _editor_with_equations(
        window, tmp_path, monkeypatch,
        "parameters:\n  temp: [27]\ntests:\n  tb:\n    gain: {min: 1}\n"
        "equations:\n  vd_tr: outp-outn\n"
        "transient_equations:\n  out_d: outp-outn\n")

    panel.mode_combo.setCurrentText("Transient")
    panel.reload()
    panel.table.selectRow(0)
    panel._remove_selected()

    data = yaml.safe_load(ds.read_text(encoding="utf-8"))
    assert "transient_equations" not in data
    assert data["equations"] == {"vd_tr": "outp-outn"}      # untouched


def test_unsaved_edits_are_reported_when_a_reload_discards_them(window, tmp_path,
                                                                monkeypatch):
    """Editing then reloading used to revert in complete silence."""
    from PySide6.QtWidgets import QTableWidgetItem

    panel, _ = _editor_with_equations(window, tmp_path, monkeypatch, _TWO_EQUATIONS)
    panel.table.setItem(0, 1, QTableWidgetItem("gain * 999"))
    assert panel._dirty

    panel.reload()
    assert not panel._dirty
    assert "unsaved" in panel.log.toPlainText().lower()


def test_reload_alone_does_not_mark_the_table_dirty(window, tmp_path, monkeypatch):
    """Programmatic population must not look like a user edit."""
    panel, _ = _editor_with_equations(window, tmp_path, monkeypatch, _TWO_EQUATIONS)
    assert not panel._dirty
    panel.reload()
    assert not panel._dirty
    assert "unsaved" not in panel.log.toPlainText().lower()


def _select_datasheet(window, monkeypatch, path) -> None:
    """Point the window's read-only current_yaml_path property at *path*."""
    monkeypatch.setattr(type(window), "current_yaml_path",
                        property(lambda self: str(path)))


def test_equations_tab_applies_derived_column(window, monkeypatch, tmp_path):
    from chipify import app_config
    store = {"custom_equations": []}
    monkeypatch.setattr(app_config, "load_config", lambda: dict(store))
    monkeypatch.setattr(app_config, "save_config", lambda cfg: store.update(cfg))

    # Equations are stored in the datasheet, so the panel needs one selected.
    ds = tmp_path / "ds.yaml"
    ds.write_text(
        "parameters:\n  temp: [27]\n"
        "tests:\n  tb_x:\n    gain:\n      min: 9.0\n      max: 11.0\n",
        encoding="utf-8",
    )
    _select_datasheet(window, monkeypatch, ds)
    window.editor_tab.load_datasheet()

    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    eq = window.equations_tab
    eq.mode_combo.setCurrentText("Scalar")
    eq._append_row("gain2", "gain * 2")
    eq._apply()

    df = window.app_state.current_df
    assert "gain2" in df.columns
    assert df["gain2"].iloc[0] == df["gain"].iloc[0] * 2
    assert "gain2" in window.app_state.derived_cols
    # Derived column shows up as a histogram parameter option.
    assert window.histogram_tab.param_combo.findText("gain2") >= 0
    # And it was persisted into the datasheet YAML.
    assert "gain2" in ds.read_text(encoding="utf-8")


def _equations_panel_with_gain2(window, monkeypatch, tmp_path):
    """Results loaded and the scalar equation gain2 = gain * 2 applied."""
    from chipify import app_config
    store = {"custom_equations": []}
    monkeypatch.setattr(app_config, "load_config", lambda: dict(store))
    monkeypatch.setattr(app_config, "save_config", lambda cfg: store.update(cfg))
    ds = tmp_path / "ds.yaml"
    ds.write_text(
        "parameters:\n  temp: [27]\n"
        "tests:\n  tb_x:\n    gain:\n      min: 9.0\n      max: 11.0\n",
        encoding="utf-8",
    )
    _select_datasheet(window, monkeypatch, ds)
    window.editor_tab.load_datasheet()
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    eq = window.equations_tab
    eq.mode_combo.setCurrentText("Scalar")
    eq._append_row("gain2", "gain * 2")
    eq._apply()
    assert "gain2" in window.app_state.current_df.columns
    return eq


def test_history_run_is_graded_against_the_current_limits(window, monkeypatch, tmp_path):
    """A reloaded run kept its archived pass flags while the table showed the
    datasheet's current limits: 10.2 under a max of 10.1 read PASS."""
    from chipify import settings
    from chipify.uikit.services import measurements as meas

    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    (tmp_path / "history").mkdir()
    saved = _sample_df()
    saved["gain_pass"] = True                     # graded under a wider max
    saved.to_csv(tmp_path / "history" / "run_20260101_000000.csv", index=False)
    ds = tmp_path / "ds.yaml"
    ds.write_text("parameters:\n  temp: [27]\n"
                  "tests:\n  tb_x:\n    gain: {min: 9.0, max: 10.1}\n",
                  encoding="utf-8")
    _select_datasheet(window, monkeypatch, ds)

    window.history_controller.on_select("run_20260101_000000.csv", switch_tab=False)

    df = window.app_state.current_df
    assert list(df["gain_pass"]) == [True, False, False, True]
    row = meas.measurement_rows(df, window.app_state.current_stim)[0]
    assert row.status == meas.STATUS_FAIL and row.fail_n == 2


def test_removed_equation_takes_its_column_with_it(window, monkeypatch, tmp_path):
    """Removing an equation cleared the derived-name list but its column stayed
    in the results, still offered to every plot."""
    eq = _equations_panel_with_gain2(window, monkeypatch, tmp_path)
    eq.table.selectRow(0)
    eq._remove_selected()

    assert "gain2" not in window.app_state.current_df.columns
    assert window.app_state.derived_cols == []
    assert window.histogram_tab.param_combo.findText("gain2") < 0


def test_equation_whose_new_expression_fails_drops_its_old_column(
    window, monkeypatch, tmp_path,
):
    eq = _equations_panel_with_gain2(window, monkeypatch, tmp_path)
    eq.table.item(0, 1).setText("no_such_column * 2")
    eq._apply()

    assert "gain2" not in window.app_state.current_df.columns
    # The measured columns themselves survive the re-application.
    assert list(window.app_state.current_df["gain"]) == list(_sample_df()["gain"])


def test_deferred_runs_on_next_tick(qt_app):
    """`deferred` must not run inline (so a combo popup can close first)."""
    from chipify.gui_qt.widgets.helpers import deferred
    calls = []
    slot = deferred(lambda x: calls.append(x))
    slot(42)
    assert calls == []                      # not synchronous
    for _ in range(10):
        qt_app.processEvents()
        if calls:
            break
    assert calls == [42]                    # ran on a later event-loop tick


def test_qss_excludes_complex_widgets_and_palette_builds(qt_app):
    """QComboBox/QSpinBox must be themed via the palette, not QSS, so their
    sub-controls (popups, spin arrows) keep working under Fusion."""
    from PySide6.QtGui import QColor, QPalette
    from chipify.gui_qt import theme
    for mode in theme.available_themes():
        qss = theme.build_qss(mode)
        assert "QComboBox" not in qss
        assert "QSpinBox" not in qss
        pal = theme.build_palette(mode)
        assert pal.color(QPalette.Base) == QColor(theme.palette(mode)["input_bg"])


def test_compact_combo_bounds_width(qt_app):
    """A compact combo must not widen to its longest item (Wayland surface
    overflow regression)."""
    from PySide6.QtWidgets import QComboBox
    from chipify.gui_qt.widgets.helpers import compact_combo
    combo = QComboBox()
    compact_combo(combo, length=8)
    combo.addItem("x")
    combo.addItem("a really really really long history run label.csv")
    assert combo.sizeHint().width() < 220


def test_datasheet_editor_loads_and_saves(qt_app, tmp_path, monkeypatch):
    import yaml as _yaml

    from chipify import settings
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    ds = tmp_path / "demo.yaml"
    ds.write_text(
        "parameters:\n  temp: [27, 85]\n"
        "tests:\n  tb_sf:\n    gain:\n      min: 0.8\n      max: 1.0\n",
        encoding="utf-8",
    )

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("demo.yaml")
        ed = win.editor_tab
        assert ed.current_yaml_path == str(ds)
        # Form populated from the file.
        assert any(v["key"].get() == "temp" for v in ed.param_vars)
        assert ed.test_vars and ed.test_vars[0]["tb_name"].get() == "tb_sf"

        # Edit a measurement bound, set an optional unit, and pick a per-testbench
        # engine, then save.
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        ed.test_vars[0]["values"][0]["unit"]._w.setText("V")
        ed.test_vars[0]["engine"]._w.setCurrentText("vacask")
        ed._save()
        reloaded = _yaml.safe_load(ds.read_text())
        assert reloaded["tests"]["tb_sf"]["gain"]["max"] == 1.5
        assert reloaded["tests"]["tb_sf"]["gain"]["unit"] == "V"
        assert reloaded["tests"]["tb_sf"]["engine"] == "vacask"
    finally:
        win.close()


def test_autosave_for_run_persists_unsaved_edits(qt_app, tmp_path, monkeypatch):
    import yaml as _yaml

    from chipify import settings
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    ds = tmp_path / "demo.yaml"
    ds.write_text(
        "parameters:\n  temp: [27]\n"
        "tests:\n  tb_sf:\n    gain:\n      min: 0.8\n      max: 1.0\n",
        encoding="utf-8",
    )

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("demo.yaml")
        ed = win.editor_tab
        # Edit a bound in the form but do NOT click Save.
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("2.5")
        # Starting a run autosaves the editor's current state.
        assert ed.autosave_for_run(ed.current_yaml_path) is True
        reloaded = _yaml.safe_load(ds.read_text())
        assert reloaded["tests"]["tb_sf"]["gain"]["max"] == 2.5
    finally:
        win.close()


def test_autosave_for_run_cancels_on_invalid_yaml(qt_app, tmp_path, monkeypatch):
    from chipify import settings
    from chipify.gui_qt.tabs import editor_tab as _et
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    monkeypatch.setattr(_et.QMessageBox, "critical", lambda *a, **k: None)
    ds = tmp_path / "demo.yaml"
    original = "parameters:\n  temp: [27]\ntests:\n  tb_sf:\n    gain:\n      min: 0.8\n"
    ds.write_text(original, encoding="utf-8")

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("demo.yaml")
        ed = win.editor_tab
        # Switch to the raw view, then type invalid YAML there.
        ed.mode_combo.setCurrentText("Raw YAML")
        ed._on_mode_change()
        ed.raw_editor.setPlainText("parameters: [unbalanced")
        # Run must be canceled and the file left untouched.
        assert ed.autosave_for_run(ed.current_yaml_path) is False
        assert ds.read_text() == original
    finally:
        win.close()


_LOSSY = (
    "# Load sweep\n"
    "parameters:\n  cload: [1.0e-14, 5.0e-14]  # F\n"
    "tests:\n  tb:\n    freq:\n      min: 2.1e9\n      unit: Hz\n"
)


@pytest.mark.parametrize("mode", ["Form View", "Raw YAML"])
def test_autosave_for_run_leaves_an_untouched_datasheet_alone(
        qt_app, tmp_path, monkeypatch, mode):
    """The form's round trip changes this datasheet (comments dropped,
    1.0e-14 written as 1e-14, which loads back as a string), so the pre-run
    save used to rewrite it on every Run although nothing was edited."""
    from chipify import settings
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    ds = tmp_path / "lossy.yaml"
    ds.write_bytes(_LOSSY.replace("\n", "\r\n").encode("utf-8"))
    before = ds.read_bytes()

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("lossy.yaml")
        ed = win.editor_tab
        ed.mode_combo.setCurrentText(mode)
        ed._on_mode_change()
        assert ed.autosave_for_run(ed.current_yaml_path) is True
        assert ds.read_bytes() == before
        # An edit is still saved before the run.
        if mode == "Form View":
            ed.desc_edit.setText("edited")
        else:
            ed.raw_editor.setPlainText(_LOSSY.replace("2.1e9", "3.0e9"))
        assert ed.autosave_for_run(ed.current_yaml_path) is True
        assert ds.read_bytes() != before
    finally:
        win.close()


def test_new_datasheet_dialog_offers_blank_and_existing(qt_app):
    from PySide6.QtWidgets import QDialogButtonBox
    from chipify.gui_qt.widgets.new_datasheet_dialog import (
        BLANK_TEMPLATE, NewDatasheetDialog)
    dlg = NewDatasheetDialog(None, ["ac.yaml", "mismatch.yaml"])
    items = [dlg.source_combo.itemText(i) for i in range(dlg.source_combo.count())]
    assert items == [BLANK_TEMPLATE, "ac.yaml", "mismatch.yaml"]
    assert dlg.source() is None                     # blank is the default
    ok = dlg._buttons.button(QDialogButtonBox.Ok)
    assert not ok.isEnabled()                       # no name, no OK
    dlg.name_edit.setText("  quick  ")
    assert ok.isEnabled() and dlg.name() == "quick"
    dlg.source_combo.setCurrentText("mismatch.yaml")
    assert dlg.source() == "mismatch.yaml"


def test_new_datasheet_from_existing_copies_and_selects_it(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from chipify import settings
    from chipify.gui_qt.widgets import new_datasheet_dialog as _nd
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    original = ("# sign-off: 500 seeds\n"
                "parameters:\n  seed: range(500)\n"
                "tests:\n  tb_ota:\n    vos:\n      max: 0.002\n")
    (tmp_path / "mismatch.yaml").write_text(original, encoding="utf-8")
    (tmp_path / "ac.yaml").write_text(
        "parameters:\n  temp: [27]\ntests:\n  tb_ac:\n    gain:\n      min: 40\n",
        encoding="utf-8")

    def _pick_mismatch(self):
        self.name_edit.setText("mismatch_quick")
        self.source_combo.setCurrentText("mismatch.yaml")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(_nd.NewDatasheetDialog, "exec", _pick_mismatch)

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("ac.yaml")
        win.editor_tab._action_new()
        copy = tmp_path / "mismatch_quick.yaml"
        assert copy.read_text(encoding="utf-8") == original
        # The copy is now the selected datasheet, open in the editor.
        assert win.datasheet_combo.currentText() == "mismatch_quick.yaml"
        assert win.editor_tab.current_yaml_path == str(copy)
        assert win.editor_tab.raw_editor.toPlainText() == original
    finally:
        win.close()


def test_new_datasheet_blank_still_uses_template(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from chipify import settings
    from chipify.gui_qt.widgets import new_datasheet_dialog as _nd
    from chipify.uikit.services.yaml_editor_service import new_datasheet_template
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))

    def _blank(self):
        self.name_edit.setText("fresh")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(_nd.NewDatasheetDialog, "exec", _blank)

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.editor_tab._action_new()
        assert (tmp_path / "fresh.yaml").read_text(encoding="utf-8") \
            == new_datasheet_template()
        assert win.datasheet_combo.currentText() == "fresh.yaml"
    finally:
        win.close()


_DS_A = ("# keep this comment\n"
         "parameters:\n  temp: [27]\n"
         "tests:\n  tb_sf:\n    gain:\n      min: 0.8\n      max: 1.0\n")
_DS_B = "parameters:\n  temp: [85]\ntests:\n  tb_b:\n    v:\n      max: 2.0\n"


def _editor_on_a_with_b(tmp_path, monkeypatch, answer=None):
    """A window editing a.yaml next to b.yaml; QMessageBox.question answers
    *answer* and records the call (None: fail if the prompt appears)."""
    from chipify import settings
    from chipify.gui_qt.tabs import editor_tab as _et
    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    (tmp_path / "a.yaml").write_text(_DS_A, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(_DS_B, encoding="utf-8")
    asked: list = []

    def _question(*a, **k):
        assert answer is not None, "unexpected unsaved-changes prompt"
        asked.append(a[2])
        return answer
    monkeypatch.setattr(_et.QMessageBox, "question", _question)
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    win.set_active_datasheet("a.yaml")
    return win, asked


def _pick(win, name):
    """What choosing *name* in the selector does: the combo moves first."""
    win.datasheet_combo.setCurrentText(name)
    win._on_datasheet_changed(name)


def test_switch_with_unsaved_edits_cancel_keeps_them(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Cancel)
    try:
        ed = win.editor_tab
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        _pick(win, "b.yaml")
        assert asked and "a.yaml" in asked[0]
        assert ed.current_yaml_path == str(tmp_path / "a.yaml")
        assert ed.test_vars[0]["values"][0]["vmax"].get() == "1.5"   # edit kept
        assert win.datasheet_combo.currentText() == "a.yaml"         # selector back
        assert (tmp_path / "a.yaml").read_text(encoding="utf-8") == _DS_A
    finally:
        win.close()


def test_switch_with_unsaved_edits_discard_loads_other(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Discard)
    try:
        win.editor_tab.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        _pick(win, "b.yaml")
        assert asked
        assert win.editor_tab.current_yaml_path == str(tmp_path / "b.yaml")
        assert (tmp_path / "a.yaml").read_text(encoding="utf-8") == _DS_A
    finally:
        win.close()


def test_switch_with_unsaved_edits_save_writes_them(qt_app, tmp_path, monkeypatch):
    import yaml as _yaml
    from PySide6.QtWidgets import QMessageBox
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Save)
    try:
        win.editor_tab.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        _pick(win, "b.yaml")
        assert asked
        saved = _yaml.safe_load((tmp_path / "a.yaml").read_text(encoding="utf-8"))
        assert saved["tests"]["tb_sf"]["gain"]["max"] == 1.5
        assert win.editor_tab.current_yaml_path == str(tmp_path / "b.yaml")
    finally:
        win.close()


def test_switch_stays_when_the_save_fails(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from chipify.gui_qt.tabs import editor_tab as _et
    win, _ = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Save)
    monkeypatch.setattr(_et.QMessageBox, "critical", lambda *a, **k: None)
    try:
        ed = win.editor_tab
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")

        def _fail():
            raise OSError("disk full")
        monkeypatch.setattr(ed, "_compute_save_text", _fail)
        _pick(win, "b.yaml")
        assert ed.current_yaml_path == str(tmp_path / "a.yaml")
        assert win.datasheet_combo.currentText() == "a.yaml"
    finally:
        win.close()


def test_switch_without_edits_does_not_ask(qt_app, tmp_path, monkeypatch):
    win, _ = _editor_on_a_with_b(tmp_path, monkeypatch, answer=None)
    try:
        ed = win.editor_tab
        # Mode switches convert the content but are not edits.
        ed.mode_combo.setCurrentText("Raw YAML")
        ed._on_mode_change()
        ed.mode_combo.setCurrentText("Form View")
        ed._on_mode_change()
        _pick(win, "b.yaml")
        assert ed.current_yaml_path == str(tmp_path / "b.yaml")
    finally:
        win.close()


def test_form_round_trip_alone_is_not_an_edit(qt_app, tmp_path, monkeypatch):
    """The form turns a sweep value 1.0e-14 into the string '1e-14' and a
    bound written 2.1e9 (a string to YAML 1.1) into a float; comparing against
    the file flagged such datasheets right after loading (found in 3 of 150
    real datasheets)."""
    win, _ = _editor_on_a_with_b(tmp_path, monkeypatch, answer=None)
    try:
        (tmp_path / "c.yaml").write_text(
            "parameters:\n  cload: [1.0e-14, 5.0e-14]\n"
            "tests:\n  tb:\n    freq:\n      min: 2.1e9\n      unit: Hz\n",
            encoding="utf-8")
        win.set_active_datasheet("c.yaml")
        ed = win.editor_tab
        assert not ed.has_unsaved_changes()
        ed.mode_combo.setCurrentText("Raw YAML")
        ed._on_mode_change()
        assert not ed.has_unsaved_changes()
        _pick(win, "b.yaml")                       # no prompt
        assert ed.current_yaml_path == str(tmp_path / "b.yaml")
    finally:
        win.close()


def test_raw_edits_count_and_survive_a_mode_switch(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Cancel)
    try:
        ed = win.editor_tab
        ed.mode_combo.setCurrentText("Raw YAML")
        ed._on_mode_change()
        assert not ed.has_unsaved_changes()
        ed.raw_editor.setPlainText(_DS_A.replace("max: 1.0", "max: 3.0"))
        assert ed.has_unsaved_changes()
        ed.mode_combo.setCurrentText("Form View")
        ed._on_mode_change()
        assert ed.has_unsaved_changes()            # still unsaved after the switch
        _pick(win, "b.yaml")
        assert asked and ed.current_yaml_path == str(tmp_path / "a.yaml")
    finally:
        win.close()


def test_saving_clears_the_unsaved_state(qt_app, tmp_path, monkeypatch):
    win, _ = _editor_on_a_with_b(tmp_path, monkeypatch, answer=None)
    try:
        ed = win.editor_tab
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        assert ed.has_unsaved_changes()
        ed._save()
        assert not ed.has_unsaved_changes()
        ed.test_vars[0]["values"][0]["vmax"]._w.setText("1.7")
        assert ed.autosave_for_run(ed.current_yaml_path)
        assert not ed.has_unsaved_changes()
        _pick(win, "b.yaml")                       # no prompt
    finally:
        win.close()


def test_new_from_the_open_datasheet_can_save_its_edits_first(qt_app, tmp_path, monkeypatch):
    import yaml as _yaml
    from PySide6.QtWidgets import QDialog, QMessageBox
    from chipify.gui_qt.widgets import new_datasheet_dialog as _nd
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Save)

    def _copy_a(self):
        self.name_edit.setText("a_quick")
        self.source_combo.setCurrentText("a.yaml")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(_nd.NewDatasheetDialog, "exec", _copy_a)
    try:
        win.editor_tab.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        win.editor_tab._action_new()
        assert asked
        copy = _yaml.safe_load((tmp_path / "a_quick.yaml").read_text(encoding="utf-8"))
        assert copy["tests"]["tb_sf"]["gain"]["max"] == 1.5
        assert win.editor_tab.current_yaml_path == str(tmp_path / "a_quick.yaml")
    finally:
        win.close()


def test_new_cancelled_at_the_prompt_creates_nothing(qt_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QMessageBox
    from chipify.gui_qt.widgets import new_datasheet_dialog as _nd
    win, asked = _editor_on_a_with_b(tmp_path, monkeypatch, QMessageBox.Cancel)

    def _blank(self):
        self.name_edit.setText("fresh")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(_nd.NewDatasheetDialog, "exec", _blank)
    try:
        win.editor_tab.test_vars[0]["values"][0]["vmax"]._w.setText("1.5")
        win.editor_tab._action_new()
        assert asked
        assert not (tmp_path / "fresh.yaml").exists()
        assert win.editor_tab.current_yaml_path == str(tmp_path / "a.yaml")
        assert win.editor_tab.test_vars[0]["values"][0]["vmax"].get() == "1.5"
    finally:
        win.close()


def test_run_summary_updates(window):
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    assert window.sum_samples.text() == "4"
    assert window.sum_valid.text() == "4"
    assert "%" in window.sum_yield.text()      # yield rendered


def test_font_size_setting_persists_and_applies(window, monkeypatch):
    from chipify import app_config
    from chipify.gui_qt.widgets.settings_dialog import SettingsDialog
    store = {"theme": "night", "font_size": 13}
    monkeypatch.setattr(app_config, "load_config", lambda: dict(store))
    monkeypatch.setattr(app_config, "save_config", lambda cfg: store.update(cfg))

    dlg = SettingsDialog(window)
    dlg.font_spin.setValue(16)
    dlg._save()
    assert store["font_size"] == 16


def test_dashboard_histogram_has_compare(qt_app, monkeypatch):
    from chipify import app_config
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)
    from chipify.gui_qt.multiplot_window import PlotCell
    cell = PlotCell(AppState_for_cell(), lambda: _night_theme(), lambda _c: None)
    try:
        cell.mode_combo.setCurrentText("Histogram")
        cell._apply_mode_visibility()
        # group, fit (dist), compare and zoom are all available for histogram cells.
        assert cell.compare_combo.isVisibleTo(cell)
        assert cell.group_combo.isVisibleTo(cell)
        assert cell.dist_combo.isVisibleTo(cell)
        assert cell.zoom_check.isVisibleTo(cell)
        assert "compare" in cell.get_config()
        assert "zoom" in cell.get_config()
        # Zoom round-trips through config.
        cell.apply_config({"mode": "Histogram", "zoom": True})
        assert cell.zoom_check.isChecked()
    finally:
        cell.deleteLater()


def _night_theme():
    from chipify.gui_qt import theme
    return theme.plot_theme("night")


def AppState_for_cell():
    from chipify.uikit.state import AppState
    return AppState()


def test_apply_theme_switches_palette(window):
    window.apply_theme("light")
    assert window.theme_name == "light"
    assert window.plot_theme()["bg"] == "white"


def test_settings_dialog_saves_and_applies_theme(window, monkeypatch):
    from chipify import app_config
    from chipify.gui_qt.widgets.settings_dialog import SettingsDialog
    store = {"theme": "night", "simulator_engine": "ngspice"}
    monkeypatch.setattr(app_config, "load_config", lambda: dict(store))
    monkeypatch.setattr(app_config, "save_config", lambda cfg: store.update(cfg))

    dlg = SettingsDialog(window)
    dlg.theme_combo.setCurrentText("dark")
    dlg.engine_combo.setCurrentText("vacask")
    dlg._save()

    assert store["theme"] == "dark"
    assert store["simulator_engine"] == "vacask"
    assert window.theme_name == "dark"


def test_left_panel_actions_exist(window):
    for attr in ("btn_settings", "btn_reports", "btn_open_folder", "btn_annotate",
                 "btn_multiplot"):
        assert hasattr(window, attr)


def test_multiplot_dashboard(window, monkeypatch):
    from chipify import app_config
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)

    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    from chipify.gui_qt.multiplot_window import MultiPlotWindow
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        assert len(mp._cells) == 1            # one default cell when none saved
        cell = mp._cells[0]
        cell.mode_combo.setCurrentText("Histogram")
        mp.refresh_all()
        assert cell.canvas.figure.axes

        mp._add_cell({"mode": "Scatter Plot"})
        assert len(mp._cells) == 2
        assert mp._cells[1].get_config()["mode"] == "Scatter Plot"
    finally:
        mp.close()


class _SweepStim:
    """Stim with swept input parameters and two measurements."""

    def __init__(self):
        self.tests = [_FakeTest([_FakeVal("gain", 9.0, 11.0),
                                 _FakeVal("bw", 1e6, None)])]
        self.params = {"temp": [-40, 27, 85], "vdd": [1.7, 1.8, 1.9]}


def _sweep_df():
    return pd.DataFrame({
        "temp": [-40, 27, 85] * 3,
        "vdd": [1.7] * 3 + [1.8] * 3 + [1.9] * 3,
        "gain": [10.0 + i * 0.05 for i in range(9)],
        "bw": [2e6 + i * 1e4 for i in range(9)],
        "gain_pass": [True] * 9,
        "bw_pass": [True] * 9,
        "sim_error": ["None"] * 9,
    })


def test_multiplot_cells_fit_viewport(qt_app, window, monkeypatch):
    """Regression: right-column cells were pushed past the viewport because a
    single controls row gave each cell an ~830px minimum width."""
    from PySide6.QtWidgets import QScrollArea

    from chipify import app_config
    monkeypatch.setattr(app_config, "load_config", lambda: {})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)

    window.show_results(_sweep_df(), _SweepStim(), switch_tab=False)
    from chipify.gui_qt.multiplot_window import MultiPlotWindow
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        while len(mp._cells) < 4:
            mp._add_cell()
        mp.resize(1100, 800)
        mp.show()
        qt_app.processEvents()
        viewport = mp.findChild(QScrollArea).viewport()

        for ncols in (2, 3, 4):
            mp.cols_spin.setValue(ncols)
            qt_app.processEvents()
            for i, cell in enumerate(mp._cells):
                right = cell.geometry().x() + cell.geometry().width()
                assert right <= viewport.width(), (
                    f"cell {i} cut off at {ncols} cols: "
                    f"right={right} viewport={viewport.width()}"
                )
    finally:
        mp.close()


def test_multiplot_restores_config_after_late_data_load(qt_app, window, monkeypatch):
    """Regression: a dashboard opened before the first data load dropped its
    saved selections (and then persisted the degraded config on close)."""
    from chipify import app_config
    saved = [{"mode": "Histogram", "param": "bw", "bins": "50"}]
    monkeypatch.setattr(app_config, "load_config",
                        lambda: {"multiplot_config": saved})
    monkeypatch.setattr(app_config, "save_config", lambda _cfg: None)

    # Open the dashboard on an empty AppState (no run loaded yet).
    from chipify.gui_qt.multiplot_window import MultiPlotWindow
    from chipify.uikit.state import AppState
    state = AppState()
    mp = MultiPlotWindow(state, window.plot_theme)
    try:
        assert mp._cells[0].param_combo.currentText() == ""

        # Data arrives later (simulation finished / history load).
        state.current_df = _sweep_df()
        state.current_stim = _SweepStim()
        state.data_changed.emit(df=state.current_df, stim=state.current_stim,
                                switch_tab=False)
        qt_app.processEvents()

        cell = mp._cells[0]
        assert cell.param_combo.currentText() == "bw"       # restored, not "gain"
        assert cell.get_config()["param"] == "bw"           # and persisted correctly
        assert cell.bins_combo.currentText() == "50"
    finally:
        mp.close()


def test_equations_panel_saves_to_datasheet_and_migrates(qt_app, window, monkeypatch, tmp_path):
    """Equations live in the datasheet: Apply writes the YAML keys and removes
    the legacy settings.json entries (hard migration)."""
    import yaml as _yaml

    from chipify import app_config
    store = {"custom_equations": [{"name": "gain_x2", "expr": "gain * 2"}]}
    monkeypatch.setattr(app_config, "load_config", lambda: dict(store))
    monkeypatch.setattr(app_config, "save_config", lambda cfg: (store.clear(), store.update(cfg)))

    ds = tmp_path / "ds.yaml"
    ds.write_text(
        "parameters:\n  temp: [27]\n"
        "tests:\n  tb_x:\n    gain:\n      min: 0.0\n",
        encoding="utf-8",
    )
    _select_datasheet(window, monkeypatch, ds)
    window.editor_tab.load_datasheet()

    panel = window.editor_tab.equations_panel
    panel.mode_combo.setCurrentText("Scalar")
    panel.reload()
    # Pre-migration: the legacy settings equation shows as the starting point.
    assert panel.table.rowCount() == 1
    assert panel.table.item(0, 0).text() == "gain_x2"

    panel._append_row("gain_half", "gain / 2")
    panel._apply()

    data = _yaml.safe_load(ds.read_text(encoding="utf-8"))
    assert data["equations"] == {"gain_x2": "gain * 2", "gain_half": "gain / 2"}
    assert "custom_equations" not in store          # migrated out of settings
    # The parsed datasheet now carries them (what show_results consumes).
    from chipify.util import Stimuli
    assert {e["name"] for e in Stimuli(str(ds)).equations} == {"gain_x2", "gain_half"}


def test_histogram_param_options_exclude_inputs(window):
    """Regression: input parameters (sweep grid) offered as histogram
    'measurements' — a distribution of an input makes no sense."""
    df, stim = _sweep_df(), _SweepStim()
    window.show_results(df, stim, switch_tab=False)

    tab = window.histogram_tab
    tab._repopulate_options(df, stim)
    items = [tab.param_combo.itemText(i) for i in range(tab.param_combo.count())]
    assert "gain" in items and "bw" in items
    assert "temp" not in items and "vdd" not in items
    # Inputs remain available as the grouping dimension.
    groups = [tab.group_combo.itemText(i) for i in range(tab.group_combo.count())]
    assert "temp" in groups

    # Same rule for dashboard plot cells; scatter X/Y keeps the inputs.
    from chipify.gui_qt.multiplot_window import PlotCell
    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        cell._populate(df, stim, ["temp", "vdd"], [])
        cell_params = [cell.param_combo.itemText(i)
                       for i in range(cell.param_combo.count())]
        assert "gain" in cell_params and "temp" not in cell_params
        xy = [cell.x_combo.itemText(i) for i in range(cell.x_combo.count())]
        assert "temp" in xy and "gain" in xy
    finally:
        cell.deleteLater()


def test_figure_export_uses_exporter(window, monkeypatch, tmp_path):
    from chipify.gui_qt.services import figure_export
    out = tmp_path / "hist.png"
    monkeypatch.setattr(
        figure_export.QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "PNG (*.png)")),
    )
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    window.histogram_tab._redraw()
    window.histogram_tab._export()
    assert out.exists() and out.stat().st_size > 0


def test_qt_tab_plugin_loads_and_receives_data(qt_app, tmp_path, monkeypatch):
    import textwrap

    from chipify import plugin_loader

    (tmp_path / "run_counter.py").write_text(textwrap.dedent('''
        from PySide6.QtWidgets import QLabel, QVBoxLayout
        from chipify.plugin_loader import QtTabPlugin

        class RunCounter(QtTabPlugin):
            name = "Run Counter"
            def build(self, parent, context):
                self._lbl = QLabel("no data", parent)
                QVBoxLayout(parent).addWidget(self._lbl)
            def on_data_changed(self, context):
                df = context.results()
                self._lbl.setText(f"{0 if df is None else len(df)} runs")
    '''), encoding="utf-8")
    monkeypatch.setenv("CHIPIFY_PLUGINS", str(tmp_path))
    plugin_loader.reload_plugins()

    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        titles = [win.tabs.tabText(i) for i in range(win.tabs.count())]
        assert "Run Counter" in titles
        win.show_results(_sample_df(), _FakeStim(), switch_tab=False)
        plugin = next(p for p, _ in win._plugin_tabs.values())
        assert "4 runs" in plugin._lbl.text()
    finally:
        win.close()
        plugin_loader.reload_plugins()


def test_histogram_themed_frame_and_legend(window):
    """Regression: figure frame must be themed (not white) and the histogram
    must render a legend."""
    window.show_results(_sample_df(), _FakeStim(), switch_tab=False)
    window.histogram_tab._redraw()
    fig = window.histogram_tab.canvas.figure
    r, g, b, _a = fig.get_facecolor()
    assert (r, g, b) != (1.0, 1.0, 1.0)      # not the default white frame
    assert r < 0.5 and g < 0.5 and b < 0.5   # dark (night theme)
    assert fig.axes[0].get_legend() is not None


def test_simulation_worker_end_to_end(window, monkeypatch):
    """Mock run_sim and drive the QThread worker → AppState → table path."""
    from chipify import app_config, simulator, util
    from chipify.gui_qt.workers import sim_worker

    df = _sample_df()
    fake_stim = _FakeStim()

    def fake_run_sim(stim, progress_callback=None, chunk_callback=None, **_kw):
        for i in range(1, 4):
            progress_callback(i, 3)
        if chunk_callback is not None:
            chunk_callback(df.iloc[:2].copy())
        return df.copy()

    monkeypatch.setattr(simulator, "run_sim", fake_run_sim)
    monkeypatch.setattr(util, "Stimuli", lambda _p: fake_stim)
    monkeypatch.setattr(sim_worker.SimWorker, "_persist", lambda *a, **k: None)
    monkeypatch.setattr(app_config, "is_live_plotting_enabled", lambda: True)

    window.datasheet_combo.blockSignals(True)
    window.datasheet_combo.clear()
    window.datasheet_combo.addItem("fake.yaml")
    window.datasheet_combo.blockSignals(False)

    loop = QEventLoop()
    window.app_state.data_changed.connect(lambda **_k: loop.quit())
    timed_out = {"v": False}

    def _on_timeout():
        timed_out["v"] = True
        loop.quit()

    QTimer.singleShot(8000, _on_timeout)
    window.sim_controller.start()
    loop.exec()

    assert not timed_out["v"], "worker did not finish within timeout"
    assert window.app_state.current_df is not None
    assert window.app_state.last_sim_duration_sec is not None
    assert window.measurements_tab.tree.topLevelItemCount() == 1
    # Buttons returned to idle state.
    assert window.btn_start.isEnabled() and not window.btn_stop.isEnabled()


# ── Curve hover wiring ────────────────────────────────────────────────────────

def _waveform_results(tmp_path):
    """A results frame plus the per-run transient CSVs it points at."""
    import numpy as np

    t = np.linspace(0.0, 1e-3, 101)
    for i in range(3):
        pd.DataFrame({"time": t, "v(out)": np.full_like(t, float(i))}).to_csv(
            tmp_path / f"run_{i:06d}__tb.csv", index=False)

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.params = {"temp": [-40, 27, 100]}
            self.tests[0].analyses = [
                type("_An", (), {"kind": "transient", "signals": ["v(out)"]})()
            ]
            # Non-empty so equation_service does not fall back to the
            # machine's settings.json (see test_transient_grouping). Not
            # underscore-prefixed: the overlay legend warns on those.
            self.equations = []
            self.transient_equations = [{"name": "zero", "expr": "0"}]

    df = pd.DataFrame({
        "run_id": [0, 1, 2],
        "temp": [-40, 27, 100],
        "gain": [10.0, 10.2, 8.5],
        "gain_pass": [True, True, False],
        "global_pass": [True, True, False],
        "sim_error": ["None"] * 3,
    })
    df.attrs["analysis_dirs"] = {"transient": str(tmp_path)}
    return df, _Stim()


def _hover_at(canvas, ax, x, y):
    from matplotlib.backend_bases import MouseEvent

    px, py = ax.transData.transform((x, y))
    canvas.callbacks.process(
        "motion_notify_event",
        MouseEvent("motion_notify_event", canvas, px, py),
    )


def test_gui_runs_are_saved_like_cli_runs(qt_app, tmp_path, monkeypatch):
    """One save path for both: the GUI worker writes what the CLI writes."""
    from pathlib import Path
    from types import SimpleNamespace

    from chipify import run_meta, settings
    from chipify.gui_qt.workers.sim_worker import SimWorker

    monkeypatch.setattr(settings, "OUT_DIR", tmp_path)
    df = pd.DataFrame({"run_id": ["000000"], "sim_error": ["None"],
                       "tb__error": ["None"], "gain": [10.0], "gain_pass": [True],
                       "tb_overall_pass": [True]})
    stim = SimpleNamespace(tests=[
        SimpleNamespace(tb_path="tb", engine="ngspice", template_str="* tb\n")])
    SimWorker(str(tmp_path / "amp.yaml"), live_plotting=False)._persist(df, stim, 3.0)

    hist = next((tmp_path / "history").glob("run_*.csv"))
    meta = run_meta.read_meta(hist)
    assert (meta["yaml"], meta["duration_s"], meta["global_yield"]) == ("amp.yaml", 3.0, 100.0)
    assert (Path(meta["templates_dir"]) / "tb.spice").is_file()
    latest = run_meta.read_meta(tmp_path / "simulation_results.csv")
    assert latest["templates_dir"] == meta["templates_dir"]


def test_curve_hover_survives_a_draw_queued_when_the_pointer_arrives(qt_app):
    """Qt's blit() repaints synchronously and its paint event first runs a
    queued full draw; the hover reset itself for that draw, so the tooltip
    vanished until the next mouse move. A real, shown Qt canvas."""
    import numpy as np
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure

    from chipify.uikit.services.curve_hover import CurveHoverManager, CurveHoverState

    fig = Figure(figsize=(6, 4))
    canvas = FigureCanvasQTAgg(fig)
    ax = fig.add_subplot(111)
    x = np.linspace(0.0, 1.0, 200)
    line, = ax.plot(x, np.zeros_like(x), linewidth=0.8)
    state = CurveHoverState({line: ("000000", "v(out)")}, pd.DataFrame({"run_id": [0]}))
    hover = CurveHoverManager(canvas, fig, get_state=lambda: state)
    hover.connect()
    canvas.resize(600, 400)
    canvas.show()
    try:
        qt_app.processEvents()
        _hover_at(canvas, ax, 0.5, 0.0)
        canvas.draw_idle()                        # e.g. queued by the end of a pan
        _hover_at(canvas, ax, 0.6, 0.0)
        qt_app.processEvents()

        annot = hover._bubble.annot
        assert annot is not None and annot.get_visible()
        assert line.get_linewidth() > 0.8
    finally:
        canvas.close()


def test_plots_tab_hover_names_the_run_under_the_cursor(window, tmp_path):
    """End to end: real CSVs, the tab's own redraw, a real motion event."""
    df, stim = _waveform_results(tmp_path)
    window.show_results(df, stim, switch_tab=False)

    pt = window.plots_tab
    pt.signal_list.clearSelection()
    pt.signal_list.findItems("v(out)", Qt.MatchExactly)[0].setSelected(True)
    pt._redraw()
    pt.wait_idle()
    assert pt._hover_state is not None and pt._hover_state.line_map

    ax = pt.canvas.figure.axes[0]
    _hover_at(pt.canvas.canvas, ax, 0.5, 2.0)     # run 2's flat curve, x in ms
    annot = pt._hover._bubble.annot
    assert annot is not None and annot.get_visible()
    assert annot.get_text().startswith("Run #000002")
    assert "temp: 100" in annot.get_text()

    # A redraw drops the tooltip rather than leaving it over erased curves.
    pt._redraw()
    pt.wait_idle()
    assert pt._hover._bubble.annot is None


def test_dashboard_cell_hovers_curves_and_points_in_the_right_mode(window, tmp_path):
    """One canvas, two managers: exactly one answers in each mode."""
    from chipify.gui_qt.multiplot_window import MultiPlotWindow

    df, stim = _waveform_results(tmp_path)
    window.show_results(df, stim, switch_tab=False)
    mp = MultiPlotWindow(window.app_state, window.plot_theme)
    try:
        cell = mp._cells[0]
        cell.mode_combo.setCurrentText("Plots")
        cell.redraw(*mp.data_snapshot())
        cell.wait_idle()
        assert cell._curve_state() is not None
        assert cell._hover_state() is None          # scatter manager stands down

        cell.mode_combo.setCurrentText("Scatter Plot")
        cell.redraw(*mp.data_snapshot())
        cell.wait_idle()
        assert cell._curve_state() is None          # curve manager stands down
    finally:
        mp.close()


# ── Scatter: equation results, grouping and TeX, the same in both windows ────

class _EqSweepStim(_SweepStim):
    """Swept temp/vdd plus the scalar equation gain2 = gain * 2."""

    def __init__(self):
        super().__init__()
        # Non-empty, so equation_service does not fall back to settings.json.
        self.equations = [{"name": "gain2", "expr": "gain * 2"}]
        self.transient_equations = [{"name": "zero", "expr": "0"}]


def _failing_sweep_df():
    """_sweep_df with run 4 (temp 27) failing its testbench's spec."""
    df = _sweep_df()
    df.loc[4, "gain_pass"] = False
    df["tb_fake__error"] = "None"
    df["tb_fake_overall_pass"] = df["gain_pass"] & df["bw_pass"]
    return df


def _items(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def _snapshot(window):
    """What the dashboard hands a cell (MultiPlotWindow.data_snapshot)."""
    from chipify import data_loader as _dl
    df, stim = window.app_state.active_df, window.app_state.current_stim
    return (df, stim, _dl.compute_plot_cols(df, stim).sweep_params,
            window.app_state.derived_cols)


def _select(combo, value) -> None:
    combo.blockSignals(True)
    combo.setCurrentText(value)
    combo.blockSignals(False)


def _analytics_scatter(window, x="gain", y="bw", group="None"):
    at = window.analytics_tab
    _select(at.mode_combo, "Scatter Plot")
    at._apply_mode_visibility()
    at._repopulate_options(window.app_state.active_df, window.app_state.current_stim)
    for combo, value in ((at.x_combo, x), (at.y_combo, y), (at.group_combo, group)):
        _select(combo, value)
    at._redraw()
    return at


def _cell_scatter(window, x="gain", y="bw", group="None"):
    from chipify.gui_qt.multiplot_window import PlotCell
    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    _select(cell.mode_combo, "Scatter Plot")
    cell._apply_mode_visibility()
    cell.redraw(*_snapshot(window))          # populates the option lists
    for combo, value in ((cell.x_combo, x), (cell.y_combo, y),
                         (cell.group_combo, group)):
        _select(combo, value)
    cell.redraw(*_snapshot(window))
    cell.wait_idle()
    return cell


def _legend(canvas):
    return [t.get_text() for t in canvas.figure.axes[0].get_legend().get_texts()]


def test_scatter_axes_offer_scalar_equation_results_in_both_windows(window):
    """The Analytics tab left out the equation results the dashboard offered."""
    window.show_results(_failing_sweep_df(), _EqSweepStim(), switch_tab=False)
    assert "gain2" in window.app_state.derived_cols

    at = _analytics_scatter(window, x="temp", y="gain2")
    assert "gain2" in _items(at.x_combo)
    assert at.y_combo.currentText() == "gain2"
    assert at._sc_plot is not None and len(at._scatter_df) == 9

    cell = _cell_scatter(window, x="temp", y="gain2")
    try:
        assert _items(cell.x_combo) == _items(at.x_combo)
        assert _items(cell.y_combo) == _items(at.y_combo)
        assert cell._sc_plot is not None and len(cell._scatter_df) == 9
    finally:
        cell.deleteLater()


def test_scatter_grouping_is_the_same_in_both_windows(window):
    window.show_results(_failing_sweep_df(), _EqSweepStim(), switch_tab=False)
    at = _analytics_scatter(window, group="temp")
    assert not at.group_combo.isHidden()
    assert _items(at.group_combo) == ["None", "temp", "vdd"]
    tab_legend = _legend(at.canvas)
    assert tab_legend == ["temp=-40", "temp=27", "temp=85", "Fail"]

    cell = _cell_scatter(window, group="temp")
    try:
        assert not cell.group_combo.isHidden()
        assert _legend(cell.canvas) == tab_legend
        assert (cell._sc_plot.get_facecolors()
                == at._sc_plot.get_facecolors()).all()
        assert len(cell._sc_plot.get_paths()) == len(at._sc_plot.get_paths()) == 9
    finally:
        cell.deleteLater()

    # Among the Analytics modes, grouping belongs to the scatter only.
    _select(at.mode_combo, "Corner Yield Matrix")
    at._apply_mode_visibility()
    assert at.group_combo.isHidden()


def test_scatter_tex_export_is_the_same_file_from_both_windows(window, tmp_path,
                                                              monkeypatch):
    from chipify import settings
    from chipify.gui_qt.services import latex_export
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    monkeypatch.setattr(latex_export.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(latex_export.QMessageBox, "critical", lambda *a, **k: None)

    window.show_results(_failing_sweep_df(), _EqSweepStim(), switch_tab=False)
    at = _analytics_scatter(window, group="temp")
    assert at.btn_latex.isEnabled()
    at._export_latex()
    tex = tmp_path / "latex" / "scatter_gain_vs_bw_by_temp_plot.tex"
    csv = tex.with_name("scatter_gain_vs_bw_by_temp_plot.csv")
    assert tex.exists() and csv.exists()
    from_tab = (tex.read_text(encoding="utf-8"), csv.read_text(encoding="utf-8"))
    assert "\\addlegendentry{temp=27}" in from_tab[0]
    tex.unlink()
    csv.unlink()

    cell = _cell_scatter(window, group="temp")
    try:
        assert cell.act_latex.isEnabled()
        cell._export_latex()
        assert (tex.read_text(encoding="utf-8"),
                csv.read_text(encoding="utf-8")) == from_tab
    finally:
        cell.deleteLater()

    # Every Analytics mode exports TeX now, the distribution plugins included.
    for mode in ("Corner Yield Matrix", "Correlation Heatmap", "Sensitivity (Tornado)",
                 "Fail Breakdown (Pie Chart)", "QQ Plot (Normality)",
                 "ECDF + Spec Limits", "Yield vs Spec Curve"):
        _select(at.mode_combo, mode)
        at._apply_mode_visibility()
        assert at.btn_latex.isEnabled(), mode


def _ac_results(tmp_path):
    """Results plus per-run AC CSVs whose phase is captured wrapped at ±180°."""
    import numpy as np

    f = np.logspace(0, 9, 60)
    for i in range(3):
        h = 100 / ((1 + 1j * f / (1e5 * (i + 1))) * (1 + 1j * f / 1e7)
                   * (1 + 1j * f / 1e8))
        pd.DataFrame({"frequency": f, "out_mag": np.abs(h),
                      "out_phase": np.degrees(np.angle(h))}).to_csv(
            tmp_path / f"run_{i:06d}__tb.csv", index=False)

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.params = {"temp": [-40, 27, 100]}
            self.tests[0].analyses = [
                type("_An", (), {"kind": "ac", "signals": ["out"]})()
            ]
            self.equations = []
            self.transient_equations = [{"name": "zero", "expr": "0"}]

    df = pd.DataFrame({
        "run_id": [0, 1, 2],
        "temp": [-40, 27, 100],
        "gain": [10.0, 10.2, 8.5],
        "gain_pass": [True, True, False],
        "global_pass": [True, True, False],
        "sim_error": ["None"] * 3,
    })
    df.attrs["analysis_dirs"] = {"ac": str(tmp_path)}
    return df, _Stim()


def _no_dialogs(monkeypatch, tmp_path):
    from chipify import settings
    from chipify.gui_qt.services import latex_export
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    monkeypatch.setattr(latex_export.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(latex_export.QMessageBox, "critical", lambda *a, **k: None)


def _tex_legend(text):
    import re
    return re.findall(r"\\addlegendentry\{(.*)\}", text)


def test_grouped_bode_tex_is_grouped_and_the_same_from_both_windows(
        window, tmp_path, monkeypatch):
    """The reported bug: grouped by temp on screen, by run index in the .tex."""
    from chipify.gui_qt.multiplot_window import PlotCell
    _no_dialogs(monkeypatch, tmp_path)

    df, stim = _ac_results(tmp_path)
    window.show_results(df, stim, switch_tab=False)
    pt = window.plots_tab
    pt.kind_combo.setCurrentText("Bode")
    pt._on_kind_change()
    _select(pt.group_combo, "temp")
    pt._redraw()
    pt.wait_idle()
    tab_legend = _legend(pt.canvas)
    assert tab_legend == ["temp=-40", "temp=27", "temp=100"]
    pt._export_latex()
    tex = tmp_path / "latex" / "bode_plot.tex"
    csv = tex.with_name("bode_plot.csv")
    from_tab = (tex.read_text(encoding="utf-8"), csv.read_text(encoding="utf-8"))
    assert _tex_legend(from_tab[0]) == tab_legend
    assert "grouped by temp" in from_tab[0]
    tex.unlink()
    csv.unlink()

    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        _select(cell.mode_combo, "Plots")
        cell._apply_mode_visibility()
        cell.kind_combo.setCurrentText("Bode")
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        _select(cell.group_combo, "temp")
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        assert _legend(cell.canvas) == tab_legend
        cell._export_latex()
        assert (tex.read_text(encoding="utf-8"),
                csv.read_text(encoding="utf-8")) == from_tab
    finally:
        cell.deleteLater()


def test_grouped_histogram_tex_is_grouped_and_the_same_from_both_windows(
        window, tmp_path, monkeypatch):
    from chipify.gui_qt.multiplot_window import PlotCell
    _no_dialogs(monkeypatch, tmp_path)

    window.show_results(_sweep_df(), _SweepStim(), switch_tab=False)
    h = window.histogram_tab
    for combo, value in ((h.param_combo, "gain"), (h.group_combo, "temp"),
                         (h.fit_combo, "Gauss (Normal)"), (h.bins_combo, "Auto")):
        _select(combo, value)
    h._redraw()
    # The legend lists the groups, then the spec limits — in the .tex too.
    tab_legend = [t.get_text().split(" ")[0] for t in _legend_texts(h.canvas)]
    assert tab_legend == ["temp=-40", "temp=27", "temp=85", "Min", "Max"]
    h._export_latex()
    tex = tmp_path / "latex" / "gain_plot.tex"
    csv = tex.with_name("gain_plot.csv")
    from_tab = (tex.read_text(encoding="utf-8"), csv.read_text(encoding="utf-8"))
    assert [e.split(" ")[0] for e in _tex_legend(from_tab[0])] == tab_legend
    tex.unlink()
    csv.unlink()

    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        _select(cell.mode_combo, "Histogram")
        cell._apply_mode_visibility()
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        for combo, value in ((cell.param_combo, "gain"), (cell.group_combo, "temp"),
                             (cell.dist_combo, "Gauss (Normal)"),
                             (cell.bins_combo, "Auto")):
            _select(combo, value)
        cell._export_latex()
        assert (tex.read_text(encoding="utf-8"),
                csv.read_text(encoding="utf-8")) == from_tab
    finally:
        cell.deleteLater()


def _legend_texts(canvas):
    ax = next(a for a in canvas.figure.axes if a.get_legend() is not None)
    return ax.get_legend().get_texts()


def test_dashboard_cell_offers_the_main_windows_exports(window, tmp_path,
                                                       monkeypatch):
    """A cell had no export at all: no PNG/SVG, no TeX, for any mode."""
    from chipify import settings
    from chipify.gui_qt.multiplot_window import PlotCell
    from chipify.gui_qt.services import figure_export, latex_export
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path))
    monkeypatch.setattr(latex_export.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(latex_export.QMessageBox, "critical", lambda *a, **k: None)

    df, stim = _waveform_results(tmp_path)
    window.show_results(df, stim, switch_tab=False)
    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        # TeX exactly where the matching main-window tab has it: everywhere.
        for mode, enabled in (("Histogram", True), ("Scatter Plot", True),
                              ("Corner Yield Matrix", True),
                              ("Correlation Heatmap", True),
                              ("Sensitivity (Tornado)", True),
                              ("Fail Breakdown (Pie Chart)", True),
                              ("QQ Plot (Normality)", True),
                              ("Plots", True)):
            _select(cell.mode_combo, mode)
            cell._apply_mode_visibility()
            assert cell.act_latex.isEnabled() is enabled, mode
        cell.kind_combo.setCurrentText("Spectrum")       # as in the Plots tab
        assert cell.act_latex.isEnabled()
        assert cell.window_combo.isVisibleTo(cell)      # the FFT window, as there
        cell.kind_combo.setCurrentText("Transient")
        assert cell.act_latex.isEnabled()
        assert not cell.window_combo.isVisibleTo(cell)

        # Plots cell: the transient overlay through the Plots tab's exporter.
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        cell._export_latex()
        assert (tmp_path / "latex" / "transient_plot.tex").exists()

        # Histogram cell: the Histogram tab's exporter and file name.
        _select(cell.mode_combo, "Histogram")
        cell._apply_mode_visibility()
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        _select(cell.param_combo, "gain")
        cell._export_latex()
        assert (tmp_path / "latex" / "gain_plot.tex").exists()

        # Export… writes the figure through the exporter registry.
        out = tmp_path / "cell.svg"
        monkeypatch.setattr(
            figure_export.QFileDialog, "getSaveFileName",
            staticmethod(lambda *a, **k: (str(out), "SVG (*.svg)")),
        )
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        cell._export()
        assert out.exists() and out.stat().st_size > 0
    finally:
        cell.deleteLater()


def test_reports_tab_offers_scalar_equations_before_the_first_run():
    from chipify.gui_qt.widgets.reports_panel import _Choices
    choices = _Choices(None, _EqSweepStim())
    assert "gain2" in choices.columns


def test_corner_yield_axes_are_the_swept_inputs_in_both_windows(window):
    """The dashboard's yield matrix shared the scatter's axis list and offered
    measurements, one matrix row or column per sample."""
    from chipify.gui_qt.multiplot_window import PlotCell
    window.show_results(_failing_sweep_df(), _EqSweepStim(), switch_tab=False)
    df, stim = window.app_state.active_df, window.app_state.current_stim
    at = window.analytics_tab
    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        for mode in ("Corner Yield Matrix", "Scatter Plot", "Corner Yield Matrix"):
            _select(at.mode_combo, mode)
            at._apply_mode_visibility()
            at._repopulate_options(df, stim)
            _select(cell.mode_combo, mode)
            cell._apply_mode_visibility()
            cell.redraw(*_snapshot(window))
            cell.wait_idle()
            assert _items(cell.x_combo) == _items(at.x_combo), mode
            assert _items(cell.y_combo) == _items(at.y_combo), mode
            if mode == "Corner Yield Matrix":
                assert _items(cell.x_combo) == ["temp", "vdd"]
            else:
                assert {"gain", "bw", "gain2"} <= set(_items(cell.x_combo))
    finally:
        cell.deleteLater()


# ── Noise spectrum ────────────────────────────────────────────────────────────

def test_editor_noise_row_loads_and_saves_noise_signals(qt_app, tmp_path, monkeypatch):
    import yaml as _yaml

    from chipify import settings
    from chipify.analyses import SCHEMA_KEY_TO_CLASS
    from chipify.gui_qt.tabs import editor_tab as _et
    assert [row[0] for row in _et._ANALYSIS_ROWS] == list(SCHEMA_KEY_TO_CLASS)

    monkeypatch.setattr(settings, "IN_DIR", str(tmp_path))
    ds = tmp_path / "demo.yaml"
    ds.write_text(
        "parameters:\n  r: [1000]\n"
        "tests:\n  rc:\n    noise_signals: [onoise_spectrum]\n"
        "    onoise_tot:\n      max: 3.0e-06\n",
        encoding="utf-8",
    )
    from chipify.gui_qt.main_window import MainWindow
    win = MainWindow()
    try:
        win.set_active_datasheet("demo.yaml")
        ed = win.editor_tab
        (tb,) = ed.test_vars
        (noise,) = tb["signal_rows"]
        assert (noise["kind"].get(), noise["signal"].get()) == (
            "noise_signals", "onoise_spectrum")
        # The key is a Noise signal row, not a measurement row.
        assert [v["name"].get() for v in tb["values"]] == ["onoise_tot"]
        _add_signal_button(ed).click()
        added = tb["signal_rows"][-1]
        added["kind"]._w.setCurrentIndex(added["kind"]._w.findData("noise_signals"))
        added["signal"]._w.setText("inoise_spectrum")
        ed._save()
        reloaded = _yaml.safe_load(ds.read_text())
        assert reloaded["tests"]["rc"]["noise_signals"] == [
            "onoise_spectrum", "inoise_spectrum"]
    finally:
        win.close()


def _add_signal_button(editor, index: int = 0):
    """The *index*-th testbench card's "+ Add Signal" button."""
    from PySide6.QtWidgets import QPushButton
    buttons = [b for b in editor.findChildren(QPushButton) if b.text() == "+ Add Signal"]
    return buttons[index]


def _noise_results(tmp_path):
    """Results plus per-run noise CSVs (V/√Hz), as a finished run has them."""
    import numpy as np

    f = np.logspace(0, 8, 41)
    for i, r in enumerate((1e3, 1e3, 1e4)):
        floor = np.sqrt(4 * 1.380649e-23 * 300.15 * r)
        pd.DataFrame({"frequency": f,
                      "onoise_spectrum": floor / np.sqrt(1 + (f * 2e-6 * np.pi * r * 1e-3) ** 2),
                      "inoise_spectrum": np.full_like(f, floor)}).to_csv(
            tmp_path / f"run_{i:06d}__tb.csv", index=False)

    class _Stim(_FakeStim):
        def __init__(self):
            super().__init__()
            self.params = {"temp": [-40, 27, 100]}
            self.tests[0].analyses = [type("_An", (), {
                "kind": "noise",
                "signals": ["onoise_spectrum", "inoise_spectrum"]})()]
            self.equations = []
            self.transient_equations = []

    df = pd.DataFrame({
        "run_id": [0, 1, 2],
        "temp": [-40, 27, 100],
        "gain": [10.0, 10.2, 8.5],
        "gain_pass": [True, True, False],
        "global_pass": [True, True, False],
        "sim_error": ["None"] * 3,
    })
    df.attrs["analysis_dirs"] = {"noise": str(tmp_path)}
    return df, _Stim()


def test_noise_view_is_log_log_and_exports_the_same_tex_from_both_windows(
        window, tmp_path, monkeypatch):
    from chipify.gui_qt.multiplot_window import PlotCell
    _no_dialogs(monkeypatch, tmp_path)

    df, stim = _noise_results(tmp_path)
    window.show_results(df, stim, switch_tab=False)
    pt = window.plots_tab
    pt.kind_combo.setCurrentText("Noise")
    pt._on_kind_change()
    assert pt.btn_latex.isEnabled()
    assert not pt.window_combo.isVisible()
    items = [pt.signal_list.item(i).text() for i in range(pt.signal_list.count())]
    assert items == ["onoise_spectrum", "inoise_spectrum"]
    for i in range(pt.signal_list.count()):
        pt.signal_list.item(i).setSelected(pt.signal_list.item(i).text()
                                           == "onoise_spectrum")
    _select(pt.group_combo, "temp")
    pt._redraw()
    pt.wait_idle()
    ax = pt.canvas.figure.axes[0]
    assert (ax.get_xscale(), ax.get_yscale()) == ("log", "log")
    tab_legend = _legend(pt.canvas)
    assert tab_legend == ["temp=-40", "temp=27", "temp=100"]
    pt._export_latex()
    tex = tmp_path / "latex" / "noise_plot.tex"
    csv = tex.with_name("noise_plot.csv")
    from_tab = (tex.read_text(encoding="utf-8"), csv.read_text(encoding="utf-8"))
    assert _tex_legend(from_tab[0]) == tab_legend
    assert "ymode=log" in from_tab[0]
    tex.unlink()
    csv.unlink()

    cell = PlotCell(window.app_state, window.plot_theme, lambda _c: None)
    try:
        _select(cell.mode_combo, "Plots")
        cell._apply_mode_visibility()
        cell.kind_combo.setCurrentText("Noise")
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        # The cell offers the noise signals, not the transient ones.
        assert [cell.tran_signal_combo.itemText(i)
                for i in range(cell.tran_signal_combo.count())] == [
            "All Signals", "onoise_spectrum", "inoise_spectrum"]
        _select(cell.tran_signal_combo, "onoise_spectrum")
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        _select(cell.group_combo, "temp")
        cell.redraw(*_snapshot(window))
        cell.wait_idle()
        assert cell._latex_available()
        assert cell.canvas.figure.axes[0].get_yscale() == "log"
        assert _legend(cell.canvas) == tab_legend
        cell._export_latex()
        assert (tex.read_text(encoding="utf-8"),
                csv.read_text(encoding="utf-8")) == from_tab
    finally:
        cell.deleteLater()


# ── Datasheet editor tabs ─────────────────────────────────────────────────────

def test_editor_has_one_tab_per_part_of_the_datasheet(window):
    ed = window.editor_tab
    assert [ed.sections.tabText(i) for i in range(ed.sections.count())] == [
        "Sweep Parameters", "Testbenches", "Equations", "Reports"]
    assert ed.sections.widget(2) is ed.equations_panel is window.equations_tab
    assert ed.sections.widget(3) is ed.reports_panel
    assert not hasattr(ed, "btn_reports")   # the Reports… dialog became the tab


_EVERY_FORM = (
    "# sweep\n"
    "parameters:\n"
    "  temp: [-40, 27, 125]  # C\n"
    "  seed: range(10)\n"
    "  vdd: linspace(1.62, 1.98, 3)\n"
    "  fin: logspace(3, 6, 4)\n"
    "  W: {role: design, from: 1.0e-6, to: 5.0e-6, step: 1.0e-6}\n"
    "  corner: [tt, ss]\n"
    "  cload: [1.0e-14, 5.0e-14]\n"
    "tests:\n"
    "  tb:\n"
    "    gain: {min: 9, max: 11, alias: gain_ol}\n"
    "    transient_signals: [v(out), {signal: v(in), alias: vin}]\n"
)


def test_every_parameter_form_loads_into_its_row_and_stays_unedited(
        window, tmp_path, monkeypatch):
    editor, ds = _form_editor(window, tmp_path, monkeypatch, _EVERY_FORM)
    rows = {r.name(): r.form() for r in editor.param_rows}
    assert {n: (f.kind, f.role) for n, f in rows.items()} == {
        "temp": ("List", "condition"), "seed": ("Step", "condition"),
        "vdd": ("Linear", "condition"), "fin": ("Logarithmic", "condition"),
        "W": ("Step", "design"), "corner": ("List", "condition"),
        "cload": ("List", "condition"),
    }
    assert rows["fin"].start == "1000" and rows["fin"].stop == "1000000"
    assert "7,200 cases = temp 3 × seed 10" in editor.case_count_label.text()
    # Nothing was edited, so nothing is unsaved and a run rewrites nothing.
    before = ds.read_bytes()
    assert not editor.has_unsaved_changes()
    assert editor.autosave_for_run(editor.current_yaml_path)
    assert ds.read_bytes() == before
    # Save without edits keeps the text (and its comments): the form's data
    # equals the file's, so the file is not re-dumped.
    assert editor._save()
    assert ds.read_text(encoding="utf-8") == _EVERY_FORM
    # A Form -> Raw -> Form round trip keeps every row as it was.
    editor.mode_combo.setCurrentText("Raw YAML")
    editor._on_mode_change()
    editor.mode_combo.setCurrentText("Form View")
    editor._on_mode_change()
    assert {r.name(): r.form() for r in editor.param_rows} == rows
    assert not editor.has_unsaved_changes()


def test_a_step_row_writes_an_inclusive_range(window, tmp_path, monkeypatch):
    import yaml
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    row.type_combo.setCurrentText("Step")
    assert row.fields.currentIndex() == 1
    assert row.step_edit.isVisibleTo(row.fields) and not row.points_edit.isVisibleTo(row.fields)
    row.from_edit.setText("-40")
    row.to_edit.setText("120")
    row.step_edit.setText("40")
    assert row.count_label.text() == "5 values: -40 … 120"
    assert editor.case_count_label.text() == "5 cases"
    assert editor._save()
    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["parameters"]["temp"] == {
        "from": -40, "to": 120, "step": 40}
    assert Stimuli(str(ds)).params["temp"] == [-40, 0, 40, 80, 120]


def test_a_type_switch_and_back_keeps_the_values(window, tmp_path, monkeypatch):
    editor, _ = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    row.type_combo.setCurrentText("Linear")
    assert row.points_edit.isVisibleTo(row.fields) and not row.step_edit.isVisibleTo(row.fields)
    row.type_combo.setCurrentText("List")
    assert row.get() == [-40, 27, 100]
    assert not editor.has_unsaved_changes()


def test_a_logarithmic_row_takes_values_not_exponents(window, tmp_path, monkeypatch):
    import yaml

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    row.type_combo.setCurrentText("Logarithmic")
    row.from_edit.setText("1e3")
    row.to_edit.setText("1e6")
    row.points_edit.setText("4")
    assert row.count_label.text() == "4 values: 1000 … 1e+06"
    assert editor._save()
    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["parameters"]["temp"] == {
        "from": 1000.0, "to": 1000000.0, "points": 4, "scale": "log"}


def test_list_values_are_one_field_each(window, tmp_path, monkeypatch):
    import yaml

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    assert row.value_list.values() == ["-40", "27", "100"]
    row.value_list.add_value("125")
    row.value_list.remove_value(0)
    assert editor.case_count_label.text() == "3 cases"
    assert editor._save()
    assert yaml.safe_load(ds.read_text(encoding="utf-8"))["parameters"]["temp"] == [27, 100, 125]
    assert "temp: [27, 100, 125]" in ds.read_text(encoding="utf-8")


def test_text_values_need_no_quotes(window, tmp_path, monkeypatch):
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    for field in list(row.value_list.fields):
        field.setText("")
    row.value_list.fields[0].setText("tt")
    row.value_list.fields[1].setText("ff")
    assert row.get() == ["tt", "ff"]
    assert editor._save()
    assert Stimuli(str(ds)).params["temp"] == ["tt", "ff"]


def test_marking_a_design_parameter_writes_its_role(window, tmp_path, monkeypatch):
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    row.role_combo.setCurrentText("Design parameter")
    assert editor.has_unsaved_changes()
    assert editor._save()
    assert "temp: {role: design, values: [-40, 27, 100]}" in ds.read_text(encoding="utf-8")
    assert Stimuli(str(ds)).design_params == ["temp"]


def test_an_invalid_range_is_flagged_in_the_row(window, tmp_path, monkeypatch):
    editor, _ = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    (row,) = editor.param_rows
    row.type_combo.setCurrentText("Step")
    row.from_edit.setText("0")
    row.to_edit.setText("1")
    row.step_edit.setText("0")
    assert row.count_label.text() == "⚠ step must not be 0."
    assert editor.case_count_label.text().startswith("Fix the parameters")
    row.step_edit.setText("abc")
    assert "border" in row.step_edit.styleSheet()
    row.step_edit.setText("0.5")
    assert row.step_edit.styleSheet() == ""
    assert row.count_label.text() == "3 values: 0 … 1"


def test_add_parameter_picks_a_free_name(window, tmp_path, monkeypatch):
    editor, _ = _form_editor(window, tmp_path, monkeypatch, _DATASHEET)
    editor._action_add_param()
    editor._action_add_param()
    assert [r.name() for r in editor.param_rows] == ["temp", "new_param", "new_param_1"]


def test_captured_signals_and_measurements_take_an_alias(window, tmp_path, monkeypatch):
    import yaml
    from chipify.util import Stimuli

    editor, ds = _form_editor(window, tmp_path, monkeypatch, _EVERY_FORM)
    (tb,) = editor.test_vars
    assert [(r["kind"].get(), r["signal"].get(), r["alias"].get())
            for r in tb["signal_rows"]] == [
        ("transient_signals", "v(out)", ""), ("transient_signals", "v(in)", "vin")]
    assert [(v["name"].get(), v["alias"].get()) for v in tb["values"]] == [("gain", "gain_ol")]

    _add_signal_button(editor).click()
    added = tb["signal_rows"][-1]
    added["kind"]._w.setCurrentIndex(added["kind"]._w.findData("ac_signals"))
    assert "v(out)" in added["signal"]._w.placeholderText()
    added["signal"]._w.setText("v(out)")
    added["alias"]._w.setText("vout")
    tb["signal_rows"][0]["delete_button"].click()
    tb["values"][0]["alias"]._w.setText("")
    assert editor._save()

    saved = yaml.safe_load(ds.read_text(encoding="utf-8"))["tests"]["tb"]
    assert saved["transient_signals"] == [{"signal": "v(in)", "alias": "vin"}]
    assert saved["ac_signals"] == [{"signal": "v(out)", "alias": "vout"}]
    assert "alias" not in saved["gain"]
    (test,) = Stimuli(str(ds)).tests
    assert [(a.kind, a.signals, a.sources) for a in test.analyses] == [
        ("transient", ["vin"], ["v(in)"]), ("ac", ["vout"], ["v(out)"])]


def test_measurement_bounds_are_wide_enough_for_their_values(window, tmp_path, monkeypatch):
    """Fixed 80 px fields cut values such as -1.2345e-12 off."""
    editor, _ = _form_editor(window, tmp_path, monkeypatch,
                             _DATASHEET.replace("{min: 9, max: 11}", "{min: -1.2345e-12}"))
    field = editor.test_vars[0]["values"][0]["vmin"]._w
    assert field.minimumWidth() >= field.fontMetrics().horizontalAdvance("-1.2345e-12")


# ── Measurements tab: design points ───────────────────────────────────────────

#: The Status column of the PARAMETER RESULTS table.
_STATUS_COL_INDEX = 10


def _design_point_results(tmp_path):
    import yaml as _yaml
    from chipify.schema import validate_datasheet

    stim = validate_datasheet(_yaml.safe_load(
        "parameters:\n  temp: [-40, 27]\n  W: {role: design, values: [2.0e-6, 1.0e-6]}\n"
        "tests:\n  tb:\n    gain: {min: 9, max: 11}\n"))
    stim.yaml_path = str(tmp_path / "dp.yaml")
    df = pd.DataFrame({
        "temp": [-40, 27, -40, 27], "W": [2e-6, 2e-6, 1e-6, 1e-6],
        "run_id": ["0", "1", "2", "3"], "sim_error": ["None"] * 4,
        "tb__error": ["None"] * 4,
        "tb_overall_pass": [True, True, True, False],
        "gain": [10.0, 10.4, 9.0, 12.0], "gain_pass": [True, True, True, False],
    })
    return df, stim


def test_measurements_tab_shows_yield_per_design_point(window, tmp_path):
    tab = window.measurements_tab
    df, stim = _design_point_results(tmp_path)
    tab.refresh(df, stim)
    assert tab.points_tree.isVisibleTo(tab) and tab.point_combo.isVisibleTo(tab)
    header = [tab.points_tree.headerItem().text(i)
              for i in range(tab.points_tree.columnCount())]
    assert header == ["W", "Runs", "Passed", "Yield", "Min Cpk", "Status"]
    rows = [[tab.points_tree.topLevelItem(r).text(c) for c in range(6)]
            for r in range(tab.points_tree.topLevelItemCount())]
    assert rows[0][:4] == ["2e-06", "2", "2", "★ 100.0 %"]
    assert rows[1][:4] == ["1e-06", "2", "1", "50.0 %"] and rows[1][5] == "FAIL"
    assert [tab.point_combo.itemText(i) for i in range(tab.point_combo.count())] == [
        "All runs", "W=2e-06", "W=1e-06"]


def test_a_design_point_narrows_every_table_below(window, tmp_path):
    tab = window.measurements_tab
    df, stim = _design_point_results(tmp_path)
    window.app_state.current_df, window.app_state.current_stim = df, stim
    tab.refresh(df, stim)
    assert tab.tree.topLevelItem(0).text(_STATUS_COL_INDEX) == "FAIL"   # pooled

    tab._on_point_clicked(tab.points_tree.topLevelItem(0))
    QApplication.processEvents()            # the selector's handler is deferred
    assert tab.point_combo.currentText() == "W=2e-06"
    assert tab.tree.topLevelItem(0).text(_STATUS_COL_INDEX) == "PASS"
    assert tab.status_label.text().startswith("Design point W=2e-06")
    assert "2/2 valid runs" in tab.status_label.text()

    # A refresh (a live chunk) keeps the point; another datasheet resets it.
    tab.refresh(df, stim)
    assert tab.point_combo.currentText() == "W=2e-06"
    stim.yaml_path = str(tmp_path / "other.yaml")
    tab.refresh(df, stim)
    assert tab.point_combo.currentText() == "All runs"


def test_a_selected_design_point_keeps_the_datasheet_order(window, tmp_path):
    """Qt sorted a dict stored as item data: W=…, L=… came back as L=…, W=…."""
    import yaml as _yaml
    from chipify.schema import validate_datasheet

    stim = validate_datasheet(_yaml.safe_load(
        "parameters:\n  W: {role: design, values: [1, 2]}\n"
        "  L: {role: design, values: [3]}\ntests:\n  tb:\n    gain: {min: 9}\n"))
    stim.yaml_path = str(tmp_path / "wl.yaml")
    df = pd.DataFrame({"W": [1, 2], "L": [3, 3], "run_id": ["0", "1"],
                       "sim_error": ["None"] * 2, "tb__error": ["None"] * 2,
                       "tb_overall_pass": [True, True], "gain": [10.0, 11.0],
                       "gain_pass": [True, True]})
    window.app_state.current_df, window.app_state.current_stim = df, stim
    tab = window.measurements_tab
    tab.refresh(df, stim)
    tab.point_combo.setCurrentIndex(2)
    QApplication.processEvents()
    assert tab.point_combo.currentText() == "W=2, L=3"
    assert tab.status_label.text().startswith("Design point W=2, L=3")
    assert tab._point == {"W": 2, "L": 3} and list(tab._point) == ["W", "L"]


def test_measurements_tab_without_design_parameters_looks_as_before(window):
    tab = window.measurements_tab
    tab.refresh(_sample_df(), _FakeStim())
    assert not tab.points_tree.isVisibleTo(tab)
    assert not tab.point_combo.isVisibleTo(tab)


def test_measurements_tab_does_not_pile_up_errors_on_refresh(window):
    """The error table was never cleared: every refresh appended it again."""
    tab = window.measurements_tab
    for _ in range(3):
        tab.refresh(_sample_df(), _FakeStim())
    assert tab.error_tree.topLevelItemCount() == 1   # "No simulation errors."
