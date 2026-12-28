# Copyright (c) 2026 Santiago Hofwimmer
"""
plot_data.py – What the advanced plots show, computed once for figure and TeX.

The corner yield matrix, the correlation heatmap, the sensitivity tornado and
the fail breakdown each computed their numbers inside ``draw_adv_plot``, so a
TeX export would have needed a second copy that could drift from the figure
(as the overlay colour rules once did). The computations live here, headless
(no matplotlib, the TeX export must not import it), and ``plot_manager`` and
``export_latex`` both read them.

Every function takes the rows the plot is drawn from: the full results frame
scoped by ``data_loader.plot_rows`` for the mode, as ``draw_adv_plot`` does.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from chipify import data_loader as _dl

#: Numeric result columns that are bookkeeping, not data — never plotted as
#: correlation inputs (run_id is an index; the duration lives on one row only).
NON_DATA_COLS = frozenset({"run_id", "simulation_duration_s_total"})

#: Most distinct values a yield-matrix axis may have.
MATRIX_MAX_VALUES = 50


def adv_plot_columns(mode: str, x_col: str, y_col: str, target: str,
                     plugin_param: str | None) -> list[str]:
    """Measurement columns whose usability constrains the rows for *mode*.

    Modes that plot no single measurement (a yield matrix, a correlation
    heatmap, a fail breakdown, an all-measurements plugin grid) keep every
    run: scoping them to one measurement would throw away the very rows they
    exist to summarise.
    """
    if mode == "Scatter Plot":
        return [x_col, y_col]
    if mode == "Sensitivity (Tornado)":
        return [target]
    if plugin_param:          # a plot plugin showing one selected measurement
        return [plugin_param]
    return []


class TooManyValues(ValueError):
    """A yield-matrix axis is not a discrete sweep."""


# ── Corner yield matrix ───────────────────────────────────────────────────────

@dataclass
class YieldMatrix:
    #: Yield fraction per (y value, x value): rows are *y*, columns *x*.
    table: pd.DataFrame
    x_col: str
    y_col: str
    #: Testbenches whose runs errored, left out of the yield.
    errored: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        excluded = (f"  ({', '.join(self.errored)} errored - excluded)"
                    if self.errored else "")
        return f"Corner Yield Matrix: {self.y_col} vs {self.x_col}{excluded}"


def corner_yield(rows: pd.DataFrame, x_col: str, y_col: str) -> YieldMatrix | None:
    """Percentage of passing runs per (x, y) block, or None without the columns.

    Over the testbenches that actually ran: ``global_pass`` ANDs all of them,
    so a permanently broken testbench would flatten the whole matrix to 0 %
    and hide the corner behaviour of the ones that worked. Raises
    :class:`TooManyValues` for an axis with more than
    :data:`MATRIX_MAX_VALUES` values (a measurement, not a sweep).
    """
    if x_col not in rows.columns or y_col not in rows.columns:
        return None
    if (len(rows[x_col].unique()) > MATRIX_MAX_VALUES
            or len(rows[y_col].unique()) > MATRIX_MAX_VALUES):
        raise TooManyValues("Too many X/Y values!\nPlease pick discrete sweep parameters.")
    yield_df = rows.assign(_eff_pass=_dl.effective_pass(rows))
    table = yield_df.pivot_table(index=y_col, columns=x_col,
                                 values="_eff_pass", aggfunc="mean")
    return YieldMatrix(table, x_col, y_col, list(_dl.errored_testbenches(rows)))


# ── Correlation heatmap ───────────────────────────────────────────────────────

def correlation(rows: pd.DataFrame) -> pd.DataFrame | None:
    """Pearson correlation of every varying numeric data column, or None
    when fewer than two vary."""
    numeric_cols = rows.select_dtypes(include=[np.number]).columns.tolist()
    plot_cols = [c for c in numeric_cols
                 if not c.endswith("_pass") and c not in NON_DATA_COLS]
    active_cols = [c for c in plot_cols if rows[c].nunique() > 1]
    if len(active_cols) < 2:
        return None
    return rows[active_cols].corr()


# ── Sensitivity tornado ───────────────────────────────────────────────────────

@dataclass
class Tornado:
    """Correlation of *target* with each varied input, per group value.

    ``bars`` holds ``(parameter, [correlation per group])`` from the smallest
    to the largest impact (the order ``barh`` draws them bottom-up);
    ``groups`` is ``[None]`` when ungrouped. A NaN marks a group in which the
    parameter does not vary.
    """

    target: str
    group: str
    groups: list[Any]
    bars: list[tuple[str, list[float]]]

    @property
    def grouped(self) -> bool:
        return bool(self.group)


def _corr(param: pd.Series, target: pd.Series) -> float:
    if pd.api.types.is_numeric_dtype(param):
        return float(param.corr(target))
    return float(pd.Series(pd.factorize(param)[0], index=param.index).corr(target))


def tornado(rows: pd.DataFrame, stim: Any, target: str,
            group_col: str | None = None) -> Tornado | None:
    """The tornado's bars, or None when *target* is not in *rows*.

    Grouped by a swept input, each bar becomes one bar per group value: the
    sensitivity to ``vdd`` can differ by corner. The grouping parameter is
    left out of the bars, since it is constant within each group.
    """
    if not target or target == "-" or target not in rows.columns or stim is None:
        return None
    group = _dl.group_column(rows, group_col) if group_col else ""
    params = [p for p in (getattr(stim, "params", None) or {})
              if p in rows.columns and p != group]
    if group:
        groups = _dl.sort_group_values(rows[group].dropna().unique())
        parts = [rows[rows[group] == g] for g in groups]
    else:
        groups, parts = [None], [rows]

    bars: list[tuple[str, list[float]]] = []
    for p in params:
        values = []
        for part in parts:
            if part[p].nunique() > 1:
                values.append(_corr(part[p], part[target]))
            else:
                values.append(float("nan"))
        if not all(np.isnan(v) for v in values):
            bars.append((p, values))
    bars.sort(key=lambda b: np.nanmax(np.abs(b[1])))
    return Tornado(target, group, groups, bars)


# ── Fail breakdown ────────────────────────────────────────────────────────────

@dataclass
class FailBreakdown:
    """Spec failures per measurement, or why there are none.

    ``status`` is ``"neutral"``, ``"error"``, ``"warn"`` or ``"ok"`` for a
    *message* (no failures to show); the figure colours it.
    """

    counts: dict[str, int]
    message: str = ""
    status: str = ""


def fail_breakdown(rows: pd.DataFrame, stim: Any) -> FailBreakdown:
    """Failing runs per measurement, counted only where it produced a value.

    A crashed testbench sets every one of its ``*_pass`` flags False, and
    counting those would report a broken schematic as a spec failure.
    """
    pass_cols = [c for c in rows.columns if c.endswith("_pass")
                 and not c.endswith("_overall_pass") and c != "global_pass"]
    counts: dict[str, int] = {}
    n_usable = 0
    for col in pass_cols:
        name = col[: -len("_pass")]
        usable = _dl.plot_rows(rows, stim, [name])
        n_usable += len(usable)
        n_fail = int((usable[col] == False).sum())  # noqa: E712
        if n_fail:
            counts[name] = n_fail
    if counts:
        return FailBreakdown(counts)
    # No failing spec is not full yield: a run where everything crashed has
    # no spec failures either, and its summary says 0 %.
    n_err = len(rows) - len(_dl.valid_rows(rows))
    if not pass_cols:
        return FailBreakdown({}, "No measurements with specs to analyze.", "neutral")
    if not n_usable:
        return FailBreakdown({}, "No usable measurements: every run errored.", "error")
    if n_err:
        return FailBreakdown({}, f"No spec failures in the usable runs\n"
                                 f"({n_err} of {len(rows)} runs errored).", "warn")
    return FailBreakdown({}, "100% Yield! No failures to analyze.", "ok")
