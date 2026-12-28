# Copyright (c) 2026 Santiago Hofwimmer
"""Yield per design point: parameters marked ``role: design``.

A design parameter (a device's W or L) picks the design; conditions (temp,
corner, seed) are what one design has to survive. Pooling the runs of every
design point into one yield says nothing about any of them, so the
Measurements tab and the PDF and Markdown reports show one row per point.
"""
from __future__ import annotations

import math
import textwrap

import pandas as pd
import yaml

from chipify.schema import validate_datasheet
from chipify.uikit.services import measurements as meas

_SHEET = """
parameters:
  temp: [-40, 27]
  W: {role: design, values: [2.0e-6, 1.0e-6]}
tests:
  tb:
    gain: {min: 9, max: 11}
"""


def _stim(text: str = _SHEET):
    return validate_datasheet(yaml.safe_load(textwrap.dedent(text)))


def _results(gains=(10.0, 10.4, 9.0, 12.0), errors=("None",) * 4) -> pd.DataFrame:
    """W=2u passes at both temperatures, W=1u fails at 27 °C."""
    gains = list(gains)
    return pd.DataFrame({
        "temp": [-40, 27, -40, 27],
        "W": [2e-6, 2e-6, 1e-6, 1e-6],
        "run_id": ["0", "1", "2", "3"],
        "sim_error": list(errors),
        "tb__error": list(errors),
        "tb_overall_pass": [9 <= g <= 11 for g in gains],
        "gain": gains,
        "gain_pass": [9 <= g <= 11 for g in gains],
    })


def test_no_design_parameters_means_no_design_points():
    stim = _stim(_SHEET.replace("{role: design, values: [2.0e-6, 1.0e-6]}",
                                "[2.0e-6, 1.0e-6]"))
    assert stim.design_params == []
    assert meas.design_points(_results(), stim) == []


def test_one_row_per_design_point_with_its_own_yield():
    points = meas.design_points(_results(), _stim())
    assert [p.values for p in points] == [{"W": 2e-6}, {"W": 1e-6}]
    first, second = points
    assert (first.runs, first.passed, first.yield_pct) == (2, 2, 100.0)
    assert (second.runs, second.passed, second.yield_pct) == (2, 1, 50.0)
    assert first.status == meas.STATUS_PASS
    assert second.status == meas.STATUS_FAIL
    assert first.best and not second.best
    assert first.label == "W=2e-06"


def test_points_follow_the_datasheet_order_not_the_row_order():
    df = _results().iloc[::-1].reset_index(drop=True)
    points = meas.design_points(df, _stim())
    assert [p.values["W"] for p in points] == [2e-6, 1e-6]


def test_min_cpk_is_per_point():
    points = meas.design_points(_results(), _stim())
    # W=2u: mean 10.2, std 0.2828 -> min((10.2-9), (11-10.2)) / (3 std) = 0.943
    assert math.isclose(points[0].min_cpk, 0.8 / (3 * pd.Series([10.0, 10.4]).std()))
    assert points[0].min_cpk_str == f"{points[0].min_cpk:.2f}"


def test_a_point_whose_runs_errored_is_error_and_never_best():
    errors = ("None", "None", "tb: ENGINE_ERROR: boom", "tb: ENGINE_ERROR: boom")
    df = _results(gains=(10.0, 10.4, float("nan"), float("nan")), errors=errors)
    points = meas.design_points(df, _stim())
    assert points[1].status == meas.STATUS_ERROR
    assert points[1].yield_pct == 0.0
    assert points[0].best


def test_best_breaks_a_yield_tie_on_min_cpk():
    # Both points pass everywhere; W=1u sits closer to the middle of the spec.
    df = _results(gains=(9.2, 10.8, 9.9, 10.1))
    points = meas.design_points(df, _stim())
    assert [p.yield_pct for p in points] == [100.0, 100.0]
    assert points[1].best and not points[0].best


def test_a_single_design_point_is_not_marked_best():
    df = _results().iloc[:2]
    points = meas.design_points(df, _stim())
    assert len(points) == 1 and not points[0].best


def test_design_point_frame_selects_that_points_runs():
    df = _results()
    assert list(meas.design_point_frame(df, {"W": 1e-6})["run_id"]) == ["2", "3"]
    assert len(meas.design_point_frame(df, {})) == 4


def test_two_design_parameters_combine():
    stim = _stim("""
        parameters:
          L: {role: design, values: [1, 2]}
          W: {role: design, values: [3, 4]}
        tests:
          tb:
            gain: {min: 9, max: 11}
        """)
    df = pd.DataFrame({
        "L": [1, 1, 2, 2], "W": [3, 4, 3, 4], "run_id": list("0123"),
        "sim_error": ["None"] * 4, "tb__error": ["None"] * 4,
        "tb_overall_pass": [True, False, True, True],
        "gain": [10.0, 12.0, 10.0, 10.0], "gain_pass": [True, False, True, True],
    })
    points = meas.design_points(df, stim)
    assert [p.label for p in points] == ["L=1, W=3", "L=1, W=4", "L=2, W=3", "L=2, W=4"]
    assert [p.yield_pct for p in points] == [100.0, 0.0, 100.0, 100.0]


def test_markdown_report_lists_the_design_points(tmp_path):
    from chipify.md_export import generate_md_report
    out = tmp_path / "r.md"
    generate_md_report(_results(), _stim(), "ds.yaml", str(out))
    text = out.read_text(encoding="utf-8")
    assert "| **Design Parameters** | `W` |" in text
    assert "## Design Points" in text
    assert "| 2 µ | 2 | 2 | 100.0% ★ |" in text
    assert "| 1 µ | 2 | 1 | 50.0% |" in text


def test_markdown_report_without_design_parameters_is_unchanged(tmp_path):
    from chipify.md_export import generate_md_report
    stim = _stim(_SHEET.replace("{role: design, values: [2.0e-6, 1.0e-6]}",
                                "[2.0e-6, 1.0e-6]"))
    out = tmp_path / "r.md"
    generate_md_report(_results(), stim, "ds.yaml", str(out))
    text = out.read_text(encoding="utf-8")
    assert "Design" not in text


def test_pdf_report_has_a_design_point_page(tmp_path):
    from pypdf import PdfReader

    from chipify.pdf_export import generate_pdf_report
    pdf = generate_pdf_report(_results(), _stim(), "ds.yaml", tmp_path)
    pages = [p.extract_text() for p in PdfReader(pdf).pages]
    assert "Design Parameters" in pages[0]
    point_pages = [t for t in pages if "Yield per Design Point" in t]
    assert len(point_pages) == 1
    # The ★ on the best point is drawn (DejaVu Sans has it) but pypdf does not
    # extract that glyph, so only the numbers are checked here.
    assert "100.0 %" in point_pages[0] and "50.0 %" in point_pages[0]


def test_pdf_report_without_design_parameters_has_no_design_page(tmp_path):
    from pypdf import PdfReader

    from chipify.pdf_export import generate_pdf_report
    stim = _stim(_SHEET.replace("{role: design, values: [2.0e-6, 1.0e-6]}",
                                "[2.0e-6, 1.0e-6]"))
    pdf = generate_pdf_report(_results(), stim, "ds.yaml", tmp_path)
    assert not any("Design" in p.extract_text() for p in PdfReader(pdf).pages)
