# Copyright (c) 2026 Santiago Hofwimmer
"""
overlay_data.py – Load the per-run waveform CSVs of an overlay, once.

The data side of a waveform overlay (transient, DC sweep, Bode, noise and the
spectrum of the transients); :mod:`chipify.overlay_style` is its colour policy.
Every surface that shows or writes an overlay reads through here: the Plots tab
and the dashboard cell (on a worker thread, see
``gui_qt/services/overlay_loader.py``), the report and PDF renderer, the TeX
export and the plugin context. Before, the CSVs were read in four places with
diverging rules (which files, which time unit, which Bode columns), and the
figure read them on the GUI thread inside the draw.

Two costs dominate a large overlay, and both are handled here:

- **Parsing.** ``pd.read_csv`` costs about 1 ms per file before it reads a
  byte, which is most of the time for the short CSVs a sweep writes (a real
  900-run folder: 0.75 s with pandas, 0.20 s through :func:`read_waveform_csv`).
- **Re-reading.** Changing the grouping, opening the dashboard or exporting the
  same selection used to parse every file again. :class:`WaveformCache` keeps
  the parsed columns, keyed by path, mtime and size so a rewritten file is
  never served stale.

Headless and free of matplotlib and Qt: the loader runs on a worker thread, and
``export_latex`` must not import matplotlib. Nothing here touches the results
frame; callers pass plain data (directory, run ids, signals, equations).
"""
from __future__ import annotations

import logging
import threading
import warnings
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pandas as pd

from chipify import buses as _buses

log = logging.getLogger("chipify.overlay_data")

#: One column of a waveform CSV.
Array = npt.NDArray[Any]

#: A curve transform: ``(x, y) -> (x, y)`` as drawn (the spectrum's FFT).
Transform = Callable[[Array, Array], tuple[Array, Array]]


# ── Reading ──────────────────────────────────────────────────────────────────

def _read_with_pandas(path: Path) -> dict[str, Array]:
    df = pd.read_csv(path)
    return {str(c): df[c].to_numpy() for c in df.columns}


def read_waveform_csv(path: str | Path) -> dict[str, Array]:
    """``column -> values`` of one per-run waveform CSV.

    The CSVs chipify writes (``persist_to_csv``) are a plain header plus
    numbers, which ``np.loadtxt`` parses several times faster than pandas.
    Anything else falls back to ``pd.read_csv`` so the result is always what
    pandas would give: a quoted or duplicated header, an empty cell (pandas
    writes NaN as one), text in a column, or a file with no data rows.

    Raises ``OSError`` for a missing or unreadable file, like ``read_csv``.
    """
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        header = fh.readline().rstrip("\r\n")
        cols = header.split(",")
        simple = (bool(header) and '"' not in header
                  and len(set(cols)) == len(cols) and all(cols))
        if simple:
            try:
                with warnings.catch_warnings():
                    # "input contained no data" for a header-only file.
                    warnings.simplefilter("ignore", UserWarning)
                    arr = np.loadtxt(fh, delimiter=",", ndmin=2, dtype=float)
            except ValueError:
                arr = None
            if arr is not None and arr.size and arr.shape[1] == len(cols):
                return {c: np.ascontiguousarray(arr[:, i])
                        for i, c in enumerate(cols)}
    return _read_with_pandas(p)


class WaveformCache:
    """Parsed waveform CSVs, least recently used first out, bounded in bytes.

    Keyed by ``(path, mtime_ns, size)``: a rerun that rewrites a file under the
    same name is read again. The arrays handed out are shared between callers
    and marked read-only, so a caller that wants to change one must copy it.
    Thread-safe; the parse itself runs outside the lock.
    """

    def __init__(self, max_bytes: int = 512 * 2**20) -> None:
        self.max_bytes = int(max_bytes)
        self._items: OrderedDict[tuple[str, int, int],
                                 tuple[dict[str, Array], int]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, path: str | Path) -> dict[str, Array]:
        p = Path(path)
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._items.get(key)
            if hit is not None:
                self._items.move_to_end(key)
                return hit[0]
        cols = read_waveform_csv(p)
        nbytes = 0
        for arr in cols.values():
            arr.flags.writeable = False
            nbytes += int(arr.nbytes)
        with self._lock:
            if key not in self._items and nbytes <= self.max_bytes:
                self._items[key] = (cols, nbytes)
                self._bytes += nbytes
                while self._bytes > self.max_bytes and self._items:
                    _k, (_c, n) = self._items.popitem(last=False)
                    self._bytes -= n
        return cols

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    @property
    def nbytes(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._items)


#: The process-wide cache every overlay surface shares.
CACHE = WaveformCache()


def read_frame(path: str | Path,
               equations: list[dict[str, str]] | None = None) -> pd.DataFrame:
    """One cached per-run CSV as a DataFrame, with *equations* applied."""
    df = pd.DataFrame(dict(CACHE.get(path)))
    if equations:
        from chipify.uikit.services.equation_service import apply_transient_equations
        df = apply_transient_equations(df, equations)
    return df


def run_id_of(path: Path) -> str:
    """The run id of ``run_<id>__<tb>.csv``."""
    return path.name[4:].split("__", 1)[0]


def csv_suffix(testbench: str) -> str:
    """What follows ``run_<id>`` in the file names of *testbench* (its name in
    the datasheet)."""
    return "__" + testbench.replace("/", "__").replace("\\", "__") + ".csv"


def csv_name(run_id: str, testbench: str) -> str:
    """The CSV file of one run of *testbench*."""
    return f"run_{run_id}{csv_suffix(testbench)}"


def matched_files(adir: str, run_ids: Iterable[str],
                  testbench: str = "") -> list[tuple[str, str]]:
    """``[(run_id, csv path), …]`` of the selected runs, sorted by file name.

    A run has one file per testbench that captured the analysis; *testbench*
    (its name in the datasheet) keeps only that one's. Sorted so the figure and the TeX export draw (and stack) the curves in the same order on
    every filesystem.
    """
    if not adir or not Path(adir).is_dir():
        return []
    wanted = set(run_ids)
    if not wanted:
        return []
    out = [(run_id_of(f), str(f)) for f in Path(adir).glob("run_*.csv")]
    out = [(rid, f) for rid, f in out if rid in wanted]
    if testbench:
        out = [(rid, f) for rid, f in out if Path(f).name == csv_name(rid, testbench)]
    out.sort(key=lambda rf: Path(rf[1]).name)
    return out


# ── Views ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ViewSpec:
    """How one waveform view reads its CSVs."""

    #: ``Analysis.kind`` whose CSVs it reads.
    kind: str
    #: The x column in those CSVs.
    x_col: str
    x_log: bool = False
    y_log: bool = False
    #: The panes the curves go to: ``("",)``, or the Bode's magnitude and phase.
    panes: tuple[str, ...] = ("",)


VIEWS: dict[str, ViewSpec] = {
    "transient": ViewSpec("transient", "time"),
    "dc": ViewSpec("dc", "sweep"),
    "ac": ViewSpec("ac", "frequency", x_log=True, panes=("mag", "phase")),
    "noise": ViewSpec("noise", "frequency", x_log=True, y_log=True),
    "spectrum": ViewSpec("transient", "time", x_log=True),
}


def time_autoscale(x_max: float) -> tuple[float, str]:
    """``(factor, unit)`` that puts a time axis reaching *x_max* s in s/ms/µs/ns."""
    if x_max >= 1.0:
        return 1.0, "s"
    if x_max >= 1e-3:
        return 1e3, "ms"
    if x_max >= 1e-6:
        return 1e6, "µs"
    return 1e9, "ns"


@dataclass
class Curve:
    """One drawn curve: *signal* of the run's *source* file, in *pane*."""

    run_id: str
    signal: str
    pane: str
    x: Array
    y: Array
    #: Index of the file it came from in :attr:`OverlayData.files`.
    source: int = 0
    #: The value behind the drawn line of a stacked plot's digital signal.
    decoded: _buses.Decoded | None = None


@dataclass
class Lane:
    """One pane of a stacked plot."""

    #: ``wave``: one signal's waveforms. ``bus``: the waveforms of a bus's bits.
    #: ``value``: a bus's value as a staircase per run. ``digital``: the block
    #: of rows, one per logic signal or per run of a digital bus.
    kind: str
    pane: str
    label: str = ""
    #: The :attr:`Curve.signal` names in it.
    signals: list[str] = field(default_factory=list)
    #: ``value``: how its numbers are written.
    bits: int = 1
    format: str = ""
    #: ``digital``: the row names from the top, row *i* centred at
    #: ``len(rows) - i - 0.5``.
    rows: list[str] = field(default_factory=list)

    @property
    def height(self) -> float:
        """Relative to an analog lane."""
        return max(0.5, 0.3 * len(self.rows)) if self.kind == "digital" else 1.0


@dataclass
class OverlayData:
    """Everything an overlay figure or its TeX export draws, already computed.

    ``x`` of a transient curve is in seconds; :attr:`x_scale` / :attr:`x_unit`
    are the display unit for the whole overlay.
    """

    view: str
    signals: list[str]
    #: ``[(run_id, path), …]`` of the selected runs' files, in drawing order.
    files: list[tuple[str, str]] = field(default_factory=list)
    curves: list[Curve] = field(default_factory=list)
    x_scale: float = 1.0
    x_unit: str = ""
    #: The first file that could not be read / curve the transform refused.
    first_error: str = ""
    transform_error: str = ""
    #: ``pane -> (xmin, xmax, ymin, ymax)`` over the drawable samples
    #: (positive ones on a log axis); absent for a pane with none.
    limits: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)
    cancelled: bool = False
    window: str = ""
    #: A stacked plot's panes from the top; empty for an overlay.
    lanes: list[Lane] = field(default_factory=list)
    #: The texts of its value boxes.
    texts: list[_buses.ValueText] = field(default_factory=list)
    #: signal -> ``(bits, format)`` of its digital buses.
    formats: dict[str, tuple[int, str]] = field(default_factory=dict)

    @property
    def spec(self) -> ViewSpec:
        return VIEWS[self.view]

    @property
    def stacked(self) -> bool:
        return bool(self.lanes)

    @property
    def panes(self) -> tuple[str, ...]:
        return tuple(ln.pane for ln in self.lanes) or self.spec.panes

    def value_text(self, curve: Curve, x: float) -> str:
        """What *curve*, a digital one, is worth at *x* (in the CSV's unit)."""
        value = curve.decoded.at(x) if curve.decoded is not None else None
        if value is None:
            return ""
        bits, fmt = self.formats.get(curve.signal, (1, "unsigned"))
        return _buses.format_value(value, bits, fmt, prefix=True)

    @property
    def run_ids(self) -> list[str]:
        """The run id of every matched file, as the style policy takes them."""
        return [rid for rid, _ in self.files]

    @property
    def n_runs(self) -> int:
        return len({rid for rid, _ in self.files})

    @property
    def n_curves(self) -> int:
        """Curves for the opacity rule: files × signals, as drawn since 0.2."""
        return len(self.files) * len(self.signals)

    @property
    def alpha(self) -> float:
        n = self.n_curves
        return 1.0 if n <= 50 else max(0.05, 50.0 / n)


def _extent(values: Array, log_axis: bool) -> tuple[float, float] | None:
    v = np.asarray(values, dtype=float)
    ok = np.isfinite(v)
    if log_axis:
        ok &= v > 0
    if not ok.any():
        return None
    v = v[ok]
    return float(v.min()), float(v.max())


def _signal_series(view: str, cols: dict[str, Any], sig: str,
                   transform: Transform | None) -> list[tuple[str, Array, Array]]:
    """``[(pane, x, y), …]`` that *sig* contributes in *view*."""
    spec = VIEWS[view]
    x = cols[spec.x_col]
    if view == "ac":
        from chipify.bode import continuous_phase
        out: list[tuple[str, Array, Array]] = []
        mag, ph = cols.get(f"{sig}_mag"), cols.get(f"{sig}_phase")
        if mag is not None:
            db = 20.0 * np.log10(np.maximum(np.abs(np.asarray(mag, dtype=float)), 1e-30))
            out.append(("mag", x, db))
        if ph is not None:
            out.append(("phase", x, np.asarray(continuous_phase(pd.Series(ph)))))
        return out
    if sig not in cols:
        return []
    y = cols[sig]
    if transform is not None:
        fx, fy = transform(np.asarray(x, dtype=float), np.asarray(y, dtype=float))
        return [("", fx, fy)]
    return [("", x, y)]


def _spectrum_transform(window: str) -> tuple[str, Transform]:
    from chipify import spectrum

    name = spectrum.check_window(window or spectrum.DEFAULT_WINDOW)

    def _to_spectrum(time: Array, values: Array) -> tuple[Array, Array]:
        freq, amp = spectrum.amplitude_spectrum(time, values, name, remove_dc=True)
        return freq[1:], spectrum.to_db(amp[1:])

    return name, _to_spectrum


#: Most runs a digital bus shows as rows of value boxes; more become staircases.
MAX_BUS_ROWS = 8

#: Half the height of a row's box or logic trace; rows are 1 apart.
_ROW_HALF = 0.36


def _box_outline(edges: Array, y: float) -> tuple[Array, Array]:
    """The boxes between *edges* as one line: along the top with a stroke down
    and up at every edge, back along the bottom. Upright strokes, so an edge
    is where it is at any zoom."""
    top, low = y + _ROW_HALF, y - _ROW_HALF
    inner = np.repeat(edges[1:-1], 3)
    xs = np.concatenate([edges[:1], edges[:1], inner, edges[-1:], edges[-1:], edges[:1]])
    ys = np.concatenate([[low, top], np.tile([top, low, top], len(edges) - 2),
                         [top, low, low]])
    return xs, ys


def _stairs(dec: _buses.Decoded, values: Iterable[float]) -> tuple[Array, Array]:
    return np.repeat(dec.edges, 2)[1:-1], np.repeat(np.asarray(list(values), dtype=float), 2)


def _stack(data: OverlayData, groups: Iterable[_buses.SignalGroup],
           loaded: list[tuple[int, str, dict[str, Any]]],
           cancel: Callable[[], bool] | None) -> None:
    """Fill *data* with the lanes and curves of a stacked plot."""
    x_col = data.spec.x_col
    digital = Lane("digital", "digital")
    #: ``(curve without y, row, box or logic)``: y needs the number of rows.
    rows: list[tuple[int, str, str, _buses.Decoded, int, bool]] = []

    def _levels(cols: dict[str, Any], names: Iterable[str]) -> Array:
        return np.array([np.asarray(cols[n], dtype=float) for n in names])

    def _wave(lane: Lane) -> None:
        for source, rid, cols in loaded:
            for sig in lane.signals:
                if sig in cols:
                    data.curves.append(Curve(rid, sig, lane.pane, np.asarray(cols[x_col]),
                                             np.asarray(cols[sig]), source))
        data.lanes.append(lane)

    for g in groups:
        if cancel is not None and cancel():
            data.cancelled = True
            return
        runs = [r for r in loaded if all(b in r[2] for b in g.bits)]
        if not runs:
            continue
        given = dict(g.thresholds)

        def _threshold(rid: str, levels: Array) -> float:
            own = given.get(rid)
            return _buses.auto_threshold(levels) if own is None else own

        fmt = g.format
        if not g.is_bus:
            fmt = "logic" if fmt == "logic" else "analog"
        elif fmt == "auto":
            stats = _buses.BusStats(len(g.bits))
            for _i, rid, cols in runs:
                levels = _levels(cols, g.bits)
                stats.add(cols[x_col], levels, _threshold(rid, levels))
            fmt = stats.format()

        if fmt == "analog":
            _wave(Lane("bus" if g.is_bus else "wave", g.name, g.name, list(g.bits)))
        elif fmt == "bits":
            for bit in reversed(g.bits):
                _wave(Lane("wave", bit, bit, [bit]))
        elif fmt == "logic":
            for bit in reversed(g.bits):
                row = len(digital.rows)
                digital.rows.append(bit)
                digital.signals.append(bit)
                for source, rid, cols in runs:
                    levels = _levels(cols, g.bits)
                    dec = _buses.decode(cols[x_col], _levels(cols, [bit]),
                                        _threshold(rid, levels))
                    if dec is not None:
                        rows.append((source, rid, bit, dec, row, False))
        else:
            n = len(g.bits)
            data.formats[g.name] = (n, fmt)
            decoded = []
            for source, rid, cols in runs:
                levels = _levels(cols, g.bits)
                dec = _buses.decode(cols[x_col], levels, _threshold(rid, levels))
                if dec is not None:
                    decoded.append((source, rid, dec))
            if len(decoded) > MAX_BUS_ROWS:
                for source, rid, dec in decoded:
                    shown = ([_buses.signed_value(v, n) for v in dec.values]
                             if fmt == "signed" else dec.values)
                    x, y = _stairs(dec, shown)
                    data.curves.append(Curve(rid, g.name, g.name, x, y, source, dec))
                data.lanes.append(Lane("value", g.name, g.name, [g.name], n, fmt))
                continue
            digital.signals.append(g.name)
            for k, (source, rid, dec) in enumerate(decoded):
                rows.append((source, rid, g.name, dec, len(digital.rows), True))
                run = f"#{int(rid)}" if rid.isdigit() else rid
                digital.rows.append(
                    (f"{g.name} {fmt}" if k == 0 else "")
                    + (f"  {run}" if len(decoded) > 1 else ""))

    for source, rid, name, dec, row, box in rows:
        y0 = len(digital.rows) - row - 0.5
        if box:
            x, y = _box_outline(dec.edges, y0)
            bits, fmt = data.formats[name]
            data.texts += [
                _buses.ValueText("digital", float(a), float(b), y0,
                                 _buses.format_value(v, bits, fmt))
                for a, b, v in zip(dec.edges[:-1], dec.edges[1:], dec.values)]
        else:
            x, y = _stairs(dec, (y0 + _ROW_HALF * (2 * v - 1) for v in dec.values))
        data.curves.append(Curve(rid, name, "digital", x, y, source, dec))
    if digital.rows:
        data.lanes.append(digital)


def load_overlay(
    view: str,
    adir: str,
    run_ids: Iterable[str],
    signals: Iterable[str],
    *,
    equations: list[dict[str, str]] | None = None,
    window: str = "",
    testbench: str = "",
    groups: Iterable[_buses.SignalGroup] = (),
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
    cache: WaveformCache | None = None,
) -> OverlayData:
    """Read and compute every curve of one overlay.

    *view* is a key of :data:`VIEWS`. *equations* are the datasheet's
    ``transient_equations`` (computed per file, a failing one skipped);
    *window* is the spectrum's FFT window (an unknown name raises ValueError
    before anything is read). *testbench* leaves out every other testbench's
    files, whose signals may have the same names. *groups* (their bits are the
    *signals*) asks for a stacked plot instead: a lane per signal or bus, see
    :class:`Lane`; its thresholds are per run already. *cancel* is polled between files; a cancelled
    load returns with ``cancelled`` set. *progress* gets ``(done, total)``.
    """
    spec = VIEWS[view]
    signals = list(signals)
    groups = tuple(groups)
    loaded: list[tuple[int, str, dict[str, Any]]] = []
    transform = None
    data = OverlayData(view=view, signals=signals)
    if view == "spectrum":
        data.window, transform = _spectrum_transform(window)
    data.files = matched_files(adir, run_ids, testbench) if signals else []
    cache = cache or CACHE

    total = len(data.files)
    x_max = 0.0
    for i, (rid, path) in enumerate(data.files):
        if cancel is not None and cancel():
            data.cancelled = True
            return data
        try:
            cols: dict[str, Any] = cache.get(path)
        except Exception as exc:  # noqa: BLE001 — recorded, the overlay goes on
            if not data.first_error:
                data.first_error = str(exc)
            continue
        if spec.x_col not in cols:
            continue
        if equations:
            from chipify.uikit.services.equation_service import apply_transient_equations
            df = apply_transient_equations(pd.DataFrame(dict(cols)), equations)
            cols = {str(c): df[c].to_numpy() for c in df.columns}
        if groups:
            loaded.append((i, rid, cols))
        for sig in (() if groups else signals):
            try:
                series = _signal_series(view, cols, sig, transform)
            except ValueError as exc:
                if not data.transform_error:
                    data.transform_error = f"run {rid}, {sig}: {exc}"
                continue
            for pane, x, y in series:
                data.curves.append(Curve(rid, sig, pane, np.asarray(x), np.asarray(y), i))
        if view == "transient":
            ext = _extent(np.abs(np.asarray(cols[spec.x_col], dtype=float)), False)
            if ext:
                x_max = max(x_max, ext[1])
        if progress is not None:
            progress(i + 1, total)

    if groups:
        _stack(data, groups, loaded, cancel)

    if view == "transient" and data.curves:
        data.x_scale, data.x_unit = time_autoscale(x_max)

    for pane in data.panes:
        xs = [c for c in data.curves if c.pane == pane]
        x_ext = [e for e in (_extent(c.x, spec.x_log) for c in xs) if e]
        y_ext = [e for e in (_extent(c.y, spec.y_log) for c in xs) if e]
        if x_ext and y_ext:
            data.limits[pane] = (min(e[0] for e in x_ext) * data.x_scale,
                                 max(e[1] for e in x_ext) * data.x_scale,
                                 min(e[0] for e in y_ext),
                                 max(e[1] for e in y_ext))
    return data
