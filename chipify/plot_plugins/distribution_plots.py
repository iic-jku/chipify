# Copyright (c) 2026 Santiago Hofwimmer
"""Distribution Plots — built-in QQ, ECDF, and Yield-vs-Spec plot modes.

Ships with Chipify and registers through the standard PlotPlugin
interface (``get_plot_plugins()`` merges these with user plugins; a user
plugin with the same ``name`` overrides the built-in). Three entries in
the Advanced Analytics mode dropdown:

- **QQ Plot (Normality)** — sample vs. theoretical normal quantiles per
  measurement, with the fit r². Points hugging the line mean the metric is
  Gaussian; curvature means skew or heavy tails — i.e. do *not* extrapolate
  yield from a ±3σ fit.
- **ECDF + Spec Limits** — empirical CDF per measurement with the datasheet
  min/max limits drawn in and fail regions shaded; yield is read directly
  off the curve.
- **Yield vs Spec Curve** — yield as a function of where a spec limit is
  placed, the other limit (if any) held fixed. Answers "how much yield do
  we buy if we relax the spec?".

All three are spec-aware: measurements and their min/max limits come from
the loaded datasheet YAML (``values:`` entries; scalar ``measure:``
expressions are included without limits). Panels are laid out as a grid,
one per measurement, capped at 9.

All three group by a swept input (``supports_group``): one curve or point
set per group value, in the group colours of every other grouped plot. That
answers which corner eats the margin (ECDF), which sets the limit (yield vs
spec) and whether non-normality comes from mixing corners (QQ).

Each plot is computed once into :class:`Panel` data, which both ``draw``
(matplotlib) and ``export_latex`` (pgfplots ``groupplots``) render, so the
figure and the TeX file cannot drift apart.

See PLUGINS.md → PlotPlugin for the interface contract.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from chipify.plugin_loader import PlotPlugin

# ``scipy.stats`` is imported lazily inside ``QQPlot`` (its only user). This
# module is imported eagerly at startup to register the built-in plot modes, so a
# top-level scipy import would add ~0.8s to every launch — even for users who
# never open a QQ plot. See plot_manager.py and app._start_import_warmup.

log = logging.getLogger("chipify.plugins.distribution_plots")

# Mirrors plot_manager defaults so the plugin also renders standalone.
_FALLBACK_THEME = {
    "bg":          "#1a1a1a",
    "fg":          "white",
    "grid":        "gray",
    "spine":       "white",
    "legend_bg":   "#2b2b2b",
    "legend_edge": "gray",
    "legend_text": "white",
    "accent":      "#3484F0",
}

#: The colours the TeX export uses for the theme roles: the print theme's
#: (``plot_manager.PRINT_THEME``), as image exports are re-skinned to paper.
_TEX_ROLES = {"fg": "#2b2b2b", "accent": "#1a5fa8"}

_MAX_PANELS = 9
_SPEC_COLOR = "#e74c3c"     # spec-limit lines and fail shading
_LOWER_COLOR = "#e67e22"    # lower-limit sweep curve (vs accent for upper)
_MIN_POINTS = 3


def _theme(theme):
    th = dict(_FALLBACK_THEME)
    if theme:
        th.update({k: v for k, v in theme.items() if v is not None})
    return th


def _metric_data(valid_df, stim, param=None):
    """[(name, vmin, vmax, values)] for datasheet measurements found in the results.

    Order follows the datasheet; ``values:`` entries carry their limits,
    ``measure:`` expressions come limitless. Columns missing from the
    DataFrame or with fewer than _MIN_POINTS finite values are skipped.

    *param* narrows the result to that single measurement (the host's
    measurement selector); ``None`` keeps every declared measurement.
    """
    declared, seen = [], set()
    for test in getattr(stim, "tests", None) or []:
        for v in getattr(test, "value_lst", None) or []:
            if v.name not in seen:
                seen.add(v.name)
                declared.append((v.name, v.vmin, v.vmax))
        for name in (getattr(test, "measure", None) or {}):
            if name not in seen:
                seen.add(name)
                declared.append((name, None, None))

    if param:
        declared = [d for d in declared if d[0] == param]

    out = []
    for name, vmin, vmax in declared:
        if name not in valid_df.columns:
            continue
        data = pd.to_numeric(valid_df[name], errors="coerce").to_numpy(dtype=float)
        data = data[np.isfinite(data)]
        if data.size >= _MIN_POINTS:
            out.append((name, vmin, vmax, data))
    if len(out) > _MAX_PANELS:
        log.warning("Distribution Plots: %d measurements, showing first %d.",
                    len(out), _MAX_PANELS)
        out = out[:_MAX_PANELS]
    return out


def _groups(valid_df, name, group):
    """``[(label, colour, values)]`` of measurement *name* per group value.

    Colours are ``palette.category_color`` over every group value, as the
    other grouped plots give them, also when a group has too few points to
    draw and is left out.
    """
    from chipify import data_loader as _dl
    from chipify.palette import category_color

    col = valid_df[group]
    values = _dl.sort_group_values(col.dropna().unique())
    data = pd.to_numeric(valid_df[name], errors="coerce")
    out = []
    for i, g in enumerate(values):
        d = data[col == g].to_numpy(dtype=float)
        d = d[np.isfinite(d)]
        if d.size >= _MIN_POINTS:
            out.append((f"{group}={g}", category_color(i, len(values)), d))
    return out


def _yield_pct(data, vmin, vmax):
    ok = np.ones(data.size, dtype=bool)
    if vmin is not None:
        ok &= data >= vmin
    if vmax is not None:
        ok &= data <= vmax
    return 100.0 * float(ok.mean())


_NO_METRICS_MSG = ("No datasheet measurements found in the results.\n"
                   "Define values:/measure: entries in the datasheet YAML.")


def _no_data_msg(param) -> str:
    if param:
        return (f"No data for measurement {param!r}.\n"
                "It may be missing from this run or have too few points.")
    return _NO_METRICS_MSG


# ── Panel data ────────────────────────────────────────────────────────────────
# A colour is a theme role ("accent", "fg"), a hex string or an RGB tuple.

@dataclass
class Op:
    """One drawing step of a panel, in drawing order."""

    kind: str                     # marks | line | step | vline | shade | point | annotate | ylim
    x: Any = None
    y: Any = None
    color: Any = None
    label: str | None = None
    style: str = "-"              # matplotlib line style
    width: float = 1.0
    alpha: float | None = None
    text: str = ""


@dataclass
class Panel:
    title: str
    xlabel: str
    ylabel: str
    ops: list[Op] = field(default_factory=list)
    legend: bool = False


def _qq_panels(metrics, valid_df, group):
    import scipy.stats as stats  # lazy: keeps scipy off the GUI launch path
    panels = []
    for name, _vmin, _vmax, data in metrics:
        if not group:
            (osm, osr), (slope, intercept, r) = stats.probplot(data, dist="norm")
            osm = np.asarray(osm)
            panels.append(Panel(
                f"{name}  (n={data.size}, r²={r ** 2:.4f})",
                "Theoretical quantiles (σ)", name,
                [Op("marks", osm, np.asarray(osr), "accent", alpha=0.65),
                 Op("line", osm, slope * osm + intercept, "fg", alpha=0.8)]))
            continue
        ops = []
        for label, color, d in _groups(valid_df, name, group):
            (osm, osr), (slope, intercept, r) = stats.probplot(d, dist="norm")
            osm = np.asarray(osm)
            ops.append(Op("marks", osm, np.asarray(osr), color, alpha=0.65,
                          label=f"{label}  (r²={r ** 2:.3f})"))
            ops.append(Op("line", osm, slope * osm + intercept, color, alpha=0.8))
        panels.append(Panel(f"{name}  (n={data.size})", "Theoretical quantiles (σ)",
                            name, ops, legend=bool(ops)))
    return panels


def _ecdf(data):
    x = np.sort(data)
    return x, np.arange(1, x.size + 1) * (100.0 / x.size)


def _ecdf_panels(metrics, valid_df, group):
    panels = []
    for name, vmin, vmax, data in metrics:
        ops = []
        if group:
            for label, color, d in _groups(valid_df, name, group):
                x, y = _ecdf(d)
                if vmin is not None or vmax is not None:
                    label += f"  ({_yield_pct(d, vmin, vmax):.1f}%)"
                ops.append(Op("step", x, y, color, width=1.4, label=label))
        else:
            x, y = _ecdf(data)
            ops.append(Op("step", x, y, "accent", width=1.4))
        ops.append(Op("ylim", 0, 105))
        for limit in (vmin, vmax):
            if limit is not None:
                ops.append(Op("vline", limit, color=_SPEC_COLOR, style="--", width=1.0))
        # Shade the fail regions outside the limits.
        ops.append(Op("shade", vmin, vmax, _SPEC_COLOR))
        title = name
        if vmin is not None or vmax is not None:
            title += f"  —  yield {_yield_pct(data, vmin, vmax):.1f}%"
        panels.append(Panel(title, name, "Cumulative %", ops, legend=bool(group)))
    return panels


def _yield_curves(data, vmin, vmax, ts, n):
    """``[(style, yields, label)]``: one curve per swept limit."""
    out = []
    # Sweep one limit while the other (if defined) stays fixed, so the
    # curve passes exactly through the current joint yield at the spec.
    if vmax is not None or vmin is None:
        subset = np.sort(data[data >= vmin]) if vmin is not None else np.sort(data)
        y = np.searchsorted(subset, ts, side="right") * (100.0 / n)
        out.append(("max", y, "max-spec swept" + ("" if vmin is None else " (min fixed)")))
    if vmin is not None or vmax is None:
        subset = np.sort(data[data <= vmax]) if vmax is not None else np.sort(data)
        y = (subset.size - np.searchsorted(subset, ts, side="left")) * (100.0 / n)
        out.append(("min", y, "min-spec swept" + ("" if vmax is None else " (max fixed)")))
    return out


def _spec_vline(limit) -> Op:
    return Op("vline", limit, color=_SPEC_COLOR, style=":", width=0.8, alpha=0.6)


def _yield_panels(metrics, valid_df, group):
    panels = []
    for name, vmin, vmax, data in metrics:
        lo, hi = float(data.min()), float(data.max())
        span = (hi - lo) or max(abs(hi), 1.0)
        ts = np.linspace(lo - 0.05 * span, hi + 0.05 * span, 257)
        ops = []
        title = name
        if group:
            styles = {"max": "-", "min": "--"}
            for label, color, d in _groups(valid_df, name, group):
                for i, (which, y, _lab) in enumerate(_yield_curves(d, vmin, vmax, ts, d.size)):
                    ops.append(Op("line", ts, y, color, style=styles[which], width=1.4,
                                  label=label if i == 0 else None))
                pct = _yield_pct(d, vmin, vmax)
                for limit in (vmin, vmax):
                    if limit is not None:
                        ops.append(Op("point", limit, pct, color))
            if vmin is not None and vmax is not None:
                title += "  (solid: max, dashed: min spec swept)"
        else:
            colors = {"max": "accent", "min": _LOWER_COLOR}
            for which, y, label in _yield_curves(data, vmin, vmax, ts, data.size):
                ops.append(Op("line", ts, y, colors[which], width=1.4, label=label))
            # Mark the currently configured spec point(s).
            pct_now = _yield_pct(data, vmin, vmax)
            for limit in (vmin, vmax):
                if limit is not None:
                    ops.append(Op("point", limit, pct_now, _SPEC_COLOR))
                    ops.append(Op("annotate", limit, pct_now, text=f"{pct_now:.1f}%"))
                    ops.append(_spec_vline(limit))
        if group:
            ops += [_spec_vline(limit) for limit in (vmin, vmax) if limit is not None]
        ops.append(Op("ylim", 0, 105))
        panels.append(Panel(title, f"{name} spec threshold", "Yield (%)", ops,
                            legend=True))
    return panels


# ── Rendering: matplotlib ─────────────────────────────────────────────────────

def _grid(fig, n, th):
    """Replace the figure content with an n-panel grid; returns the axes."""
    fig.clf()
    ncols = 1 if n == 1 else (2 if n <= 4 else 3)
    nrows = math.ceil(n / ncols)
    axes = []
    for i in range(n):
        ax = fig.add_subplot(nrows, ncols, i + 1)
        ax.set_facecolor(th["bg"])
        for spine in ax.spines.values():
            spine.set_edgecolor(th["spine"])
        ax.tick_params(colors=th["fg"], labelsize=8)
        ax.grid(True, color=th["grid"], alpha=0.3, linewidth=0.5)
        axes.append(ax)
    return axes


def _message(ax, text, th):
    ax.text(0.5, 0.5, text, ha="center", va="center",
            color=th["fg"], transform=ax.transAxes)


def _mpl_color(color, th):
    return th[color] if isinstance(color, str) and color in th else color


def _label_kw(op):
    return {"label": op.label} if op.label is not None else {}


def _draw_panels(fig, ax, panels, th, empty_msg):
    if not panels:
        _message(ax, empty_msg, th)
        return
    for ax_i, panel in zip(_grid(fig, len(panels), th), panels):
        for op in panel.ops:
            c = _mpl_color(op.color, th)
            if op.kind == "marks":
                ax_i.plot(op.x, op.y, "o", ms=3, color=c, alpha=op.alpha,
                          mec="none", **_label_kw(op))
            elif op.kind == "line":
                kw = {"alpha": op.alpha} if op.alpha is not None else {}
                ax_i.plot(op.x, op.y, op.style, color=c, lw=op.width, **kw,
                          **_label_kw(op))
            elif op.kind == "step":
                ax_i.step(op.x, op.y, where="post", color=c, lw=op.width,
                          **_label_kw(op))
            elif op.kind == "ylim":
                ax_i.set_ylim(op.x, op.y)
            elif op.kind == "vline":
                kw = {"alpha": op.alpha} if op.alpha is not None else {}
                ax_i.axvline(op.x, color=c, ls=op.style, lw=op.width, **kw)
            elif op.kind == "shade":
                vmin, vmax = op.x, op.y
                xlo, xhi = ax_i.get_xlim()
                if vmin is not None and vmin > xlo:
                    ax_i.axvspan(xlo, vmin, color=c, alpha=0.10, lw=0)
                if vmax is not None and vmax < xhi:
                    ax_i.axvspan(vmax, xhi, color=c, alpha=0.10, lw=0)
                ax_i.set_xlim(xlo, xhi)
            elif op.kind == "point":
                ax_i.plot([op.x], [op.y], "o", ms=6, color=c)
            elif op.kind == "annotate":
                ax_i.annotate(op.text, (op.x, op.y), textcoords="offset points",
                              xytext=(6, 6), color=th["fg"], fontsize=8)
        ax_i.set_title(panel.title, color=th["fg"], fontsize=9)
        ax_i.set_xlabel(panel.xlabel, color=th["fg"], fontsize=8)
        ax_i.set_ylabel(panel.ylabel, color=th["fg"], fontsize=8)
        if panel.legend and any(op.label for op in panel.ops):
            leg = ax_i.legend(fontsize=7, facecolor=th["legend_bg"],
                              edgecolor=th["legend_edge"])
            for text in leg.get_texts():
                text.set_color(th["legend_text"])


# ── Rendering: pgfplots ───────────────────────────────────────────────────────

def _tex_color(color) -> str:
    from chipify import export_latex as _el
    if isinstance(color, str) and color in _TEX_ROLES:
        color = _TEX_ROLES[color]
    return _el._xcolor(color)


_TEX_DASH = {"--": "dashed", ":": "dotted", "-.": "dashdotted"}


def write_panels_tex(out_dir, name: str, panels, title: str) -> tuple[Path, Path]:
    """Write *panels* as one pgfplots ``groupplots`` grid (CSV + .tex).

    The layout is the figure's (1, 2 or 3 columns); every series is a pair
    of columns in one NaN-padded CSV. Needs ``\\usepgfplotslibrary{groupplots}``.
    """
    from chipify import export_latex as _el

    if not panels:
        raise ValueError("No measurement with enough data to plot.")
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    n = len(panels)
    ncols = 1 if n == 1 else (2 if n <= 4 else 3)
    nrows = math.ceil(n / ncols)
    columns: dict[str, np.ndarray] = {}
    body: list[str] = []
    csv_name = f"{name}_plot.csv"
    for p_i, panel in enumerate(panels):
        opts = [f"title={{{_el._tex_escape(panel.title)}}}",
                f"xlabel={{{_el._tex_escape(panel.xlabel)}}}",
                f"ylabel={{{_el._tex_escape(panel.ylabel)}}}"]
        lines: list[str] = []
        for s_i, op in enumerate(panel.ops):
            key = f"p{p_i}s{s_i}"
            color = _tex_color(op.color) if op.color is not None else ""
            legend = (f"\n    \\addlegendentry{{{_el._tex_escape(op.label)}}}"
                      if op.label is not None and panel.legend else "")
            forget = "" if legend else ", forget plot"
            if op.kind in ("marks", "line", "step"):
                columns[f"{key}_x"] = np.asarray(op.x, dtype=float)
                columns[f"{key}_y"] = np.asarray(op.y, dtype=float)
                if op.kind == "marks":
                    style = (f"only marks, mark=*, mark size=1.2pt, color={color},"
                             f" opacity={op.alpha or 1.0}")
                else:
                    dash = _TEX_DASH.get(op.style, "")
                    style = (f"no marks, color={color}, line width={0.5 * op.width:.2f}pt"
                             + (f", {dash}" if dash else "")
                             + (f", opacity={op.alpha}" if op.alpha is not None else "")
                             + (", const plot" if op.kind == "step" else ""))
                lines.append(f"    \\addplot [{style}{forget}] table [x={key}_x,"
                             f" y={key}_y] {{\\datatable}};{legend}")
            elif op.kind == "ylim":
                opts.append(f"ymin={op.x}, ymax={op.y}")
            elif op.kind == "vline":
                v = float(op.x)
                dash = _TEX_DASH.get(op.style, "")
                lines.append(f"    \\addplot [draw=none, forget plot] coordinates {{({v:.10g},0)}};")
                lines.append(f"    \\draw [color={color}, line width={0.5 * op.width:.2f}pt"
                             + (f", {dash}" if dash else "")
                             + (f", opacity={op.alpha}" if op.alpha is not None else "")
                             + f"] ({{axis cs:{v:.10g},0}} |- {{rel axis cs:0,0}}) --"
                             f" ({{axis cs:{v:.10g},0}} |- {{rel axis cs:0,1}});")
            elif op.kind == "shade":
                # Clipped to the axis, as the figure's spans end at its limits.
                if op.x is not None:
                    lines.append(f"    \\fill [fill={color}, opacity=0.1] (rel axis cs:0,0)"
                                 f" rectangle ({{axis cs:{float(op.x):.10g},0}} |- {{rel axis cs:0,1}});")
                if op.y is not None:
                    lines.append(f"    \\fill [fill={color}, opacity=0.1]"
                                 f" ({{axis cs:{float(op.y):.10g},0}} |- {{rel axis cs:0,0}})"
                                 " rectangle (rel axis cs:1,1);")
            elif op.kind == "point":
                lines.append(f"    \\addplot [only marks, mark=*, mark size=2.5pt,"
                             f" color={color}, forget plot] coordinates"
                             f" {{({float(op.x):.10g},{float(op.y):.10g})}};")
            elif op.kind == "annotate":
                lines.append(f"    \\node [anchor=south west, font=\\scriptsize]"
                             f" at (axis cs:{float(op.x):.10g},{float(op.y):.10g})"
                             f" {{{_el._tex_escape(op.text)}}};")
        body.append("\\nextgroupplot[" + ", ".join(opts) + "]\n" + "\n".join(lines))
    if not columns:
        columns["empty"] = np.array([np.nan])
    max_len = max(len(v) for v in columns.values())
    table = pd.DataFrame({k: np.concatenate([v, np.full(max_len - len(v), np.nan)])
                          for k, v in columns.items()})
    csv_path = Path(out_dir) / csv_name
    table.to_csv(csv_path, index=False, na_rep="nan")
    tex = (
        f"% {title}\n"
        "% Requires: \\usepgfplotslibrary{groupplots}\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_name}}}\\datatable\n\n"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{groupplot}[\n"
        f"    group style={{group size={ncols} by {nrows},"
        " horizontal sep=2cm, vertical sep=2.2cm},\n"
        f"    scale only axis, width={12 / ncols:.1f}cm, height={(12 / ncols) * 0.7:.1f}cm,\n"
        "    grid=major, grid style={gray!30},\n"
        "    title style={font=\\small}, label style={font=\\small},\n"
        "    tick label style={font=\\scriptsize},\n"
        "    unbounded coords=jump,\n"
        "    legend cell align={left},\n"
        "    legend style={font=\\scriptsize, fill=white, draw=black!30},\n"
        "]\n"
        + "\n".join(body) + "\n"
        "\\end{groupplot}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex, encoding="utf-8")
    return csv_path, tex_path


# ── The plugins ───────────────────────────────────────────────────────────────

class _DistributionPlot(PlotPlugin):
    supports_param = True
    supports_group = True
    supports_latex = True

    def panels(self, valid_df, stim, param=None, group=None) -> list[Panel]:
        raise NotImplementedError

    def _panels(self, valid_df, stim, param, group):
        from chipify import data_loader as _dl
        group = _dl.group_column(valid_df, group) if group else ""
        return self.panels(_metric_data(valid_df, stim, param), valid_df, group)

    def draw(self, fig, ax, valid_df, stim, *, theme=None, param=None, group=None):
        _draw_panels(fig, ax, self._panels(valid_df, stim, param, group),
                     _theme(theme), _no_data_msg(param))

    def export_latex(self, out_dir, name, valid_df, stim, *, param=None, group=None,
                     **_kw):
        panels = self._panels(valid_df, stim, param, group)
        if not panels:
            raise ValueError(_no_data_msg(param).replace("\n", " "))
        return write_panels_tex(out_dir, name, panels, self.name)


class QQPlot(_DistributionPlot):
    """Normal quantile-quantile plot per measurement."""

    name = "QQ Plot (Normality)"

    def panels(self, metrics, valid_df, group):
        return _qq_panels(metrics, valid_df, group)


class ECDFSpecLimits(_DistributionPlot):
    """Empirical CDF per measurement with spec limits and fail shading."""

    name = "ECDF + Spec Limits"

    def panels(self, metrics, valid_df, group):
        return _ecdf_panels(metrics, valid_df, group)


class YieldVsSpecCurve(_DistributionPlot):
    """Yield as a function of spec-limit placement, per measurement."""

    name = "Yield vs Spec Curve"

    def panels(self, metrics, valid_df, group):
        return _yield_panels(metrics, valid_df, group)
