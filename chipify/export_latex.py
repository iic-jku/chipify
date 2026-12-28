# Copyright (c) 2026 Santiago Hofwimmer
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from chipify import buses as _buses
from chipify.bode import continuous_phase
from chipify.overlay_style import OverlayStyle
from chipify.palette import category_color
from chipify.palette import viridis as _viridis


_RE_NON_ID = re.compile(r"[^A-Za-z0-9]+")


def _safe_col(text: str) -> str:
    """Sanitise a string for use as a CSV column name / LaTeX \\foreach token."""
    cleaned = _RE_NON_ID.sub("_", str(text)).strip("_")
    return cleaned or "x"


def _overlay(view: str, adir: str, run_ids: list[str], signals: list[str],
             equations: list | None, data=None, window: str = ""):
    """The overlay to export: *data* when the caller drew from it, else loaded.

    The figure and the file read through the same ``overlay_data`` loader, so
    they hold the same runs, curves, time unit and Bode columns.
    """
    if data is not None:
        return data
    from chipify import overlay_data
    return overlay_data.load_overlay(view, adir, run_ids, signals,
                                     equations=equations, window=window)


#: Data points above which an overlay's .tex says to compile with lualatex.
#: pdflatex's fixed main memory (5,000,000 words in TeX Live) held a 16,000
#: point overlay and failed on 24,000 (a three-run, 8000-sample transient);
#: lualatex allocates as needed and compiled 48,000.
LARGE_FIGURE_POINTS = 20_000

#: First line of the note written into such a .tex (see :func:`large_figure_points`).
_LARGE_NOTE = "% Note: this figure has"


def _large_figure_note(table: pd.DataFrame) -> str:
    """The .tex comment for a figure too large for pdflatex, else ``""``.

    Counts plotted points, one per y value: the x columns are shared.
    """
    ys = [c for c in table.columns if not str(c).startswith("x_")]
    points = int(table[ys].notna().sum().sum())
    if points <= LARGE_FIGURE_POINTS:
        return ""
    return (f"{_LARGE_NOTE} {points:,} data points. pdflatex's default memory\n"
            "% runs out at a few tens of thousands (\"TeX capacity exceeded\"):\n"
            "% compile with lualatex, which allocates memory as needed, or select\n"
            "% fewer runs or signals.\n")


def large_figure_points(tex_path) -> int:
    """Data points of a .tex written with the lualatex note, else 0.

    For the callers that tell the user (the GUI export message, the report
    warnings) without counting the data again.
    """
    try:
        with open(tex_path, encoding="utf-8") as fh:
            first = fh.readline()
    except OSError:
        return 0
    if not first.startswith(_LARGE_NOTE):
        return 0
    try:
        return int(first[len(_LARGE_NOTE):].split()[0].replace(",", ""))
    except (ValueError, IndexError):
        return 0


#: ``overlay_data`` time unit -> its LaTeX spelling.
_TEX_UNITS = {"µs": r"\textmu s"}


def _build_xy_table(data) -> tuple[pd.DataFrame, list[tuple[str, str, str, str]],
                                   dict[str, str]]:
    """Assemble the curves of *data* (``OverlayData``) as one wide table.

    Every source file gets its own X column: transient runs have per-run
    adaptive timesteps, so plotting all runs against one shared time vector
    would silently distort every run but the first. A curve whose X is not its
    file's (the spectrum's frequencies) gets a column of its own.

    Returns ``(wide_df, series_keys, series_x)``:
      series_keys – ``(run_id, base_signal, suffix, column_name)`` per curve;
                    the suffix is the Bode pane (``mag`` / ``phase``) or ``""``.
                    The base signal is what the user picked, so mag and phase
                    of one (run, signal) share a colour.
      series_x    – ``{column_name: x_column_name}`` for the matching X data.
    """
    cols: dict[str, np.ndarray] = {}
    series_keys: list[tuple[str, str, str, str]] = []
    series_x: dict[str, str] = {}
    x_names: dict[tuple[int, int], str] = {}

    def _unique(name: str) -> str:
        out, n = name, 2
        while out in cols:  # same run id can appear once per testbench
            out = f"{name}_{n}"
            n += 1
        return out

    for curve in data.curves:
        rid_tok = _safe_col(curve.run_id)
        xkey = (curve.source, id(curve.x))
        if xkey not in x_names:
            x_name = _unique(f"x_{rid_tok}")
            x = np.asarray(curve.x, dtype=float)
            cols[x_name] = x * data.x_scale if data.x_scale != 1.0 else x
            x_names[xkey] = x_name
        # A lane is named like its signal, with brackets that end a pgfplots option.
        suffix_tok = f"_{curve.pane}" if curve.pane and not data.stacked else ""
        col_name = _unique(f"r_{rid_tok}_{_safe_col(curve.signal)}{suffix_tok}")
        cols[col_name] = np.asarray(curve.y, dtype=float)
        series_keys.append((curve.run_id, curve.signal, curve.pane, col_name))
        series_x[col_name] = x_names[xkey]

    if not series_keys:
        return pd.DataFrame(), [], {}

    # NaN-pad to the longest column so all series fit in one CSV.
    max_len = max(len(v) for v in cols.values())
    padded: dict[str, np.ndarray] = {}
    for name, vec in cols.items():
        if len(vec) < max_len:
            pad = np.full(max_len - len(vec), np.nan)
            padded[name] = np.concatenate([vec, pad])
        else:
            padded[name] = vec
    return pd.DataFrame(padded), series_keys, series_x


# ── chipify-styled colour / alpha plumbing ────────────────────────────────────
# Colours, line styles and the legend come from overlay_style.OverlayStyle, the
# policy the figures draw with, so a group or signal gets the same colour in the
# figure and in the .tex, and a grouped figure exports grouped.

#: matplotlib line style -> pgfplots dash pattern (solid is pgfplots' default).
_TEX_DASH = {"--": "dashed", "-.": "dashdotted", ":": "dotted"}

#: Colour key role (``OverlayStyle.color_key``) -> ``\definecolor`` name prefix.
_TEX_COLOR_PREFIX = {"group": "cfGrp", "signal": "cfSig", "run": "cfRun", "bit": "cfBit"}


def _rgb_tex(color) -> str:
    """An RGB(A) tuple or a hex string as ``"r,g,b"`` for ``\\definecolor``."""
    if isinstance(color, str):
        return _hex_rgb(color)
    r, g, b = (float(c) for c in tuple(color)[:3])
    return f"{r:.4f},{g:.4f},{b:.4f}"


@dataclass
class _CurveStyles:
    """What the overlay writers need from the shared ``OverlayStyle``."""

    #: ``[(name, "r,g,b"), …]`` to emit as ``\definecolor`` blocks.
    color_defs: list[tuple[str, str]]
    #: ``{(rid, base_sig): "color=<name>[, dashed]"}`` for each curve.
    curve_opts: dict[tuple[str, str], str]
    #: Curve opacity: 1.0 up to 50 curves, else max(0.05, 50/N).
    alpha: float
    #: The ``\addlegendimage`` / ``\addlegendentry`` lines, in legend order.
    legend_lines: list[str]
    #: The column the curves are grouped by, ``""`` when ungrouped.
    group: str


def _chipify_curve_styles(
    series_keys: list[tuple[str, str, str, str]],
    signals: list[str],
    run_ids: list[str],
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
) -> _CurveStyles:
    """Per-curve pgfplots options and legend, as the figure draws them.

    *signals* and *run_ids* are what the figure gets: the selected signals and
    the runs whose files were found. *group_map* (``run_id -> value``) and
    *group_label* group the curves exactly as ``PlotManager`` does: colour by
    group value, line style by signal, a legend entry per group value.
    *pass_map* (``run_id -> passed``) draws failing runs red when ungrouped,
    with a "Failing run" legend entry, as the figure does.
    """
    style = OverlayStyle(signals, run_ids, group_map=group_map,
                         group_label=group_label, pass_map=pass_map,
                         shade=_viridis)
    names: dict = {}
    color_defs: list[tuple[str, str]] = []

    def _opts(key, linestyle: str) -> str:
        if key not in names:
            role, i = key
            if role == "neutral":
                names[key] = "gray"
            else:
                names[key] = ("cfFail" if role == "fail"
                              else f"{_TEX_COLOR_PREFIX[role]}{i}")
                color_defs.append((names[key], _rgb_tex(style.resolve(key))))
        dash = _TEX_DASH.get(linestyle)
        return f"color={names[key]}" + (f", {dash}" if dash else "")

    legend_lines: list[str] = []
    for key, linestyle, label in style.legend_entries():
        legend_lines.append(
            f"    \\addlegendimage{{{_opts(key, linestyle)}, line width=1pt}}")
        legend_lines.append(f"    \\addlegendentry{{{_tex_escape(label)}}}")

    # A "curve" is one (rid, base_sig) pair — mag+phase share it for Bode.
    curve_opts: dict[tuple[str, str], str] = {}
    for rid, sig, _suffix, _col in series_keys:
        if (rid, sig) not in curve_opts:
            curve_opts[(rid, sig)] = _opts(style.color_key(rid, sig),
                                           style.linestyle(sig))
    n_curves = len(curve_opts)
    alpha = 1.0 if n_curves <= 50 else max(0.05, 50.0 / n_curves)
    return _CurveStyles(color_defs, curve_opts, alpha, legend_lines,
                        style.group_label if style.grouped else "")


def _overlay_title(prefix: str, series_keys, group: str) -> str:
    n_runs = len({rid for rid, _s, _u, _c in series_keys})
    n_sigs = len({sig for _r, sig, _u, _c in series_keys})
    title = f"{prefix} \\textemdash{{}} {n_runs} run(s) {n_sigs} signal(s)"
    if n_sigs > 1:
        title = (f"{prefix} \\textemdash{{}} {n_runs} run(s) "
                 f"$\\times$ {n_sigs} signal(s)")
    if group:
        title += f", grouped by {_tex_escape(group)}"
    return title


def _emit_color_defs(color_defs: list[tuple[str, str]]) -> str:
    """Format \\definecolor blocks for the colour table at the top of the .tex."""
    if not color_defs:
        return ""
    return "\n".join(
        f"\\definecolor{{{name}}}{{rgb}}{{{rgb}}}" for name, rgb in color_defs
    ) + "\n"


def _write_overlay_tex(
    output_dir: str,
    name: str,
    table: pd.DataFrame,
    csv_filename: str,
    series_keys: list[tuple[str, str, str, str]],
    series_x: dict[str, str],
    styles: _CurveStyles,
    *,
    xlabel: str,
    ylabel: str,
    xmode: str = "normal",
    ymode: str = "normal",
    title_prefix: str = "Overlay",
) -> str:
    """Emit a single-axis pgfplots overlay styled like chipify's GUI plot.

    A ``log`` *xmode* / *ymode* keeps pgfplots' own ``10^n`` tick labels: the
    fixed-point label style of a linear axis would print 1e-9 as 0.000.
    """
    tex_filename = f"{name}_plot.tex"
    title = _overlay_title(title_prefix, series_keys, styles.group)

    addplots: list[str] = []
    for rid, sig, _suffix, col in series_keys:
        opts = styles.curve_opts.get((rid, sig), "color=black")
        x_col = series_x.get(col, col)
        addplots.append(
            f"    \\addplot+ [{opts}, no marks,"
            f" line width=0.6pt, opacity={styles.alpha:.3f}]"
            f" table [x={x_col}, y={col}] {{\\datatable}};"
        )

    plot_block = "\n".join(styles.legend_lines + addplots)
    note = _large_figure_note(table)
    axis_lines = ""
    for axis, mode, precision in (("x", xmode, 3), ("y", ymode, 4)):
        if mode and mode != "normal":
            axis_lines += f"    {axis}mode={mode},\n"
        else:
            axis_lines += (f"    {axis} tick label style={{/pgf/number format/.cd,"
                           f" fixed, precision={precision}}},\n")
    color_block = _emit_color_defs(styles.color_defs)

    tex_content = (
        f"{note}% {title_prefix}\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable\n\n"
        f"{color_block}"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{axis}[\n"
        f"    title={{{title}}},\n"
        f"    xlabel={{{xlabel}}},\n"
        f"    ylabel={{{ylabel}}},\n"
        "    scale only axis, width=10cm, height=6cm,\n"
        "    grid=major, grid style={solid, gray!20},\n"
        "    scaled x ticks=false, scaled y ticks=false,\n"
        f"{axis_lines}"
        "    legend cell align={left},\n"
        "    legend style={\n"
        "        align=left, fill=white, draw=black!30, rounded corners=1pt,\n"
        "        at={(0.97,0.97)}, anchor=north east, font=\\small\n"
        "    },\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        f"{plot_block}\n"
        "\\end{axis}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )

    out_path = Path(output_dir) / tex_filename
    out_path.write_text(tex_content, encoding="utf-8")
    return out_path


# ── Analysis-overlay LaTeX export entry points ────────────────────────────────
# Every generator takes what the figure takes: the selection (directory, runs,
# signals, equations, grouping, pass/fail) or the figure's own *data*
# (``overlay_data.OverlayData``), so the file holds exactly the drawn curves.

def _write_single_axis_overlay(view, out_dir, name, adir, run_ids, signals,
                               equations, group_map, group_label, pass_map,
                               data, window, *, xlabel, ylabel, title_prefix,
                               empty, xmode="normal", ymode="normal"):
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    data = _overlay(view, adir, run_ids, signals, equations, data, window)
    table, series_keys, series_x = _build_xy_table(data)
    if table.empty or not series_keys:
        raise ValueError(f"No {empty} data available for the current selection.")
    if data.x_unit:
        xlabel = f"{xlabel} ({_TEX_UNITS.get(data.x_unit, data.x_unit)})"

    csv_filename = f"{name}_plot.csv"
    csv_path = Path(out_dir) / csv_filename
    table.to_csv(csv_path, index=False)
    if data.stacked:
        return csv_path, _write_stacked_tex(
            out_dir, name, table, csv_filename, series_keys, series_x, data,
            group_map, group_label, pass_map, xlabel=xlabel,
            title=title_prefix.removesuffix(" Overlay"))
    styles = _chipify_curve_styles(series_keys, data.signals, data.run_ids,
                                   group_map, group_label, pass_map)
    tex_path = _write_overlay_tex(
        out_dir, name, table, csv_filename, series_keys, series_x, styles,
        xlabel=xlabel, ylabel=ylabel, xmode=xmode, ymode=ymode,
        title_prefix=title_prefix,
    )
    return csv_path, tex_path


def _write_stacked_tex(out_dir, name, table, csv_filename, series_keys, series_x,
                       data, group_map, group_label, pass_map, *, xlabel, title):
    """Emit a stacked plot: a ``groupplot`` with the figure's lanes, colours and
    value texts."""
    # A digit in \tiny is 3.4 pt wide.
    width, lane_cm, digit_cm = 10.0, 1.5, 0.12
    styles = OverlayStyle.for_lanes(data, group_map=group_map, group_label=group_label,
                                    pass_map=pass_map, shade=_viridis)
    names: dict[tuple, str] = {}

    def _color(style, key) -> str:
        if key[0] == "fail":
            tex = "cfFail"
        elif key[0] == "bit":
            # Buses of different widths shade the same bit differently.
            tex = f"cfBit{len(style.signals)}x{key[1]}"
        else:
            tex = f"{_TEX_COLOR_PREFIX[key[0]]}{key[1]}"
        names[(tex, _rgb_tex(style.resolve(key)))] = tex
        return tex

    extents = list(data.limits.values())
    x0, x1 = min(e[0] for e in extents), max(e[1] for e in extents)
    if x1 <= x0:
        x0, x1 = x0 - 0.5, x1 + 0.5

    def _labels(values, texts) -> str:
        # Braces keep a comma or bracket of a name inside its label.
        return (f"ytick={{{','.join(f'{v:g}' for v in values)}}}, "
                f"yticklabels={{{','.join('{' + _tex_escape(t) + '}' for t in texts)}}}")

    blocks: list[str] = []
    for i, lane in enumerate(data.lanes):
        style = styles[lane.pane]
        opts = [f"height={lane_cm * lane.height:.2f}cm"]
        if i == 0:
            head = f"{title} \\textemdash{{}} {data.n_runs} run(s)"
            if style.grouped:
                head += f", grouped by {_tex_escape(style.group_label)}"
            opts.append(f"title={{{head}}}")
        if i == len(data.lanes) - 1:
            opts.append(f"xlabel={{{xlabel}}}")
        _x0, _x1, lo, hi = data.limits.get(lane.pane, (0.0, 1.0, 0.0, 1.0))
        if lane.kind == "digital":
            n = len(lane.rows)
            opts += [f"ymin=0, ymax={n}, ytick style={{draw=none}}",
                     _labels([n - k - 0.5 for k in range(n)], lane.rows)]
        else:
            pad = 0.08 * (hi - lo) or 0.1 * abs(hi) or 1.0
            opts += [f"ymin={lo - pad:.6g}, ymax={hi + pad:.6g}",
                     f"ylabel={{{_tex_escape(lane.label)}}}"]
            if lane.kind == "value":
                ticks = sorted({int(lo), int(hi)})
                opts.append(_labels(ticks, [_buses.format_value(
                    v % (1 << lane.bits), lane.bits, lane.format, prefix=True)
                    for v in ticks]))
        lines = [f"    \\nextgroupplot[{', '.join(opts)}]"]
        roles = (("group", "fail") if i == 0 else ()) + ("bit",)
        for key, _ls, label in style.legend_entries():
            if key[0] in roles:
                lines += [f"    \\addlegendimage{{color={_color(style, key)}, line width=1pt}}",
                          f"    \\addlegendentry{{{_tex_escape(label)}}}"]
        many = len(data.files) * (len(style.signals) if style.bits else 1)
        for rid, sig, pane, col in series_keys:
            if pane != lane.pane:
                continue
            boxed = pane == "digital" and sig in data.formats
            alpha = 1.0 if boxed or many <= 50 else max(0.05, 50.0 / many)
            color = _color(style, style.lane_color_key(rid, sig))
            lines.append(f"    \\addplot [color={color}, no marks, line width=0.5pt,"
                         f" opacity={alpha:.3f}] table [x={series_x[col]}, y={col}]"
                         f" {{\\datatable}};")
        if lane.kind == "digital":
            texts = [_buses.ValueText(t.pane, t.x0 * data.x_scale, t.x1 * data.x_scale,
                                      t.y, t.text) for t in data.texts]
            lines += [f"    \\node[font=\\tiny] at (axis cs:{x:.8g},{y:g}) {{{text}}};"
                      for x, y, text in _buses.fitting_texts(
                          texts, (x0, x1), width, digit_cm)]
        blocks.append("\n".join(lines))

    tex_content = (
        f"{_large_figure_note(table)}% {title}, stacked\n"
        "% Requires: \\usepgfplotslibrary{groupplots}\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable\n\n"
        f"{_emit_color_defs([(tex, rgb) for tex, rgb in names])}"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{groupplot}[\n"
        "    group style={\n"
        f"        group size=1 by {len(data.lanes)}, vertical sep=3pt,\n"
        "        xticklabels at=edge bottom,\n"
        "    },\n"
        f"    scale only axis, width={width:g}cm, xmin={x0:.8g}, xmax={x1:.8g},\n"
        "    xmajorgrids, grid style={solid, gray!20},\n"
        "    scaled x ticks=false, scaled y ticks=false, max space between ticks=25pt,\n"
        "    y tick label style={font=\\scriptsize, /pgf/number format/.cd, fixed, precision=3},\n"
        "    ylabel style={rotate=-90, anchor=east, font=\\small},\n"
        "    legend columns=-1,\n"
        "    legend style={\n"
        "        fill=white, draw=black!30, rounded corners=1pt,\n"
        "        at={(0.99,0.95)}, anchor=north east, font=\\tiny\n"
        "    },\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        + "\n".join(blocks) + "\n"
        "\\end{groupplot}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex_content, encoding="utf-8")
    return tex_path


def generate_transient_latex_export(
    out_dir: str,
    name: str,
    tran_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    data=None,
) -> tuple[str, str]:
    """Export a transient overlay (time vs signal) as CSV + pgfplots .tex.

    *group_map* (``run_id -> value``, ``transient_loader.run_group_map``) and
    *group_label* group the curves as the figure does; *pass_map*
    (``transient_loader.run_pass_map``) draws failing runs red when ungrouped,
    as the figure does. Time is in the figure's unit (s / ms / µs / ns).

    Returns ``(csv_path, tex_path)``. Raises ``ValueError`` if no data could be
    collected (no matching runs, missing 'time' column, etc.).
    """
    return _write_single_axis_overlay(
        "transient", out_dir, name, tran_dir, run_ids, signals, equations,
        group_map, group_label, pass_map, data, "",
        xlabel="Time", ylabel="Signal Value", title_prefix="Transient Overlay",
        empty="transient")


def generate_dc_sweep_latex_export(
    out_dir: str,
    name: str,
    dc_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    data=None,
) -> tuple[str, str]:
    """Export a DC sweep overlay (sweep vs signal) as CSV + pgfplots .tex,
    styled as in :func:`generate_transient_latex_export`."""
    return _write_single_axis_overlay(
        "dc", out_dir, name, dc_dir, run_ids, signals, equations,
        group_map, group_label, pass_map, data, "",
        xlabel="Sweep", ylabel="Signal Value", title_prefix="DC Sweep Overlay",
        empty="DC sweep")


def generate_noise_latex_export(
    out_dir: str,
    name: str,
    noise_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    data=None,
) -> tuple[str, str]:
    """Export a noise-spectrum overlay (frequency vs V/√Hz, log-log) as CSV +
    pgfplots .tex, styled as in :func:`generate_transient_latex_export`."""
    return _write_single_axis_overlay(
        "noise", out_dir, name, noise_dir, run_ids, signals, equations,
        group_map, group_label, pass_map, data, "",
        xlabel="Frequency (Hz)",
        ylabel=r"Noise density (V/$\sqrt{\mathrm{Hz}}$)",
        title_prefix="Noise Spectrum", empty="noise", xmode="log", ymode="log")


def generate_spectrum_latex_export(
    out_dir: str,
    name: str,
    tran_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    data=None,
    window: str = "",
) -> tuple[str, str]:
    """Export the amplitude spectra (dB) of the transients as CSV + .tex.

    The curves are the figure's FFTs (``chipify.spectrum``, *window* as in the
    figure), not the captured time-domain data, on a log frequency axis.
    """
    from chipify import spectrum
    data = _overlay("spectrum", tran_dir, run_ids, signals, equations, data, window)
    label = spectrum.WINDOW_LABELS[data.window] if data.window else "Hann"
    return _write_single_axis_overlay(
        "spectrum", out_dir, name, tran_dir, run_ids, signals, equations,
        group_map, group_label, pass_map, data, window,
        xlabel="Frequency (Hz)", ylabel="Amplitude (dB)",
        title_prefix=f"Spectrum ({label} window)", empty="spectrum",
        xmode="log")


def generate_bode_latex_export(
    out_dir: str,
    name: str,
    ac_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    data=None,
) -> tuple[str, str]:
    """Export a Bode overlay (frequency vs mag-in-dB and phase) as CSV + .tex.

    Uses pgfplots' ``groupplots`` library to stack magnitude (dB) above phase
    (degrees) with a shared logarithmic frequency axis. The phase is the
    figure's continuous one (``bode.continuous_phase``), and the curves are
    styled as in :func:`generate_transient_latex_export`.
    """
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    data = _overlay("ac", ac_dir, run_ids, signals, equations, data)
    table, series_keys, series_x = _build_xy_table(data)
    if table.empty or not series_keys:
        raise ValueError("No AC/Bode data available for the current selection.")

    csv_filename = f"{name}_plot.csv"
    csv_path = Path(out_dir) / csv_filename
    table.to_csv(csv_path, index=False)

    styles = _chipify_curve_styles(series_keys, data.signals, data.run_ids,
                                   group_map, group_label, pass_map)

    mag_keys = [k for k in series_keys if k[2] == "mag"]
    phase_keys = [k for k in series_keys if k[2] == "phase"]

    def _plots_block(keys: list[tuple[str, str, str, str]]) -> str:
        rows: list[str] = []
        for rid, sig, _suffix, col in keys:
            opts = styles.curve_opts.get((rid, sig), "color=black")
            x_col = series_x.get(col, col)
            rows.append(
                f"        \\addplot+ [{opts}, no marks,"
                f" line width=0.5pt, opacity={styles.alpha:.3f}]"
                f" table [x={x_col}, y={col}] {{\\datatable}};"
            )
        return "\n".join(rows) if rows else ""

    # Show the legend on the magnitude subplot only (it's the same colour
    # mapping for the phase plot below).
    legend_block = "\n".join("    " + ln.lstrip() for ln in styles.legend_lines)

    title = _overlay_title("Bode Plot", series_keys, styles.group)

    tex_filename = f"{name}_plot.tex"
    color_block = _emit_color_defs(styles.color_defs)
    tex_content = (
        f"{_large_figure_note(table)}% Bode plot for {name}\n"
        "% Requires: \\usepgfplotslibrary{groupplots}\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable\n\n"
        f"{color_block}"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{groupplot}[\n"
        "    group style={\n"
        "        group size=1 by 2, vertical sep=12pt,\n"
        "        xticklabels at=edge bottom,\n"
        "    },\n"
        "    scale only axis, width=10cm, height=4cm,\n"
        "    xmode=log, grid=both, grid style={solid, gray!20},\n"
        "    scaled y ticks=false,\n"
        "    y tick label style={/pgf/number format/.cd, fixed, precision=2},\n"
        "    legend cell align={left},\n"
        "    legend style={\n"
        "        align=left, fill=white, draw=black!30, rounded corners=1pt,\n"
        "        at={(0.97,0.97)}, anchor=north east, font=\\small\n"
        "    },\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        f"    \\nextgroupplot[title={{{title}}}, ylabel={{Magnitude (dB)}}]\n"
        f"{legend_block}\n"
        f"{_plots_block(mag_keys)}\n"
        "    \\nextgroupplot[ylabel={Phase ($^\\circ$)}, xlabel={Frequency (Hz)}]\n"
        f"{_plots_block(phase_keys)}\n"
        "\\end{groupplot}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / tex_filename
    tex_path.write_text(tex_content, encoding="utf-8")
    return csv_path, tex_path


#: Waveform view -> ``(overlay generator, default file stem)``. The one table
#: behind the Plots tab's and the dashboard cell's TeX export and the report's
#: ``latex`` format, keyed like ``plot_manager.WAVEFORM_DRAWERS``: by what is
#: drawn, so the spectrum (a view of the transient CSVs) has its own entry.
OVERLAY_LATEX_EXPORTS = {
    "transient": (generate_transient_latex_export, "transient"),
    "dc": (generate_dc_sweep_latex_export, "dc_sweep"),
    "ac": (generate_bode_latex_export, "bode"),
    "noise": (generate_noise_latex_export, "noise"),
    "spectrum": (generate_spectrum_latex_export, "spectrum"),
}


# ── Scatter (shmoo) plot ──────────────────────────────────────────────────────

#: The scatter's pass / fail colours, as ``plot_manager`` draws them
#: (``_PASS_COLOR`` / ``_FAIL_COLOR``); a test keeps the two in step.
SCATTER_PASS_HEX = "#2ecc71"
SCATTER_FAIL_HEX = "#e74c3c"

_TEX_SPECIALS = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$",
    "&": r"\&", "#": r"\#", "^": r"\^{}", "_": r"\_", "%": r"\%",
    "~": r"\textasciitilde{}",
    # Characters the plot titles and labels use that pdflatex's default
    # input encoding does not define (σ stopped the QQ plot's TeX).
    "σ": r"$\sigma$", "μ": r"$\mu$", "²": r"$^2$", "√": r"$\surd$",
    "—": "---", "µ": r"\textmu{}",
}


def _tex_escape(text) -> str:
    """*text* as literal LaTeX: measurement names carry ``_`` and SPICE syntax."""
    return "".join(_TEX_SPECIALS.get(ch, ch) for ch in str(text))


def _hex_rgb(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    return ",".join(f"{int(h[i:i + 2], 16) / 255:.4f}" for i in (0, 2, 4))


def _axis_coords(series: pd.Series) -> tuple[np.ndarray, list[str]]:
    """Numeric coordinates for one scatter axis, plus tick labels for text.

    matplotlib draws a column of strings (a corner sweep: ``tt``, ``ss``) as
    categories at 0, 1, … in order of first appearance. A pgfplots axis needs
    numbers, so the export puts the categories at the same positions and
    names the ticks.
    """
    values = series.dropna()
    if len(values) and all(isinstance(v, str) for v in values):
        labels = list(dict.fromkeys(values))
        pos = {lab: float(i) for i, lab in enumerate(labels)}
        return np.array([pos.get(v, np.nan) for v in series], dtype=float), labels
    return pd.to_numeric(series, errors="coerce").to_numpy(dtype=float), []


def _tick_options(axis: str, labels: list[str]) -> str:
    if not labels:
        return ""
    ticks = ",".join(str(i) for i in range(len(labels)))
    names = ",".join("{" + _tex_escape(lab) + "}" for lab in labels)
    return f"    {axis}tick={{{ticks}}}, {axis}ticklabels={{{names}}},\n"


def generate_scatter_latex_export(
    out_dir: str,
    name: str,
    rows: pd.DataFrame,
    x_col: str,
    y_col: str,
    group_col: str = "",
) -> tuple[Path, Path]:
    """Export a scatter (shmoo) plot as CSV + pgfplots .tex.

    *rows* are the rows the scatter drew, the frame ``draw_adv_plot`` returns
    with its artist, so the file holds exactly the plotted points. Verdicts
    (``data_loader.scatter_pass_mask``), the group order
    (``data_loader.sort_group_values``) and the colours are the figure's:
    ungrouped, passing points are green and failing ones red; grouped by
    *group_col*, colour is the group value and a failing point is a cross.

    Returns ``(csv_path, tex_path)``. Raises ``ValueError`` when there is no
    point to plot.
    """
    from chipify import data_loader as _dl

    if (rows is None or len(rows) == 0
            or x_col not in rows.columns or y_col not in rows.columns):
        raise ValueError("No scatter data available for the current selection.")

    x, x_labels = _axis_coords(rows[x_col])
    y, y_labels = _axis_coords(rows[y_col])
    drawn = ~(np.isnan(x) | np.isnan(y))
    passed = _dl.scatter_pass_mask(rows).to_numpy(dtype=bool)
    group = _dl.group_column(rows, group_col)

    color_defs: list[tuple[str, str]] = []
    # (column key, points, colour name, drawn as a cross)
    series: list[tuple[str, np.ndarray, str, bool]] = []
    # (colour name, cross, label)
    legend: list[tuple[str, bool, str]] = []
    if group:
        col = rows[group]
        values = _dl.sort_group_values(col.dropna().unique())
        for i, value in enumerate(values):
            cname = f"cfGrp{i}"
            r, g, b = category_color(i, len(values))
            color_defs.append((cname, f"{r:.4f},{g:.4f},{b:.4f}"))
            members = (col == value).to_numpy(dtype=bool)
            series.append((f"g{i}_pass", members & passed, cname, False))
            series.append((f"g{i}_fail", members & ~passed, cname, True))
            legend.append((cname, False, f"{group}={value}"))
        # The figure draws a point without a group value grey; dropping it
        # here would lose a point without a word.
        unassigned = col.isna().to_numpy(dtype=bool)
        series.append(("nogroup_pass", unassigned & passed, "gray", False))
        series.append(("nogroup_fail", unassigned & ~passed, "gray", True))
        if not passed.all():
            legend.append(("gray", True, "Fail"))
    else:
        color_defs += [("cfPass", _hex_rgb(SCATTER_PASS_HEX)),
                       ("cfFail", _hex_rgb(SCATTER_FAIL_HEX))]
        series += [("pass", passed, "cfPass", False),
                   ("fail", ~passed, "cfFail", False)]
        legend += [("cfPass", False, "Pass"), ("cfFail", False, "Fail")]

    columns: dict[str, np.ndarray] = {}
    plotted: list[tuple[str, str, bool]] = []
    for key, mask, cname, cross in series:
        keep = mask & drawn
        if not keep.any():
            continue
        columns[f"x_{key}"] = x[keep]
        columns[f"y_{key}"] = y[keep]
        plotted.append((key, cname, cross))
    if not plotted:
        raise ValueError("No scatter data available for the current selection.")

    # NaN-pad to the longest series so every series fits in one CSV; pgfplots
    # discards the "nan" cells.
    max_len = max(len(v) for v in columns.values())
    table = pd.DataFrame({
        k: np.concatenate([v, np.full(max_len - len(v), np.nan)])
        for k, v in columns.items()
    })
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    csv_filename = f"{name}_plot.csv"
    csv_path = Path(out_dir) / csv_filename
    table.to_csv(csv_path, index=False, na_rep="nan")

    def _mark(cname: str, cross: bool) -> str:
        if cross:
            return (f"mark=x, mark size=2.6pt, color={cname}, "
                    "mark options={line width=1.1pt}")
        return (f"mark=*, mark size=2pt, color={cname}, mark options="
                "{fill opacity=0.7, draw=black!70, line width=0.3pt}")

    # Explicit legend images and `forget plot` data: the legend lists each
    # group once, also a group whose points all failed, and never the
    # per-verdict series it is drawn as.
    lines = [f"    \\addlegendimage{{only marks, {_mark(cname, cross)}}}\n"
             f"    \\addlegendentry{{{_tex_escape(label)}}}"
             for cname, cross, label in legend]
    lines += [f"    \\addplot [only marks, forget plot, {_mark(cname, cross)}]"
              f" table [x=x_{key}, y=y_{key}] {{\\datatable}};"
              for key, cname, cross in plotted]

    title = f"Shmoo Plot: {_tex_escape(y_col)} vs {_tex_escape(x_col)}"
    if group:
        title += f", grouped by {_tex_escape(group)}"
    tex_content = (
        f"% Scatter plot: {y_col} vs {x_col}"
        + (f", grouped by {group}" if group else "") + "\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable\n\n"
        f"{_emit_color_defs(color_defs)}"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{axis}[\n"
        f"    title={{{title}}},\n"
        f"    xlabel={{{_tex_escape(x_col)}}},\n"
        f"    ylabel={{{_tex_escape(y_col)}}},\n"
        f"{_tick_options('x', x_labels)}"
        f"{_tick_options('y', y_labels)}"
        "    scale only axis, width=10cm, height=6cm,\n"
        "    grid=major, grid style={dashed, gray!30},\n"
        "    legend cell align={left},\n"
        "    legend style={\n"
        "        align=left, fill=white, draw=black!30, rounded corners=1pt,\n"
        "        at={(0.97,0.97)}, anchor=north east, font=\\small\n"
        "    },\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        + "\n".join(lines) + "\n"
        "\\end{axis}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex_content, encoding="utf-8")
    return csv_path, tex_path


def _histogram_xy(data, bins):
    """``(x_hist, y_hist, counts)`` for a pgfplots ``ybar interval`` plot."""
    # 'ybar interval' in PGFPlots needs the bin edges, not the centers!
    counts, edges = np.histogram(data, bins=bins, density=True)

    # For 'ybar interval', X and Y must be the same length; the last Y is ignored.
    x_hist = edges
    y_hist = np.append(counts, counts[-1] if len(counts)>0 else 0)
    return x_hist, y_hist, counts


def _histogram_fit(data, dist_type, counts):
    """``(fit_x, fit_y, fit_params, fit_legend_latex)`` of one distribution."""
    import scipy.stats as stats  # only needed for the histogram fit path
    fit_x = None
    fit_y = None
    fit_params = {}
    fit_legend_latex = ""

    if dist_type != "None" and len(data) > 1:
        fit_x = np.linspace(min(data), max(data), 100)
        try:
            if dist_type == "Gauss (Normal)":
                mu, std = stats.norm.fit(data)
                fit_y = stats.norm.pdf(fit_x, mu, std)
                fit_params = {'mu': mu, 'sigma': std}
                fit_legend_latex = r"Gaussian fit \\ $\mu=\formatnum{3}{\muVal}$ \\ $\sigma=\formatnum{3}{\sigmaVal}$"
                
            elif dist_type == "KDE (Smoothed)":
                kde = stats.gaussian_kde(data)
                fit_y = kde(fit_x)
                fit_legend_latex = "KDE Smooth"
                
            elif dist_type == "Uniform":
                loc, scale = stats.uniform.fit(data)
                fit_y = stats.uniform.pdf(fit_x, loc, scale)
                fit_params = {'loc': loc, 'scale': scale}
                fit_legend_latex = r"Uniform fit \\ $loc=\formatnum{3}{\locVal}$ \\ $scale=\formatnum{3}{\scaleVal}$"
                
            elif dist_type == "Log-Normal":
                shape, loc, scale = stats.lognorm.fit(data)
                fit_y = stats.lognorm.pdf(fit_x, shape, loc, scale)
                fit_params = {'shape': shape, 'loc': loc, 'scale': scale}
                fit_legend_latex = r"Log-Normal fit \\ $s=\formatnum{3}{\shapeVal}$ \\ $loc=\formatnum{3}{\locVal}$ \\ $scale=\formatnum{3}{\scaleVal}$"
                
            elif dist_type == "Exponential":
                loc, scale = stats.expon.fit(data)
                fit_y = stats.expon.pdf(fit_x, loc, scale)
                fit_params = {'loc': loc, 'scale': scale}
                fit_legend_latex = r"Exponential fit \\ $loc=\formatnum{3}{\locVal}$ \\ $scale=\formatnum{3}{\scaleVal}$"
                
            elif dist_type == "Chi-Squared":
                df_stat, loc, scale = stats.chi2.fit(data)
                fit_y = stats.chi2.pdf(fit_x, df_stat, loc=loc, scale=scale)
                fit_params = {'df': df_stat, 'loc': loc, 'scale': scale}
                fit_legend_latex = r"$\chi^2$ fit \\ $df=\formatnum{3}{\dfVal}$ \\ $loc=\formatnum{3}{\locVal}$ \\ $scale=\formatnum{3}{\scaleVal}$"

            if fit_y is not None:
                max_h = max(counts) if len(counts) > 0 else 1.0
                fit_y = np.nan_to_num(fit_y, nan=0.0, posinf=0.0, neginf=0.0)
                fit_y = np.clip(fit_y, 0.0, max_h * 1.5)
        except Exception:
            fit_x, fit_y = None, None
            fit_legend_latex = ""
    return fit_x, fit_y, fit_params, fit_legend_latex


#: Fit parameter -> its symbol in a grouped histogram's legend entry, as the
#: ungrouped entry writes it.
_FIT_SYMBOLS = {"mu": r"\mu", "sigma": r"\sigma", "loc": "loc",
                "scale": "scale", "shape": "s", "df": "df"}


def _letters(i: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA: a TeX macro name cannot hold digits."""
    out = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _spec_lines(spec_limits) -> str:
    """The histogram's dashed red spec-limit lines, with legend entries.

    Each line spans the full height (``rel axis cs``); an invisible point at
    the limit widens the x range to include it, as ``axvline`` widens the
    figure's.
    """
    out = []
    for label, value in zip(("Min Spec", "Max Spec"), spec_limits or (None, None)):
        if value is None:
            continue
        v = float(value)
        out.append(
            f"    % --- {label} ---\n"
            f"    \\addplot [draw=none, forget plot] coordinates {{({v:.10g},0)}};\n"
            f"    \\draw [color=cfSpec, dashed, very thick] ({{axis cs:{v:.10g},0}} |- {{rel axis cs:0,0}})"
            f" -- ({{axis cs:{v:.10g},0}} |- {{rel axis cs:0,1}});\n"
            f"    \\addlegendimage{{color=cfSpec, dashed, very thick}}\n"
            f"    \\addlegendentry{{{label} ({value:.4g})}}\n")
    return "".join(out)


def generate_latex_export(param_name, data_series, dist_type, bins, output_dir,
                          group_series=None, spec_limits=None):
    """Write ``<param>_plot.csv`` + ``.tex`` for one measurement's distribution.

    *group_series* is the swept input the histogram is grouped by: a Series
    named after its column and aligned with *data_series* by index. It draws
    one histogram and fit per group value, in the figure's order and colours
    (``data_loader.histogram_groups``, ``palette.category_color``).
    *spec_limits* is the measurement's ``(min, max)``
    (``data_loader.spec_limits``), drawn as the figure's dashed red lines.

    Returns ``(csv_path, tex_path)``, or ``None`` when the series holds no
    numeric data (callers must not report success then).
    """
    data = data_series.dropna().values
    if len(data) == 0:
        return None
    if group_series is not None and group_series.name:
        return _generate_grouped_histogram(param_name, data_series, group_series,
                                           dist_type, bins, output_dir, spec_limits)

    # 1. Compute the histogram.
    x_hist, y_hist, counts = _histogram_xy(data, bins)

    # 2. Compute the fit curve and its parameters.
    fit_x, fit_y, fit_params, fit_legend_latex = _histogram_fit(
        data, dist_type, counts)

    # 3. Generate the CSV with NaN padding so all columns are the same length.
    max_len = max(len(x_hist), len(fit_x) if fit_x is not None else 0)
    
    csv_dict = {
        'x_hist': np.pad(x_hist, (0, max_len - len(x_hist)), constant_values=np.nan),
        'y_hist': np.pad(y_hist, (0, max_len - len(y_hist)), constant_values=np.nan)
    }
    
    if fit_x is not None and fit_y is not None:
        csv_dict['x_curve'] = np.pad(fit_x, (0, max_len - len(fit_x)), constant_values=np.nan)
        csv_dict['y_curve'] = np.pad(fit_y, (0, max_len - len(fit_y)), constant_values=np.nan)
    else:
        csv_dict['x_curve'] = np.full(max_len, np.nan)
        csv_dict['y_curve'] = np.full(max_len, np.nan)
        
    for key, val in fit_params.items():
        arr = np.full(max_len, np.nan)
        arr[0] = val  # Write the value into row 0 exactly.
        csv_dict[key] = arr

    df = pd.DataFrame(csv_dict)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    # Measurement names may carry SPICE syntax (v(out), slashes …) — sanitise
    # for the filesystem; titles/labels keep the original name.
    stem = _safe_col(param_name)
    csv_filename = f"{stem}_plot.csv"
    csv_path = Path(output_dir) / csv_filename
    df.to_csv(csv_path, index=False)

    # 4. Generate the LaTeX code.
    tex_filename = f"{stem}_plot.tex"
    
    read_macros = ""
    for key in fit_params.keys():
        read_macros += f"\\pgfplotstablegetelem{{0}}{{{key}}}\\of\\datatable \\let\\{key}Val\\pgfplotsretval\n"

    # Build the TeX string.
    safe_param_name = param_name.replace('_', r'\_')
    tex_content = f"""% Plot for {param_name}
\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable

% Read parameters from row 0
{read_macros}
% Define helper macro (if not already defined globally)
\\providecommand{{\\formatnum}}[2]{{\\pgfmathprintnumber[fixed, precision=#1, zerofill]{{#2}}}}
\\definecolor{{cfSpec}}{{rgb}}{{{_hex_rgb(SPEC_HEX)}}}

\\begin{{center}}
\\begin{{tikzpicture}}
\\begin{{axis}}[
    title={{Simulation: {safe_param_name}}},
    xlabel={{Simulated Value}},
    ylabel={{Probability density}},
    ymin=0, enlarge x limits=0.05,
    grid=major, grid style={{solid, gray!20}},
    legend cell align={{left}},
    legend style={{
        align=left, fill=white, draw=black!30, rounded corners=1pt,
        at={{(0.95,0.95)}}, anchor=north east
    }},
    width=10cm, height=8cm,
    axis line style={{thick}}, tick style={{thick, black}}
]
    % --- 1. Histogram ---
    \\addplot [ybar interval, fill=blue!30, draw=blue!70] 
        table [x=x_hist, y=y_hist] {{\\datatable}};
    \\addlegendentry{{Histogram}}
"""

    if fit_x is not None:
        tex_content += f"""
    % --- 2. Fit curve ---
    \\addplot [color=red, very thick, no marks] 
        table [x=x_curve, y=y_curve] {{\\datatable}};
    \\addlegendentry{{{fit_legend_latex}}}
"""

    tex_content += _spec_lines(spec_limits)
    tex_content += """\\end{axis}
\\end{tikzpicture}
\\end{center}
"""

    tex_path = Path(output_dir) / tex_filename
    tex_path.write_text(tex_content)
    return csv_path, tex_path


def _generate_grouped_histogram(param_name, data_series, group_series,
                                dist_type, bins, output_dir, spec_limits=None):
    """:func:`generate_latex_export` grouped: one histogram and fit per group.

    As the figure draws it: the groups of ``data_loader.histogram_groups``, the
    colour of group *i* of *n* is ``category_color(i, n)`` (also when an empty
    group is left out), translucent bars, the fit in the group's colour, and one
    legend entry per group carrying its fit parameters.
    """
    from chipify import data_loader as _dl

    group = str(group_series.name)
    value_col = f"{group}__value"         # any name but the group's
    # Every row of the group column, also those without a value: the figure
    # counts a group whose runs all lack the measurement, and the colours of
    # the groups after it depend on that count.
    rows = pd.DataFrame({group: group_series})
    rows[value_col] = data_series        # aligned by index
    groups = _dl.histogram_groups(rows, value_col, group)

    columns: dict[str, np.ndarray] = {}
    color_defs: list[tuple[str, str]] = []
    read_macros: list[str] = []
    plots: list[str] = []
    for i, (label, grp) in enumerate(groups):
        grp_data = grp.to_numpy(dtype=float)
        if len(grp_data) == 0:
            continue
        cname = f"cfGrp{i}"
        color_defs.append((cname, _rgb_tex(category_color(i, len(groups)))))
        x_hist, y_hist, counts = _histogram_xy(grp_data, bins)
        fit_x, fit_y, fit_params, _ = _histogram_fit(grp_data, dist_type, counts)
        key = f"g{i}"
        columns[f"x_hist_{key}"] = x_hist
        columns[f"y_hist_{key}"] = y_hist

        entry = _tex_escape(label)
        have_fit = fit_x is not None and fit_y is not None
        if have_fit and fit_params:
            parts = []
            for pname, pval in fit_params.items():
                col = f"{pname}_{key}"
                macro = f"\\{pname}Val{_letters(i)}"
                columns[col] = np.array([pval], dtype=float)
                read_macros.append(f"\\pgfplotstablegetelem{{0}}{{{col}}}"
                                   f"\\of\\datatable \\let{macro}\\pgfplotsretval")
                parts.append(f"${_FIT_SYMBOLS.get(pname, pname)}"
                             f"=\\formatnum{{3}}{{{macro}}}$")
            entry += " (" + ", ".join(parts) + ")"
        # An explicit swatch: the legend image of a `ybar interval` plot is a
        # thin outline that does not show the group's fill colour.
        bars = f"fill={cname}, fill opacity=0.5, draw=black, line width=0.3pt"
        plots.append(
            f"    % --- group {i} ---\n"
            f"    \\addlegendimage{{area legend, {bars}}}\n"
            f"    \\addlegendentry{{{entry}}}\n"
            f"    \\addplot [ybar interval, {bars}, forget plot]\n"
            f"        table [x=x_hist_{key}, y=y_hist_{key}] {{\\datatable}};\n"
        )
        if have_fit:
            columns[f"x_curve_{key}"] = fit_x
            columns[f"y_curve_{key}"] = fit_y
            plots.append(
                f"    \\addplot [color={cname}, very thick, no marks, forget plot]\n"
                f"        table [x=x_curve_{key}, y=y_curve_{key}] {{\\datatable}};\n"
            )
    if not columns:
        return None

    # NaN-pad to the longest column so all series fit in one CSV; pgfplots
    # discards the "nan" cells.
    max_len = max(len(v) for v in columns.values())
    table = pd.DataFrame({
        k: np.concatenate([v, np.full(max_len - len(v), np.nan)])
        for k, v in columns.items()
    })
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    stem = _safe_col(param_name)
    csv_filename = f"{stem}_plot.csv"
    csv_path = Path(output_dir) / csv_filename
    table.to_csv(csv_path, index=False, na_rep="nan")

    tex_content = (
        f"% Plot for {param_name}, grouped by {group}\n"
        f"\\pgfplotstableread[col sep=comma]{{{csv_filename}}}\\datatable\n\n"
        "% Read parameters from row 0\n"
        + "".join(m + "\n" for m in read_macros) + "\n"
        "% Define helper macro (if not already defined globally)\n"
        "\\providecommand{\\formatnum}[2]{\\pgfmathprintnumber"
        "[fixed, precision=#1, zerofill]{#2}}\n\n"
        f"{_emit_color_defs(color_defs + [('cfSpec', _hex_rgb(SPEC_HEX))])}"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{axis}[\n"
        f"    title={{Simulation: {_tex_escape(param_name)},"
        f" grouped by {_tex_escape(group)}}},\n"
        "    xlabel={Simulated Value},\n"
        "    ylabel={Probability density},\n"
        "    ymin=0, enlarge x limits=0.05,\n"
        "    grid=major, grid style={solid, gray!20},\n"
        "    legend cell align={left},\n"
        "    legend style={\n"
        "        align=left, fill=white, draw=black!30, rounded corners=1pt,\n"
        "        at={(0.95,0.95)}, anchor=north east\n"
        "    },\n"
        "    width=10cm, height=8cm,\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        + "".join(plots)
        + _spec_lines(spec_limits)
        + "\\end{axis}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(output_dir) / f"{stem}_plot.tex"
    tex_path.write_text(tex_content, encoding="utf-8")
    return csv_path, tex_path


# ── Advanced (Analytics) plots ───────────────────────────────────────────────
# Each generator writes what ``plot_manager.draw_adv_plot`` draws, from the
# same headless ``plot_data`` computation: the yield matrix, the correlation
# heatmap, the tornado and the fail breakdown. Shapes are drawn as explicit
# rectangles and arcs in axis coordinates, so the output does not depend on
# the document's ``\pgfplotsset{compat=…}`` (bar widths in axis units do).

#: The print theme's text colour (``plot_manager.PRINT_THEME["fg"]``).
_PRINT_FG = "#2b2b2b"
#: Masked cells of the correlation heatmap (the figure's ``set_bad``).
_MASKED_HEX = "#7f7f7f"
#: The tornado's positive / negative bars, ungrouped.
TORNADO_POS_HEX = "#2ecc71"
TORNADO_NEG_HEX = "#e74c3c"
#: Spec-limit lines (histogram, distribution plots).
SPEC_HEX = "#e74c3c"


def _xcolor(rgb) -> str:
    """An RGB tuple or hex string as an inline xcolor expression."""
    r, g, b = (float(v) for v in _rgb_tex(rgb).split(","))
    return f"{{rgb,1:red,{r:.4f};green,{g:.4f};blue,{b:.4f}}}"


def _colormap(stops) -> str:
    """A pgfplots ``colormap`` value from palette stops."""
    return " ".join(f"rgb=({r:.4f},{g:.4f},{b:.4f})" for r, g, b in stops)


def _tick_list(labels) -> tuple[str, str]:
    ticks = ",".join(str(i) for i in range(len(labels)))
    names = ",".join("{" + _tex_escape(lab) + "}" for lab in labels)
    return ticks, names


def _write_matrix_tex(out_dir: str, name: str, *, values: np.ndarray,
                      xlabels, ylabels, cell_color, cell_text, title: str,
                      xlabel: str, ylabel: str, stops, vmin: float, vmax: float,
                      rotate_x: bool = False) -> tuple[Path, Path]:
    """A heat map as pgfplots axis with one filled rectangle per cell.

    *values* is ``[row][col]`` (rows top to bottom, as ``matshow`` draws
    them); *cell_color(v)* the fill of a cell, *cell_text(v)* its label and
    text colour (``None`` for no label). NaN cells are left out.
    """
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    ny, nx = values.shape
    long = [{"row": ylabels[i], "column": xlabels[j], "value": values[i, j]}
            for i in range(ny) for j in range(nx)]
    csv_path = Path(out_dir) / f"{name}_plot.csv"
    pd.DataFrame(long).to_csv(csv_path, index=False, na_rep="nan")

    cells: list[str] = []
    for i in range(ny):
        for j in range(nx):
            v = values[i, j]
            if isinstance(v, float) and np.isnan(v):
                continue
            cells.append(f"    \\fill [fill={_xcolor(cell_color(v))}] "
                         f"(axis cs:{j - 0.5},{i - 0.5}) rectangle "
                         f"(axis cs:{j + 0.5},{i + 0.5});")
            label = cell_text(v)
            if label is not None:
                text, color = label
                cells.append(f"    \\node [text={_xcolor(color)}, font=\\small] "
                             f"at (axis cs:{j},{i}) {{{text}}};")
    xticks, xnames = _tick_list(xlabels)
    yticks, ynames = _tick_list(ylabels)
    x_style = ("    xticklabel style={rotate=45, anchor=north east, font=\\small},\n"
               if rotate_x else "")
    tex = (
        f"% {title}\n"
        "% Data: " + csv_path.name + "\n"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{axis}[\n"
        f"    title={{{_tex_escape(title)}}},\n"
        f"    xlabel={{{_tex_escape(xlabel)}}}, ylabel={{{_tex_escape(ylabel)}}},\n"
        "    scale only axis, width=8cm, height=8cm,\n"
        f"    xmin=-0.5, xmax={nx - 0.5}, ymin=-0.5, ymax={ny - 0.5}, y dir=reverse,\n"
        f"    xtick={{{xticks}}}, xticklabels={{{xnames}}},\n"
        f"    ytick={{{yticks}}}, yticklabels={{{ynames}}},\n"
        f"{x_style}"
        "    tick style={draw=none}, axis on top,\n"
        f"    colormap={{chipify}}{{{_colormap(stops)}}},\n"
        f"    colorbar, point meta min={vmin}, point meta max={vmax},\n"
        "]\n"
        + "\n".join(cells) + "\n"
        "\\end{axis}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex, encoding="utf-8")
    return csv_path, tex_path


def generate_corner_yield_latex_export(out_dir: str, name: str,
                                       matrix) -> tuple[Path, Path]:
    """Export a corner yield matrix (``plot_data.YieldMatrix``) as CSV + .tex:
    yield per block in the figure's red-yellow-green, with its percentages."""
    from chipify.palette import RDYLGN_STOPS, rdylgn

    table = matrix.table

    def _text(v):
        # The figure's rule: black on the light mid-range cells.
        return (f"{v * 100:.0f}\\%", "#000000" if 0.3 < v < 0.7 else _PRINT_FG)

    return _write_matrix_tex(
        out_dir, name, values=table.to_numpy(dtype=float),
        xlabels=[str(c) for c in table.columns], ylabels=[str(i) for i in table.index],
        cell_color=rdylgn, cell_text=_text, title=matrix.title,
        xlabel=matrix.x_col, ylabel=matrix.y_col, stops=RDYLGN_STOPS,
        vmin=0, vmax=1)


def generate_correlation_latex_export(out_dir: str, name: str,
                                      corr: pd.DataFrame) -> tuple[Path, Path]:
    """Export a correlation heatmap (``plot_data.correlation``) as CSV + .tex,
    the self-correlation diagonal grey as in the figure."""
    from chipify.palette import COOLWARM_STOPS, coolwarm

    values = corr.to_numpy(dtype=float).copy()
    diagonal = np.eye(len(values), dtype=bool)

    def _color(v):
        return coolwarm((v + 1.0) / 2.0)

    # The diagonal is drawn grey, not coloured: write it as its own value.
    out = _write_matrix_tex(
        out_dir, name, values=np.where(diagonal, np.nan, values),
        xlabels=list(map(str, corr.columns)), ylabels=list(map(str, corr.index)),
        cell_color=_color, cell_text=lambda _v: None,
        title="Parameter Correlation Matrix", xlabel="", ylabel="",
        stops=COOLWARM_STOPS, vmin=-1, vmax=1, rotate_x=True)
    tex = out[1].read_text(encoding="utf-8")
    grey = "\n".join(f"    \\fill [fill={_xcolor(_MASKED_HEX)}] (axis cs:{k - 0.5},{k - 0.5})"
                     f" rectangle (axis cs:{k + 0.5},{k + 0.5});"
                     for k in range(len(values)))
    tex = tex.replace("\\end{axis}", grey + "\n\\end{axis}", 1)
    out[1].write_text(tex, encoding="utf-8")
    pd.DataFrame(values, index=corr.index, columns=corr.columns).to_csv(out[0])
    return out


def generate_tornado_latex_export(out_dir: str, name: str,
                                  bars) -> tuple[Path, Path]:
    """Export a sensitivity tornado (``plot_data.Tornado``) as CSV + .tex.

    Ungrouped, a green bar is a positive correlation and a red one negative;
    grouped, each parameter has one bar per group value in the group's
    colour, as the figure draws them.
    """
    if bars is None or not bars.bars:
        raise ValueError("No sensitivity data for the current selection.")
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    labels = [p for p, _ in bars.bars]
    n = len(bars.groups)
    height = 0.8 / n if bars.grouped else 0.8
    records, shapes, legend = [], [], []
    for k, g in enumerate(bars.groups):
        color = category_color(k, n) if bars.grouped else None
        if bars.grouped:
            legend.append(f"    \\addlegendimage{{area legend, fill={_xcolor(color)},"
                          " fill opacity=0.8, draw=black}\n"
                          f"    \\addlegendentry{{{_tex_escape(f'{bars.group}={g}')}}}")
        for i, (param, values) in enumerate(bars.bars):
            v = values[k]
            records.append({"parameter": param, "group": "" if g is None else g,
                            "correlation": v})
            if np.isnan(v):
                continue
            y = i - 0.4 + height * (k + 0.5) if bars.grouped else float(i)
            fill = color if bars.grouped else (TORNADO_POS_HEX if v >= 0 else TORNADO_NEG_HEX)
            shapes.append(f"    \\filldraw [fill={_xcolor(fill)}, fill opacity=0.8,"
                          " draw=black, line width=0.4pt]"
                          f" (axis cs:0,{y - height / 2:.4f}) rectangle"
                          f" (axis cs:{v:.6g},{y + height / 2:.4f});")
    csv_path = Path(out_dir) / f"{name}_plot.csv"
    pd.DataFrame(records).to_csv(csv_path, index=False, na_rep="nan")

    vals = [v for _, vs in bars.bars for v in vs if not np.isnan(v)] + [0.0]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.05 or 0.05
    ticks, names = _tick_list(labels)
    title = f"Sensitivity Analysis for: {bars.target}"
    if bars.grouped:
        title += f", grouped by {bars.group}"
    tex = (
        f"% {title}\n"
        "\\begin{center}\n"
        "\\begin{tikzpicture}\n"
        "\\begin{axis}[\n"
        f"    title={{{_tex_escape(title)}}},\n"
        "    xlabel={Correlation Impact (Sensitivity)},\n"
        "    scale only axis, width=10cm, height=6cm,\n"
        f"    xmin={lo - pad:.6g}, xmax={hi + pad:.6g},"
        f" ymin=-0.6, ymax={len(labels) - 0.4},\n"
        f"    ytick={{{ticks}}}, yticklabels={{{names}}},\n"
        "    xmajorgrids, grid style={dashed, gray!30},\n"
        "    legend cell align={left},\n"
        "    legend style={fill=white, draw=black!30, font=\\small,"
        " at={(0.97,0.03)}, anchor=south east},\n"
        "    axis line style={thick}, tick style={thick, black}\n"
        "]\n"
        + ("\n".join(legend) + "\n" if legend else "")
        + "\n".join(shapes) + "\n"
        f"    \\draw [gray] (axis cs:0,-0.6) -- (axis cs:0,{len(labels) - 0.4});\n"
        "\\end{axis}\n"
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex, encoding="utf-8")
    return csv_path, tex_path


#: The fail breakdown's message colours (``plot_data.FailBreakdown.status``).
_STATUS_HEX = {"neutral": _PRINT_FG, "error": "#e74c3c", "warn": "#f39c12",
               "ok": "#2ecc71"}


def generate_fail_breakdown_latex_export(out_dir: str, name: str,
                                         breakdown) -> tuple[Path, Path]:
    """Export the fail breakdown (``plot_data.FailBreakdown``) as CSV + .tex.

    A plain TikZ pie, no extra package: the figure's slices, start angle 140°
    counter-clockwise, Pastel1 colours, the largest slice pulled out, one
    decimal of percent inside and the measurement name outside. Without a
    failure the figure's message is written instead (100 % yield is a
    result, not an error).
    """
    from chipify.palette import pastel1_samples

    Path(out_dir).mkdir(parents=True, exist_ok=True)
    counts = breakdown.counts
    total = sum(counts.values())
    csv_path = Path(out_dir) / f"{name}_plot.csv"
    pd.DataFrame([{"measurement": k, "failures": v,
                   "percent": 100.0 * v / total if total else 0.0}
                  for k, v in counts.items()],
                 columns=["measurement", "failures", "percent"]).to_csv(csv_path, index=False)
    title = "Fail Breakdown: Which constraints caused failures?"
    if not counts:
        body = (f"  \\node [align=center, font=\\bfseries\\large,"
                f" text={_xcolor(_STATUS_HEX[breakdown.status])}] at (0,0)"
                f" {{{_tex_escape(breakdown.message).replace(chr(10), ' ' + chr(92) + chr(92) + ' ')}}};\n")
    else:
        colors = pastel1_samples(len(counts))
        biggest = max(counts.values())
        parts = []
        angle = 140.0
        for (label, size), color in zip(counts.items(), colors):
            sweep = 360.0 * size / total
            a0, a1 = angle, angle + sweep
            mid = (a0 + a1) / 2.0
            shift = 0.1 if size == biggest else 0.0
            anchor = "east" if 90.0 < (mid % 360.0) < 270.0 else "west"
            parts.append(
                f"  \\begin{{scope}}[shift={{({mid:.3f}:{shift})}}]\n"
                f"    \\filldraw [fill={_xcolor(color)}, draw={_xcolor('#c8c8c8')}, line width=0.8pt]"
                f" (0,0) -- ({a0:.3f}:1) arc[start angle={a0:.3f}, end angle={a1:.3f}, radius=1] -- cycle;\n"
                f"    \\node [font=\\bfseries\\small] at ({mid:.3f}:0.6)"
                f" {{{100.0 * size / total:.1f}\\%}};\n"
                f"    \\node [anchor={anchor}, font=\\small] at ({mid:.3f}:1.1)"
                f" {{{_tex_escape(label)}}};\n"
                "  \\end{scope}\n")
            angle = a1
        body = "".join(parts)
    tex = (
        f"% {title}\n"
        "% Data: " + csv_path.name + "\n"
        "\\begin{center}\n"
        "\\begin{tikzpicture}[scale=2.5]\n"
        f"  \\node [font=\\bfseries] at (0,1.45) {{{_tex_escape(title)}}};\n"
        + body +
        "\\end{tikzpicture}\n"
        "\\end{center}\n"
    )
    tex_path = Path(out_dir) / f"{name}_plot.tex"
    tex_path.write_text(tex, encoding="utf-8")
    return csv_path, tex_path


#: Analytics modes with a pgfplots generator (plot plugins answer through
#: ``supports_latex``; see :func:`adv_latex_available`).
ADV_LATEX_MODES = ("Scatter Plot", "Corner Yield Matrix", "Correlation Heatmap",
                   "Sensitivity (Tornado)", "Fail Breakdown (Pie Chart)")


def _plot_plugin(mode: str):
    try:
        from chipify.plugin_loader import get_plot_plugins
        for cls in get_plot_plugins():
            if cls.name == mode:
                return cls
    except Exception:  # noqa: BLE001 — a broken plugin has no TeX
        return None
    return None


def adv_latex_available(mode: str) -> bool:
    """True when Analytics *mode* has a TeX export: the one question the
    Analytics tab, the dashboard cell and the report renderer ask."""
    if mode in ADV_LATEX_MODES:
        return True
    cls = _plot_plugin(mode)
    return bool(cls is not None and getattr(cls, "supports_latex", False))


def generate_adv_latex_export(out_dir: str, name: str, mode: str, df, stim, *,
                              x_col: str = "", y_col: str = "", target: str = "",
                              group_col: str = "", plugin_param=None
                              ) -> tuple[Path, Path]:
    """Write Analytics *mode* as CSV + .tex, from the rows its figure draws.

    The same scoping as ``draw_adv_plot`` (``data_loader.plot_rows`` over
    ``plot_data.adv_plot_columns``) and the same ``plot_data`` computation,
    so the file holds what the figure shows. Raises ``ValueError`` when the
    selection gives nothing to plot, and for a mode without a generator.
    """
    from chipify import data_loader as _dl
    from chipify import plot_data

    if df is None or stim is None:
        raise ValueError("No simulation data loaded.")
    rows = _dl.plot_rows(df, stim, plot_data.adv_plot_columns(
        mode, x_col, y_col, target, plugin_param))
    if mode == "Scatter Plot":
        return generate_scatter_latex_export(out_dir, name, rows, x_col, y_col,
                                             group_col or "")
    if mode == "Corner Yield Matrix":
        matrix = plot_data.corner_yield(rows, x_col, y_col)
        if matrix is None:
            raise ValueError("Pick the matrix's X and Y sweep parameters first.")
        return generate_corner_yield_latex_export(out_dir, name, matrix)
    if mode == "Correlation Heatmap":
        corr = plot_data.correlation(rows)
        if corr is None:
            raise ValueError("Not enough varying data for a correlation map.")
        return generate_correlation_latex_export(out_dir, name, corr)
    if mode == "Sensitivity (Tornado)":
        return generate_tornado_latex_export(
            out_dir, name, plot_data.tornado(rows, stim, target, group_col))
    if mode == "Fail Breakdown (Pie Chart)":
        return generate_fail_breakdown_latex_export(
            out_dir, name, plot_data.fail_breakdown(rows, stim))
    cls = _plot_plugin(mode)
    if cls is not None and getattr(cls, "supports_latex", False):
        kwargs: dict = {}
        if getattr(cls, "supports_param", False):
            kwargs["param"] = plugin_param
        if getattr(cls, "supports_group", False):
            kwargs["group"] = _dl.group_column(rows, group_col) or None
        return cls().export_latex(out_dir, name, rows, stim, **kwargs)
    raise ValueError(f"No TeX export for {mode!r}.")
