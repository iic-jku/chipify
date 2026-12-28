# Copyright (c) 2026 Santiago Hofwimmer
"""
analyses.py – Analysis-type abstraction for Chipify.

A ``Test`` may declare zero or more ``Analysis`` instances:

  - ``TransientAnalysis`` – ``.tran`` waveforms
  - ``DCSweepAnalysis``   – ``.dc`` sweep curves
  - ``ACAnalysis``        – ``.ac`` magnitude / phase (Bode)
  - ``NoiseAnalysis``     – ``.noise`` spectral densities

Each subclass knows:

  - which ngspice ``.control`` line(s) capture its vectors,
  - which Jinja variable carries its per-run tab-file path,
  - how to serialise its signals from a parsed .raw dict (VACASK path),
  - how to convert the engine's whitespace .tab output into the canonical
    per-run CSV that the GUI plotter and equation evaluator consume.

Per-run CSV layout
------------------
The ``<sig>`` columns carry chipify's names (``Analysis.signals``: the
datasheet's ``alias:`` when one is set); the capture lines ask the engine for
the testbench's names (``Analysis.sources``).

  transient: ``time, <sig0>, <sig1>, ...``                  (real)
  dc:        ``sweep, <sig0>, <sig1>, ...``                 (real)
  ac:        ``frequency, <sig0>_mag, <sig0>_phase, ...``   (linear V, degrees)
  noise:     ``frequency, <sig0>, <sig1>, ...``             (V/√Hz)

VACASK tab layout (single-X column, written by ``write_tab_from_raw``)
----------------------------------------------------------------------
  transient: ``time  sig0  sig1  ...``
  dc:        ``sweep sig0  sig1  ...``
  ac:        ``freq  mag0  phase0  mag1  phase1  ...``
  noise:     ``freq  sig0  sig1  ...``

ngspice tab layout (paired, written by ``wrdata``)
--------------------------------------------------
  transient: ``time sig0  time sig1  ...``       (2*n_sigs cols)
  dc:        ``sweep sig0 sweep sig1 ...``       (2*n_sigs cols)
  ac:        ``freq mag0  freq phase0  freq mag1 freq phase1 ...`` (4*n_sigs cols)
  noise:     ``freq sig0  freq sig1  ...``       (2*n_sigs cols)

``persist_to_csv`` auto-detects which layout the .tab file uses.
"""
from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("chipify.analyses")


_RE_SANITISE = re.compile(r"[^a-zA-Z0-9_]")


def _sanitise_vec_name(name: str) -> str:
    """Turn a SPICE signal like ``v(out)`` into an ngspice ``let`` vector name."""
    return _RE_SANITISE.sub("_", name).strip("_") or "x"


_RE_NODE_VOLTAGE = re.compile(r"""^\s*v\(\s*["']?([^()\s,"']+)["']?\s*\)\s*$""", re.IGNORECASE)


def net_of(signal: str) -> str | None:
    """The net of a signal written ``v(net)``, None for any other form."""
    m = _RE_NODE_VOLTAGE.match(signal)
    return m.group(1) if m else None


def ngspice_vector(signal: str) -> str:
    """*signal* as ngspice commands accept it.

    ``v(d[3])`` is a syntax error in ``wrdata`` and ``v(d<1>)`` a redirection;
    the quoted net name works for both, also in ``save`` and ``mag()``.
    """
    net = net_of(signal)
    return f'"{net}"' if net and re.search(r"[\[\]<>]", net) else signal


def _read_tab(tab_path: str) -> pd.DataFrame | None:
    """Read a whitespace-separated .tab file. Returns None on empty / parse error."""
    try:
        df = pd.read_csv(tab_path, sep=r"\s+", header=None, comment="*")
    except Exception as exc:
        log.warning("Could not read tab file %s: %s", tab_path, exc)
        return None
    if df.empty:
        return None
    return df


def _write_tab_columns(out_path: str, x_vec: np.ndarray,
                       y_vecs: list[np.ndarray]) -> None:
    """Write a single-X-column tab file: ``x y0 y1 ...`` rows."""
    cols = [np.asarray(x_vec, dtype=float)] + [np.asarray(v, dtype=float)
                                               for v in y_vecs]
    n = min(len(c) for c in cols)
    try:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            for i in range(n):
                fh.write("  ".join(f"{c[i]:.6e}" for c in cols) + "\n")
    except Exception as exc:
        log.warning("Could not write tab %s: %s", out_path, exc)


def _lookup_signal(bucket: dict, name: str) -> np.ndarray | None:
    """Find a signal in a parsed raw bucket, trying common naming variants."""
    name_lc = name.lower()
    candidates = (
        name_lc,
        _sanitise_vec_name(name_lc),
        f"v({name_lc})",
        f"i({name_lc})",
    )
    net = net_of(name_lc)
    if net:
        # ngspice's spelling: v(x1.tail) is x1:tail in a VACASK .raw.
        candidates += (net, net.replace(".", ":"))
    for c in candidates:
        if c in bucket:
            return bucket[c]
    return None


class CaptureError(Exception):
    """A declared analysis signal is missing from the simulator's output."""


def _lookup_signals(bucket: dict, signals: list[str]) -> list[np.ndarray]:
    """Every declared signal from *bucket*, or ``CaptureError`` naming the missing.

    A missing signal used to be written as a column of zeros, which persisted
    as an apparently successful waveform CSV: a misspelled signal name plotted
    as a flat line at 0 instead of failing the capture. ngspice's ``wrdata``
    writes nothing for an unknown vector, so both engines now agree.
    """
    found: list[np.ndarray] = []
    missing: list[str] = []
    for sig in signals:
        v = _lookup_signal(bucket, sig)
        if v is None:
            missing.append(sig)
        else:
            found.append(v)
    if missing:
        available = sorted(k for k in bucket if not k.startswith("__"))
        raise CaptureError(
            f"signal(s) {missing} not in the .raw output; "
            f"available: {available[:40]}"
        )
    return found


# ── Analysis hierarchy ────────────────────────────────────────────────────────

class Analysis(ABC):
    """One analysis (transient/dc/ac/noise) captured from a testbench."""

    kind: str = ""
    x_axis_label: str = ""
    csv_x_col: str = ""

    def __init__(self, signals: list[str], sources: list[str] | None = None) -> None:
        # chipify's names for the signals (the datasheet's ``alias:`` when one
        # is set): the per-run CSV columns, which plots, transient equations
        # and reports read.
        self.signals = list(signals)
        # The testbench's names (``v(out)``): what the engine captures. Only
        # the capture reads them.
        self.sources = list(sources) if sources is not None else list(self.signals)
        if len(self.sources) != len(self.signals):
            raise ValueError(
                f"{len(self.signals)} signal name(s) for {len(self.sources)} source(s)")

    @abstractmethod
    def ngspice_inject(self) -> str:
        """Lines spliced into the ``.control`` block before ``.endc``.

        Includes the ``setplot <kind>1`` switch so ``wrdata`` pulls from the
        right vector store. The Jinja2 placeholder is filled per worker call.
        """

    @abstractmethod
    def jinja_var(self) -> str:
        """Name of the Jinja2 variable holding this analysis's tab-file path."""

    @abstractmethod
    def write_tab_from_raw(self, bucket: dict, out_path: str) -> None:
        """VACASK path: serialise this analysis's signals from a parsed .raw
        bucket into a tab file that ``persist_to_csv`` can ingest.

        Raises ``CaptureError`` and writes nothing when a declared signal is
        not in *bucket*."""

    @abstractmethod
    def persist_to_csv(self, src_tab: str, dest_csv: str) -> None:
        """Convert the .tab file produced by either engine into the canonical
        per-run CSV layout. Removes the .tab file on success."""


class TransientAnalysis(Analysis):
    kind = "transient"
    x_axis_label = "Time"
    csv_x_col = "time"

    def jinja_var(self) -> str:
        return "tran_out_path"

    def ngspice_inject(self) -> str:
        sigs = " ".join(ngspice_vector(s) for s in self.sources)
        return (
            "setplot tran1\n"
            f"wrdata {{{{ {self.jinja_var()} }}}} {sigs}"
        )

    def write_tab_from_raw(self, bucket: dict, out_path: str) -> None:
        x_vec = bucket.get("__x__")
        if x_vec is None:
            x_vec = bucket.get("time")
        if x_vec is None:
            return
        y_vecs = [np.asarray(v, dtype=float).real
                  for v in _lookup_signals(bucket, self.sources)]
        _write_tab_columns(out_path, x_vec, y_vecs)

    def persist_to_csv(self, src_tab: str, dest_csv: str) -> None:
        try:
            df = _read_tab(src_tab)
            if df is None:
                return
            ncols = len(df.columns)
            n_sigs = len(self.signals)
            result = pd.DataFrame()
            result[self.csv_x_col] = df.iloc[:, 0]
            if ncols >= 2 * n_sigs and n_sigs > 0:
                # Paired layout: x sig0 x sig1 ...
                for i, sig in enumerate(self.signals):
                    col_idx = 2 * i + 1
                    if col_idx < ncols:
                        result[sig] = df.iloc[:, col_idx]
            else:
                # Single-X layout: x sig0 sig1 ...
                cols = min(ncols - 1, n_sigs)
                for i in range(cols):
                    result[self.signals[i]] = df.iloc[:, i + 1]
            Path(dest_csv).parent.mkdir(parents=True, exist_ok=True)
            result.to_csv(dest_csv, index=False)
        except Exception as exc:
            log.warning("Could not persist %s data %s → %s: %s",
                        self.kind, src_tab, dest_csv, exc)
        finally:
            try:
                Path(src_tab).unlink(missing_ok=True)
            except OSError:
                pass


class DCSweepAnalysis(Analysis):
    kind = "dc"
    x_axis_label = "Sweep"
    csv_x_col = "sweep"

    def jinja_var(self) -> str:
        return "dc_out_path"

    def ngspice_inject(self) -> str:
        sigs = " ".join(ngspice_vector(s) for s in self.sources)
        return (
            "setplot dc1\n"
            f"wrdata {{{{ {self.jinja_var()} }}}} {sigs}"
        )

    def write_tab_from_raw(self, bucket: dict, out_path: str) -> None:
        x_vec = bucket.get("__x__")
        if x_vec is None:
            return
        y_vecs = [np.asarray(v, dtype=float).real
                  for v in _lookup_signals(bucket, self.sources)]
        _write_tab_columns(out_path, x_vec, y_vecs)

    persist_to_csv = TransientAnalysis.persist_to_csv  # same layout / handling


class ACAnalysis(Analysis):
    """AC small-signal analysis → Bode magnitude (linear V) and phase (deg)."""

    kind = "ac"
    x_axis_label = "Frequency"
    csv_x_col = "frequency"

    def jinja_var(self) -> str:
        return "ac_out_path"

    def ngspice_inject(self) -> str:
        # For each requested signal emit two ngspice vectors (mag + phase),
        # then wrdata them. We name the let-vectors deterministically so the
        # tab file's column order is known.
        lines: list[str] = ["setplot ac1"]
        let_names: list[str] = []
        for sig in self.sources:
            safe = _sanitise_vec_name(sig)
            vec = ngspice_vector(sig)
            mag_v = f"_ac_mag_{safe}"
            ph_v = f"_ac_phase_{safe}"
            lines.append(f"let {mag_v} = mag({vec})")
            lines.append(f"let {ph_v} = (180/pi)*ph({vec})")
            let_names.extend([mag_v, ph_v])
        lines.append(f"wrdata {{{{ {self.jinja_var()} }}}} " + " ".join(let_names))
        return "\n".join(lines)

    def write_tab_from_raw(self, bucket: dict, out_path: str) -> None:
        x_vec = bucket.get("__x__")
        # No `or`-chaining here: the values are numpy arrays, whose truth
        # value is ambiguous (raises ValueError for length > 1).
        if x_vec is None:
            x_vec = bucket.get("frequency")
        if x_vec is None:
            x_vec = bucket.get("freq")
        if x_vec is None:
            return
        x_arr = np.asarray(x_vec, dtype=float).real
        y_vecs: list[np.ndarray] = []
        for v in _lookup_signals(bucket, self.sources):
            z = np.asarray(v, dtype=complex)
            y_vecs.append(np.abs(z))
            y_vecs.append(np.degrees(np.angle(z)))
        _write_tab_columns(out_path, x_arr, y_vecs)

    def persist_to_csv(self, src_tab: str, dest_csv: str) -> None:
        try:
            df = _read_tab(src_tab)
            if df is None:
                return
            ncols = len(df.columns)
            n_sigs = len(self.signals)
            n_yvecs = 2 * n_sigs  # mag + phase per signal
            result = pd.DataFrame()
            result[self.csv_x_col] = df.iloc[:, 0]
            if ncols >= 2 * n_yvecs and n_yvecs > 0:
                # Paired ngspice layout: freq mag0 freq phase0 freq mag1 ...
                col_names: list[str] = []
                for sig in self.signals:
                    col_names.append(f"{sig}_mag")
                    col_names.append(f"{sig}_phase")
                for i, name in enumerate(col_names):
                    col_idx = 2 * i + 1
                    if col_idx < ncols:
                        result[name] = df.iloc[:, col_idx]
            else:
                # Single-X layout: freq mag0 phase0 mag1 phase1 ...
                col_names = []
                for sig in self.signals:
                    col_names.append(f"{sig}_mag")
                    col_names.append(f"{sig}_phase")
                cols = min(ncols - 1, n_yvecs)
                for i in range(cols):
                    result[col_names[i]] = df.iloc[:, i + 1]
            Path(dest_csv).parent.mkdir(parents=True, exist_ok=True)
            result.to_csv(dest_csv, index=False)
        except Exception as exc:
            log.warning("Could not persist ac data %s → %s: %s",
                        src_tab, dest_csv, exc)
        finally:
            try:
                Path(src_tab).unlink(missing_ok=True)
            except OSError:
                pass


class NoiseAnalysis(Analysis):
    """Small-signal noise analysis → noise spectral densities in V/√Hz.

    ngspice's ``noise`` leaves two plots: ``noise1`` with the densities over
    frequency (``onoise_spectrum``, ``inoise_spectrum`` and one
    ``onoise_<device>`` per noisy device, in V/√Hz) and ``noise2`` with the
    integrated totals, which is the current plot afterwards. The capture reads
    ``noise1``; the totals are scalars, which the testbench captures like any
    other measurement.

    VACASK writes power densities instead: ``onoise`` and ``n(<instance>)`` in
    V²/Hz, and ``gain`` as the power gain from the input source. Its values
    are stored as their square roots, so every noise CSV is in V/√Hz whichever
    engine wrote it (``gain`` becomes the voltage gain's magnitude).
    """

    kind = "noise"
    x_axis_label = "Frequency"
    csv_x_col = "frequency"

    def jinja_var(self) -> str:
        return "noise_out_path"

    def ngspice_inject(self) -> str:
        sigs = " ".join(ngspice_vector(s) for s in self.sources)
        return (
            "setplot noise1\n"
            f"wrdata {{{{ {self.jinja_var()} }}}} {sigs}"
        )

    def write_tab_from_raw(self, bucket: dict, out_path: str) -> None:
        x_vec = bucket.get("__x__")
        if x_vec is None:
            x_vec = bucket.get("frequency")
        if x_vec is None:
            return
        x_arr = np.asarray(x_vec, dtype=float).real
        # abs() as VACASK itself does when it sums the contributions: a
        # Verilog-A noise source may report a negative density to mark a sign
        # change of its modulation.
        y_vecs = [np.sqrt(np.abs(np.asarray(v)))
                  for v in _lookup_signals(bucket, self.sources)]
        _write_tab_columns(out_path, x_arr, y_vecs)

    persist_to_csv = TransientAnalysis.persist_to_csv  # same layout / handling


ANALYSIS_KIND_TO_CLASS: dict[str, type[Analysis]] = {
    "transient": TransientAnalysis,
    "dc":        DCSweepAnalysis,
    "ac":        ACAnalysis,
    "noise":     NoiseAnalysis,
}


SCHEMA_KEY_TO_CLASS: dict[str, type[Analysis]] = {
    "transient_signals": TransientAnalysis,
    "dc_signals":        DCSweepAnalysis,
    "ac_signals":        ACAnalysis,
    "noise_signals":     NoiseAnalysis,
}
