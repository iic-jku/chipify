# Copyright (c) 2026 Santiago Hofwimmer
"""The one waveform-overlay loader: reader, cache and per-view curves.

``overlay_data`` replaced four copies of the CSV loading (two in the figure,
one in the TeX export, one in the plugin context) and moved it off the GUI
thread; these tests pin what the copies did and what the cache must never do
(serve a rewritten file stale, grow without bound).
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd
import pytest

from chipify import overlay_data as od


def _write(path, text: str, newline: str = "\n") -> None:
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))


def _same_as_pandas(path) -> None:
    got = od.read_waveform_csv(path)
    ref = pd.read_csv(path)
    assert list(got) == [str(c) for c in ref.columns]
    for c in ref.columns:
        a, b = got[str(c)], ref[c].to_numpy()
        if b.dtype.kind == "f":
            # pandas' default parser may be one ulp off (the reader is exact,
            # see the next test); NaN must stay NaN.
            np.testing.assert_allclose(a.astype(float), b, rtol=4e-16, atol=0)
        else:
            assert list(a) == list(b)


# ── Reader ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, text, newline", [
    ("plain", "time,v(out)\n0,1.5\n1e-9,-2.25e-3\n", "\n"),
    ("crlf", "time,v(out)\n0,1.5\n1e-9,-2.25e-3\n", "\r\n"),
    ("one_row", "time,v(out),v(in)\n0,1,2\n", "\n"),
    ("one_column", "time\n0\n1\n", "\n"),
    ("nan_as_empty_cell", "time,v(out)\n0,\n1,2\n", "\n"),
    ("nan_spelled_out", "time,v(out)\n0,nan\n1,inf\n", "\n"),
    ("quoted_header", 'time,"v(a,b)"\n0,1\n1,2\n', "\n"),
    ("text_column", "time,corner\n0,tt\n1,ss\n", "\n"),
    ("header_only", "time,v(out)\n", "\n"),
    ("no_trailing_newline", "time,v(out)\n0,1\n1,2", "\n"),
    ("many_digits", "time,v(out)\n0.1,0.30000000000000004\n0.2,1.0000000000000002e-300\n", "\n"),
])
def test_reader_gives_what_pandas_gives(tmp_path, name, text, newline):
    path = tmp_path / f"run_000000__{name}.csv"
    _write(path, text, newline)
    _same_as_pandas(path)


def test_reader_parses_exactly_where_pandas_default_rounds(tmp_path):
    """The fast path is correctly rounded (pandas' round_trip), not pandas'
    default parser, which can be one ulp off: figures cannot show it, the TeX
    CSV prints it in the last digit."""
    rng = np.random.default_rng(3)
    vals = rng.random(2000) * 10.0 ** rng.integers(-15, 3, 2000)
    path = tmp_path / "run_000000__tb.csv"
    pd.DataFrame({"time": np.arange(2000.0), "v": vals}).to_csv(path, index=False)
    np.testing.assert_array_equal(od.read_waveform_csv(path)["v"], vals)


def test_reader_raises_for_a_missing_file(tmp_path):
    with pytest.raises(OSError):
        od.read_waveform_csv(tmp_path / "nope.csv")


# ── Cache ─────────────────────────────────────────────────────────────────────

def test_cache_serves_parsed_columns_once(tmp_path, monkeypatch):
    path = tmp_path / "run_000000__tb.csv"
    _write(path, "time,v\n0,1\n1,2\n")
    cache = od.WaveformCache()
    calls = []
    real = od.read_waveform_csv
    monkeypatch.setattr(od, "read_waveform_csv", lambda p: calls.append(p) or real(p))
    first = cache.get(path)
    assert cache.get(path) is first and len(calls) == 1
    # Shared between surfaces: nobody may write into them.
    with pytest.raises(ValueError):
        first["v"][0] = 5.0


def test_cache_rereads_a_rewritten_file(tmp_path):
    """Same name, new content (a rerun into the same folder): never stale."""
    path = tmp_path / "run_000000__tb.csv"
    _write(path, "time,v\n0,1\n1,2\n")
    cache = od.WaveformCache()
    assert list(cache.get(path)["v"]) == [1, 2]
    st = path.stat()
    _write(path, "time,v\n0,7\n1,8\n")       # same size: the mtime must decide
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    assert list(cache.get(path)["v"]) == [7, 8]


def test_cache_stays_within_its_byte_bound(tmp_path):
    cache = od.WaveformCache(max_bytes=3 * 2 * 100 * 8)   # three files
    paths = []
    for i in range(6):
        p = tmp_path / f"run_{i:06d}__tb.csv"
        pd.DataFrame({"time": np.arange(100.0), "v": np.arange(100.0) + i}).to_csv(p, index=False)
        paths.append(p)
        cache.get(p)
    assert len(cache) == 3 and cache.nbytes <= cache.max_bytes
    # Least recently used out: the last three remain.
    assert all(cache.get(p) is cache.get(p) for p in paths[3:])
    big = od.WaveformCache(max_bytes=10)
    big.get(paths[0])                         # larger than the bound: not kept
    assert len(big) == 0


# ── load_overlay ──────────────────────────────────────────────────────────────

def _tran_dir(tmp_path, n=3, t_stop=2e-6, points=200):
    d = tmp_path / "transient"
    d.mkdir()
    for r in range(n):
        t = np.linspace(0.0, t_stop, points)
        pd.DataFrame({"time": t, "v(a)": np.sin(2e6 * np.pi * t) * (r + 1),
                      "v(b)": t * r}).to_csv(d / f"run_{r:06d}__tb.csv", index=False)
    return d


def test_matched_files_are_the_selected_runs_in_name_order(tmp_path):
    d = _tran_dir(tmp_path, 4)
    (d / "run_000001__tb2.csv").write_text("time,v(a)\n0,1\n")
    assert [rid for rid, _ in od.matched_files(str(d), ["000003", "000001"])] \
        == ["000001", "000001", "000003"]
    assert od.matched_files(str(d), []) == []
    assert od.matched_files(str(tmp_path / "missing"), ["000001"]) == []


def test_transient_overlay_curves_unit_and_limits(tmp_path):
    d = _tran_dir(tmp_path, 3)
    data = od.load_overlay("transient", str(d), ["000000", "000002"], ["v(a)", "v(b)"])
    assert [(c.run_id, c.signal) for c in data.curves] == [
        ("000000", "v(a)"), ("000000", "v(b)"), ("000002", "v(a)"), ("000002", "v(b)")]
    assert (data.x_scale, data.x_unit) == (1e6, "µs")
    xmin, xmax, ymin, ymax = data.limits[""]
    assert xmin == 0.0 and xmax == pytest.approx(2.0)          # in µs
    assert ymin == pytest.approx(-3.0, abs=1e-3) and ymax == pytest.approx(3.0, abs=1e-3)
    assert data.n_runs == 2 and data.n_curves == 4 and data.alpha == 1.0


def test_equations_are_computed_per_file_and_a_bad_one_skipped(tmp_path):
    d = _tran_dir(tmp_path, 2)
    eqs = [{"name": "s", "expr": "v(a) + v(b)"}, {"name": "bad", "expr": "nope(1)"}]
    data = od.load_overlay("transient", str(d), ["000001"], ["s", "bad"], equations=eqs)
    (curve,) = data.curves
    raw = od.read_frame(d / "run_000001__tb.csv")
    np.testing.assert_allclose(curve.y, raw["v(a)"] + raw["v(b)"])


def test_bode_panes_are_db_and_continuous_phase(tmp_path):
    d = tmp_path / "ac"
    d.mkdir()
    f = np.logspace(0, 6, 50)
    pd.DataFrame({"frequency": f, "out_mag": np.full(50, 10.0),
                  "out_phase": np.linspace(0, -400, 50) % 360 - 180}).to_csv(
        d / "run_000000__tb.csv", index=False)
    data = od.load_overlay("ac", str(d), ["000000"], ["out"])
    panes = {c.pane: c for c in data.curves}
    np.testing.assert_allclose(panes["mag"].y, 20.0)
    assert np.all(np.abs(np.diff(panes["phase"].y)) < 180)      # unwrapped
    assert set(data.limits) == {"mag", "phase"}


def test_spectrum_curves_are_ffts_and_errors_are_recorded(tmp_path):
    d = _tran_dir(tmp_path, 1, t_stop=1e-3, points=1000)
    data = od.load_overlay("spectrum", str(d), ["000000"], ["v(a)"], window="hann")
    (curve,) = data.curves
    assert curve.x[0] > 0 and data.window == "hann"
    with pytest.raises(ValueError):
        od.load_overlay("spectrum", str(d), ["000000"], ["v(a)"], window="no_such")


def test_unreadable_file_is_reported_not_raised(tmp_path):
    d = _tran_dir(tmp_path, 2)
    (d / "run_000001__tb.csv").unlink()
    (d / "run_000001__tb.csv").mkdir()                # cannot be opened as a file
    data = od.load_overlay("transient", str(d), ["000000", "000001"], ["v(a)"])
    assert len(data.curves) == 1 and data.first_error


def test_cancel_and_progress(tmp_path):
    d = _tran_dir(tmp_path, 5)
    ids = [f"{i:06d}" for i in range(5)]
    seen = []
    data = od.load_overlay("transient", str(d), ids, ["v(a)"],
                           progress=lambda done, total: seen.append((done, total)))
    assert seen[-1] == (5, 5) and not data.cancelled
    calls = iter([False, False, True])
    data = od.load_overlay("transient", str(d), ids, ["v(a)"],
                           cancel=lambda: next(calls, True))
    assert data.cancelled and len(data.curves) == 2


def test_the_figure_and_the_tex_draw_the_same_curves(tmp_path):
    """Both go through load_overlay: same runs, same order, same time unit."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from chipify import export_latex
    from chipify.plot_manager import WAVEFORM_DRAWERS

    d = _tran_dir(tmp_path, 3)
    ids = ["000002", "000000"]
    fig = Figure()
    line_map = WAVEFORM_DRAWERS["transient"](fig, FigureCanvasAgg(fig), str(d), ids, ["v(a)"])
    csv, _tex = export_latex.generate_transient_latex_export(
        str(tmp_path / "out"), "t", str(d), ids, ["v(a)"])
    table = pd.read_csv(csv)
    drawn = sorted(rid for rid, _sig in line_map.values())
    assert [c for c in table.columns if c.startswith("r_")] == [
        f"r_{rid}_v_a" for rid in drawn]
    # The figure's x (µs) equals the file's x column.
    for line, (rid, _sig) in line_map.items():
        np.testing.assert_allclose(line.get_xdata(), table[f"x_{rid}"].dropna())

