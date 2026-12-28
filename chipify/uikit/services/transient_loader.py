# Copyright (c) 2026 Santiago Hofwimmer
"""
transient_loader.py – Helpers for loading analysis-result CSV files.

Historically this module was transient-only. It now serves every analysis
kind (transient / dc / ac / noise) via the generic ``resolve_analysis_dir`` and
``load_analysis_df`` helpers. The transient-specific wrappers below keep the
old public API working so callers don't all need updating at once.

The on-disk layout is::

    {OUT_DIR}/analysis_data/{kind}/{timestamp}/run_<id>__<tb>.csv

with a fallback to the legacy ``{OUT_DIR}/tran_data/{timestamp}/`` location
for transient when no ``analysis_data`` directory exists.

No tkinter imports.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import pandas as pd

from chipify import buses as _buses

log = logging.getLogger("chipify.uikit.services.transient")


#: UI label -> waveform view. One definition, shared by the Plots tab and the
#: Multi-plot dashboard cell so their selectors cannot drift apart. A view is
#: what is drawn (``plot_manager.WAVEFORM_DRAWERS``); the analysis kind whose
#: CSVs it reads is :data:`VIEW_KINDS`.
KIND_LABELS: dict[str, str] = {"Transient": "transient", "DC Sweep": "dc",
                               "Bode": "ac", "Noise": "noise",
                               "Spectrum": "spectrum"}

#: Waveform view -> ``Analysis.kind`` as written on disk and in
#: ``df.attrs["analysis_dirs"]``. The spectrum is a view of the transient
#: data, not an analysis of its own: it needs no capture of its own and no
#: change to the testbench. The noise view is the captured ``.noise``
#: analysis (``noise_signals``), not a spectrum of a transient.
VIEW_KINDS: dict[str, str] = {"transient": "transient", "dc": "dc", "ac": "ac",
                              "noise": "noise", "spectrum": "transient"}


def view_for_label(label: str) -> str:
    """Waveform view for a UI label, defaulting to transient."""
    return KIND_LABELS.get(label, "transient")


def kind_for_label(label: str) -> str:
    """Analysis kind whose CSVs a UI label's view reads, defaulting to transient."""
    return VIEW_KINDS[view_for_label(label)]


def pad_run_id(value: Any) -> str:
    """Zero-pad a run id to the six digits used in ``run_<id>__<tb>.csv``.

    Necessary because a results frame read back from CSV parses ``run_id`` as
    an integer, so a plain ``astype(str)`` yields ``"4"`` where the waveform
    file is ``run_000004__tb.csv`` — and the overlay then silently matches no
    files at all for every loaded run.
    """
    return str(value).strip().zfill(6)


def padded_run_ids(df: pd.DataFrame) -> list[str]:
    """Every run id in *df*, zero-padded (empty when the column is absent)."""
    if df is None or "run_id" not in df.columns:
        return []
    return [pad_run_id(v) for v in df["run_id"]]


#: Canonical run-selection modes. The Plots tab, the dashboard cell and a
#: datasheet's ``runs:`` key all resolve to these, so the GUI labels and the
#: YAML vocabulary cannot drift apart again.
RUN_MODE_ALL = "all_valid"
RUN_MODE_FAILING = "failing"
RUN_MODE_FIRST = "first"
RUN_MODE_CUSTOM = "custom"
RUN_MODES = (RUN_MODE_ALL, RUN_MODE_FAILING, RUN_MODE_FIRST, RUN_MODE_CUSTOM)

#: UI label -> canonical mode, for the two waveform surfaces.
RUN_MODE_LABELS: dict[str, str] = {
    "All Valid": RUN_MODE_ALL,
    "Failing Only": RUN_MODE_FAILING,
    "First N": RUN_MODE_FIRST,
    "Custom IDs": RUN_MODE_CUSTOM,
}

def parse_run_mode(value: str) -> tuple[str, int]:
    """Split a ``runs:`` value into ``(mode, n)``.

    Accepts the canonical tokens and the ``first:N`` shorthand, plus the UI
    labels, so one function serves the datasheet and both waveform surfaces.
    """
    text = str(value or RUN_MODE_ALL).strip()
    if text in RUN_MODE_LABELS:
        return RUN_MODE_LABELS[text], 10
    token, _, count = text.lower().partition(":")
    token = token.strip()
    if token not in RUN_MODES:
        raise ValueError(
            f"unknown run selection {text!r}; expected one of "
            f"{', '.join(RUN_MODES)} (or 'first:N')"
        )
    try:
        n = int(count) if count.strip() else 10
    except ValueError:
        raise ValueError(f"invalid run count in {text!r}") from None
    return token, n


def select_run_ids(df: pd.DataFrame, mode: str = RUN_MODE_ALL, *,
                   n: int = 10, custom: str = "") -> list[str]:
    """Zero-padded run ids for a waveform overlay.

    The single implementation behind the Plots tab, the dashboard cell and a
    datasheet's ``reports:`` ``runs:`` key — which previously each had their own
    copy, with two different vocabularies between them.

    Every selected run is returned: "First N" with N = 2000 overlays 2000 runs.
    There used to be a cap of 500, which silently cut larger selections; the
    GUI now loads overlays on a worker thread and draws them in batches, so a
    large selection costs time instead of a frozen window.
    """
    if df is None or "run_id" not in df.columns:
        return []
    token, parsed_n = parse_run_mode(mode)
    if token == RUN_MODE_FIRST and parsed_n != 10:
        n = parsed_n

    if token == RUN_MODE_CUSTOM:
        ids = [pad_run_id(r) for r in str(custom).replace(",", " ").split() if r.strip()]
    elif token == RUN_MODE_FAILING:
        if "global_pass" not in df.columns:
            return []
        ids = padded_run_ids(df[df["global_pass"] == False])  # noqa: E712
    elif token == RUN_MODE_FIRST:
        ids = padded_run_ids(_valid(df).head(n))
    else:
        ids = padded_run_ids(_valid(df))
    return ids


def _valid(df: pd.DataFrame) -> pd.DataFrame:
    from chipify import data_loader as _dl
    return _dl.valid_rows(df)


def run_pass_map(df: pd.DataFrame) -> dict[str, bool]:
    """``run_id -> passed`` for every run in *df*.

    Keys are zero-padded to six digits to match the ``run_<id>__<tb>.csv``
    filenames the overlay plotters parse.
    """
    if df is None or "run_id" not in df.columns or "global_pass" not in df.columns:
        return {}
    pairs = df[["run_id", "global_pass"]].dropna(subset=["run_id"])
    return {pad_run_id(rid): bool(ok)
            for rid, ok in zip(pairs["run_id"], pairs["global_pass"])}


def run_group_map(df: pd.DataFrame, group_col: str) -> dict[str, Any]:
    """``run_id -> value of *group_col*`` for every run in *df*.

    Lets a waveform overlay colour its curves by a swept input parameter
    (``temp``, ``corner``, …) instead of by bare run index. Same zero-padded
    keys as :func:`run_pass_map`. An unknown or unset column yields ``{}``,
    which the plotters read as "no grouping".
    """
    if (df is None or not group_col or group_col == "None"
            or "run_id" not in df.columns or group_col not in df.columns):
        return {}
    pairs = df[["run_id", group_col]].dropna(subset=["run_id"])
    return {pad_run_id(rid): val
            for rid, val in zip(pairs["run_id"], pairs[group_col])}


def list_kind_signals(stim: Any, kind: str) -> list[str]:
    """Signals declared for one analysis *kind*, in declaration order.

    Transient additionally offers the datasheet's ``transient_equations:``
    results, which are computed per run when the waveform is drawn.
    """
    seen: list[str] = []
    for test in getattr(stim, "tests", None) or []:
        for an in getattr(test, "analyses", None) or []:
            if an.kind != kind:
                continue
            for sig in an.signals:
                if sig not in seen:
                    seen.append(sig)
    if kind == "transient":
        from chipify.uikit.services import equation_service as _eq_svc
        for eq in _eq_svc.transient_equations(stim):
            name = (eq.get("name") or "").strip()
            if name and name not in seen:
                seen.append(name)
    return seen


#: The waveform views that can be stacked.
STACKED_VIEWS = ("transient", "dc")

#: UI label -> ``layout:`` value, for every surface that draws waveforms.
LAYOUT_LABELS: dict[str, str] = {"Overlay": "overlay", "Stacked": "stacked"}
LAYOUT_TIP = ("Overlay: every curve in one set of axes. Stacked: one lane per "
              "analog signal or bus over a shared axis, digital signals as rows "
              "below them.")


def signal_choices(stim: Any, kind: str) -> list[tuple[str, _buses.Bus | None]]:
    """What a signal list offers for *kind*: ``(name, bus or None)``, every bus
    once in place of its first bit."""
    return _buses.with_buses(list_kind_signals(stim, kind))


def bus_thresholds(df: pd.DataFrame, run_ids: list[str], key: str,
                    text: str) -> dict[str, float]:
    """``run_id -> volts`` of a ``threshold:``, a number or an expression of the
    parameters. Raises ValueError with a message for the user."""
    try:
        return dict.fromkeys(run_ids, float(text))
    except ValueError:
        pass
    import numpy as np

    from chipify.expression import ExpressionError, SafeEvaluator
    what = f"The threshold {text!r} of {key} in the datasheet's 'buses:' "
    rows = df.assign(run_id=padded_run_ids(df)).drop_duplicates("run_id").set_index("run_id")
    rows = rows.loc[[r for r in run_ids if r in rows.index]]
    names = {str(c): pd.to_numeric(rows[c], errors="coerce").to_numpy(dtype=float)
             for c in rows.columns if str(c).isidentifier()}
    try:
        value = np.asarray(SafeEvaluator().evaluate_scalar(text, names), dtype=float)
        values = np.broadcast_to(value, (len(rows),))
    except (ExpressionError, TypeError, ValueError) as exc:
        raise ValueError(f"{what}cannot be computed:\n{exc}") from None
    if not np.isfinite(values).all():
        raise ValueError(f"{what}is no number for every selected run.")
    return dict(zip(rows.index, values.tolist()))


def waveform_selection(stim: Any, df: pd.DataFrame | None, kind: str, names: list[str],
                       run_ids: list[str], stacked: bool,
                       available: list[str] | None = None) -> dict[str, Any]:
    """The signals to read for the selected *names*, which may be buses, and
    with *stacked* the lanes to draw them in.

    ``{"signals": …, "groups": …, "error": …}``, as the overlay loader's request
    takes them. *available* are the signals the buses are looked for in, by
    default the datasheet's, whose order an overlay then keeps.
    """
    ordered = available is None
    available = list_kind_signals(stim, kind) if available is None else available
    signals = _buses.expand(names, available)
    if ordered and not stacked:
        place = {sig: i for i, sig in enumerate(available)}
        signals.sort(key=lambda sig: place.get(sig, len(place)))
    if not stacked:
        return {"signals": signals, "groups": (), "error": ""}
    settings = getattr(stim, "buses", None) or {}
    thresholds: dict[str, dict[str, float]] = {}
    error = ""
    for name in names:
        key = _buses.settings_key(name, available)
        own = settings.get(key)
        if own is not None and own.threshold and df is not None:
            try:
                thresholds[key] = bus_thresholds(df, run_ids, key, own.threshold)
            except ValueError as exc:
                error = error or str(exc)
    return {"signals": signals, "error": error,
            "groups": _buses.make_groups(names, available, settings, thresholds)}


# ── Generic helpers ──────────────────────────────────────────────────────────

def resolve_analysis_dir(df: pd.DataFrame, out_dir: str | os.PathLike[str],
                         kind: str,
                         meta: dict[str, Any] | None = None) -> str:
    """
    Find the per-run CSV directory for ``kind`` (transient/dc/ac/noise).

    Strategy (first match wins):
    1. ``df.attrs["analysis_dirs"][kind]`` — set by run_sim when CSVs are written.
    2. ``df.attrs["tran_dir"]`` — back-compat alias for kind="transient".
    3. *meta* — a run_meta sidecar dict for the loaded history run
       (``analysis_dirs`` / legacy ``tran_dir`` keys). Checked before the
       pointer files so an older history run resolves to its own data, not
       the most recent run's. Relative entries are taken relative to
       *out_dir*, the run's output root.
    4. ``{out_dir}/analysis_data/{kind}/.latest`` pointer file (and the
       legacy ``{out_dir}/tran_data/.latest`` for transient).
    5. Newest sub-directory under ``{out_dir}/analysis_data/{kind}/``.
    6. (transient only) newest sub-directory under the legacy ``{out_dir}/tran_data/``.

    Steps 4-6 are guesses for runs that recorded no waveform directories at
    all. A run that recorded them is authoritative: when its directory for
    *kind* is gone (or it never captured *kind*), the result is ``""``. The
    guesses used to substitute a newer run's curves without any warning.
    """
    out_path = Path(out_dir)
    recorded = False

    # 1. DataFrame attribute set by the live simulation run.
    if hasattr(df, "attrs"):
        adirs = df.attrs.get("analysis_dirs", {})
        if isinstance(adirs, dict) and adirs:
            recorded = True
            d = str(adirs.get(kind, "") or "")
            if d and Path(d).is_dir():
                return d
        # 2. Back-compat alias for transient.
        if kind == "transient":
            d = str(df.attrs.get("tran_dir", "") or "")
            recorded = recorded or bool(d)
            if d and Path(d).is_dir():
                return d

    # 3. History run's meta sidecar.
    if isinstance(meta, dict):
        meta_adirs = meta.get("analysis_dirs", {})
        candidates = [str(meta_adirs.get(kind, "") or "")
                      if isinstance(meta_adirs, dict) else ""]
        if kind == "transient":
            candidates.append(str(meta.get("tran_dir", "") or ""))
        recorded = recorded or bool(isinstance(meta_adirs, dict) and meta_adirs)
        for d in candidates:
            if not d:
                continue
            recorded = True
            p = Path(d) if Path(d).is_absolute() else out_path / d
            if p.is_dir():
                return str(p)

    if recorded:
        log.debug("No %s waveform directory left for this run.", kind)
        return ""

    # 4. Pointer files.
    pointers = [out_path / "analysis_data" / kind / ".latest"]
    if kind == "transient":
        pointers.append(out_path / "tran_data" / ".latest")
    for ptr in pointers:
        if ptr.exists():
            try:
                d = ptr.read_text(encoding="utf-8").strip()
                if d and Path(d).is_dir():
                    return d
            except Exception:
                pass

    # 5. Newest timestamped subdir under analysis_data/<kind>/.
    newest = _newest_subdir(out_path / "analysis_data" / kind)
    if newest:
        return newest

    # 6. Legacy transient location.
    if kind == "transient":
        legacy = _newest_subdir(out_path / "tran_data")
        if legacy:
            return legacy

    return ""


def _newest_subdir(base: str | os.PathLike[str]) -> str:
    base = Path(base)
    if not base.is_dir():
        return ""
    subdirs = [
        d for d in base.iterdir()
        if d.is_dir() and not d.name.startswith(".")
    ]
    if not subdirs:
        return ""
    subdirs.sort(key=lambda p: p.name, reverse=True)
    return str(subdirs[0])


def list_analysis_signals(adir: str, kind: str) -> list[str]:
    """
    Return the union of plottable signal names found in CSVs under *adir*.

    For ac data, signals come paired as ``<sig>_mag`` / ``<sig>_phase``; this
    helper collapses them back to ``<sig>`` so the GUI picker shows one entry
    per requested signal. The Bode plotter then reads both columns by suffix.
    """
    if not adir or not Path(adir).is_dir():
        return []

    x_cols = {"time", "frequency", "sweep", "run_id"}
    signals: set[str] = set()
    for fname in Path(adir).glob("run_*.csv"):
        try:
            header = pd.read_csv(fname, nrows=0)
        except Exception:
            continue
        for col in header.columns:
            cs = str(col)
            if cs in x_cols:
                continue
            if kind == "ac" and cs.endswith(("_mag", "_phase")):
                signals.add(cs.rsplit("_", 1)[0])
            else:
                signals.add(cs)
    return sorted(signals)


def load_analysis_df(
    adir: str,
    run_ids: list[str],
    equations: list[dict[str, str]] | None = None,
) -> pd.DataFrame:
    """
    Load selected per-run CSVs into a combined ``(run_id, …)`` DataFrame.

    The X column name (``time`` / ``sweep`` / ``frequency``) is preserved
    as-is; consumers can read ``df.columns`` to discover it.
    """
    if not adir or not run_ids:
        return pd.DataFrame()

    from chipify import overlay_data

    chunks: list[pd.DataFrame] = []
    # Through the overlay cache: the plugin context reads the same files the
    # Plots tab has just parsed.
    for rid, fname in overlay_data.matched_files(adir, run_ids):
        try:
            chunk = overlay_data.read_frame(fname, equations)
            chunk.insert(0, "run_id", rid)
            chunks.append(chunk)
        except Exception as exc:
            log.debug("Skipping %s: %s", fname, exc)

    return pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame()


# ── Back-compat transient-specific wrappers ──────────────────────────────────

def resolve_tran_dir(df: pd.DataFrame, out_dir: str) -> str:
    return resolve_analysis_dir(df, out_dir, "transient")


def list_available_signals(tran_dir: str) -> list[str]:
    return list_analysis_signals(tran_dir, "transient")


def load_tran_df(
    tran_dir: str,
    run_ids: list[str],
    equations: list[dict[str, str]] | None = None,
) -> pd.DataFrame:
    return load_analysis_df(tran_dir, run_ids, equations)
