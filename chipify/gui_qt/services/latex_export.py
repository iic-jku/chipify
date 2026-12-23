# Copyright (c) 2026 Santiago Hofwimmer
"""
latex_export.py – Qt wiring for the pgfplots/LaTeX exporters.

Surfaces the framework-agnostic generators in :mod:`chipify.export_latex` to the
Qt tabs and the dashboard cells, mirroring the legacy CustomTkinter "TeX
Export" buttons. The histogram distribution, the scatter and the
transient/DC/Bode/noise overlays each write a ``.csv`` plus a ``.tex`` into
``OUT_DIR/latex/``; this module owns the directory, the dispatch, and all
user-facing messaging so the tab methods stay thin.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtWidgets import QMessageBox, QWidget

from chipify import settings

log = logging.getLogger("chipify.gui_qt.latex_export")


def _latex_dir() -> str:
    return str(Path(settings.OUT_DIR) / "latex")


def export_histogram_latex(
    parent: QWidget,
    param: str,
    data_series,
    dist_type: str,
    bins,
    group_series=None,
    spec_limits=None,
) -> None:
    """Write the current distribution (+ optional fit) as pgfplots CSV + .tex.

    *group_series*, the group-by column of the drawn rows (``None`` when
    ungrouped), exports one histogram per group, as the figure draws them;
    *spec_limits* (``data_loader.spec_limits``) the dashed limit lines.
    """
    if not param or param == "-" or data_series is None or len(data_series) == 0:
        QMessageBox.information(
            parent, "TeX Export",
            "Nothing to export — run a simulation and pick a measurement first.",
        )
        return

    from chipify import export_latex

    out_dir = _latex_dir()
    try:
        written = export_latex.generate_latex_export(
            param, data_series, dist_type, bins, out_dir,
            group_series=group_series, spec_limits=spec_limits,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Histogram LaTeX export failed: %s", exc)
        QMessageBox.critical(parent, "TeX Export", f"LaTeX export failed:\n{exc}")
        return
    if written is None:
        QMessageBox.information(
            parent, "TeX Export",
            f"{param} carries no numeric data in this run — nothing exported.",
        )
        return
    csv_path, tex_path = written
    log.info("Exported %s histogram LaTeX to %s", param, out_dir)
    QMessageBox.information(
        parent, "TeX Export",
        f"Exported {param} to:\n  {tex_path}\n  {csv_path}",
    )


def export_overlay_latex(
    parent: QWidget,
    view: str,
    analysis_dir: str,
    run_ids: list[str],
    signals: list[str],
    equations: list | None = None,
    group_map: dict | None = None,
    group_label: str = "",
    pass_map: dict | None = None,
    window: str = "",
    data=None,
) -> None:
    """Write a waveform overlay (transient / DC / Bode / noise / spectrum) as
    pgfplots CSV + .tex.

    *view* is the waveform view on screen (``plot_manager.WAVEFORM_DRAWERS``
    key). *group_map*, *group_label* and *pass_map* are what the figure was
    drawn with (``transient_loader.run_group_map`` / ``run_pass_map`` and the
    Group-by column), so a grouped overlay exports grouped and a failing run
    red; *window* is the spectrum's FFT window. *data* is the
    ``overlay_data.OverlayData`` the figure drew, when the caller has it: the
    file then holds exactly those curves without reading the CSVs again.
    """
    if not analysis_dir:
        QMessageBox.information(
            parent, "TeX Export",
            "No analysis data found. Run a simulation first.",
        )
        return
    if not signals:
        QMessageBox.information(parent, "TeX Export", "Select at least one signal first.")
        return

    from chipify import export_latex

    generate, name = export_latex.OVERLAY_LATEX_EXPORTS.get(
        view, export_latex.OVERLAY_LATEX_EXPORTS["transient"])
    extra = {"window": window} if view == "spectrum" else {}
    out_dir = _latex_dir()
    try:
        csv_path, tex_path = generate(
            out_dir, name, analysis_dir, run_ids, signals, equations=equations,
            group_map=group_map, group_label=group_label, pass_map=pass_map,
            data=data, **extra,
        )
    except ValueError as exc:
        # Raised when the current selection yields no plottable data.
        QMessageBox.information(parent, "TeX Export", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Overlay LaTeX export failed: %s", exc)
        QMessageBox.critical(parent, "TeX Export", f"Export failed:\n{exc}")
        return
    log.info("Exported %s overlay LaTeX to %s", view, out_dir)
    message = f"Exported:\n  {tex_path}\n  {csv_path}"
    points = export_latex.large_figure_points(tex_path)
    if points:
        message += (f"\n\nThe figure has {points:,} data points, more than pdflatex's "
                    "default memory holds: compile it with lualatex.")
    QMessageBox.information(parent, "TeX Export", message)


def export_adv_latex(parent: QWidget, mode: str, df, stim, *, x_col: str = "",
                     y_col: str = "", target: str = "", group_col: str = "",
                     plugin_param=None) -> None:
    """Write Analytics *mode* as pgfplots CSV + .tex, as the figure shows it.

    The Analytics tab's and the dashboard cell's TeX for the yield matrix,
    the correlation heatmap, the tornado, the fail breakdown and plot plugins
    with a TeX hook (the scatter has :func:`export_scatter_latex`). The file
    is named like the same plot in a datasheet's ``reports:`` block.
    """
    from chipify import export_latex
    from chipify.report_service import default_plot_name
    from chipify.reports import PLOT_TYPES, PlotSpec

    if df is None or stim is None:
        QMessageBox.information(parent, "TeX Export",
                                "Nothing to export — run a simulation first.")
        return
    group = "" if group_col in ("", "None") else group_col
    ptype = next((k for k, t in PLOT_TYPES.items() if t.adv_mode == mode), "")
    if ptype:
        options = {"x": x_col, "y": y_col, "target": target, "group": group,
                   "param": plugin_param or ""}
        allowed = set(PLOT_TYPES[ptype].required) | set(PLOT_TYPES[ptype].optional)
        stem = default_plot_name(PlotSpec(ptype, options={
            k: v for k, v in options.items() if k in allowed and v}))
    else:
        stem = export_latex._safe_col(mode)
    out_dir = _latex_dir()
    try:
        csv_path, tex_path = export_latex.generate_adv_latex_export(
            out_dir, stem, mode, df, stim, x_col=x_col, y_col=y_col,
            target=target, group_col=group, plugin_param=plugin_param)
    except ValueError as exc:
        QMessageBox.information(parent, "TeX Export", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("%s LaTeX export failed: %s", mode, exc)
        QMessageBox.critical(parent, "TeX Export", f"Export failed:\n{exc}")
        return
    log.info("Exported %s LaTeX to %s", mode, out_dir)
    QMessageBox.information(parent, "TeX Export",
                            f"Exported:\n  {tex_path}\n  {csv_path}")


def export_scatter_latex(
    parent: QWidget,
    rows,
    x_col: str,
    y_col: str,
    group_col: str = "",
) -> None:
    """Write the drawn scatter as pgfplots CSV + .tex.

    *rows* is the frame the scatter drew (``draw_adv_plot``'s second return
    value), so the export holds exactly the points on screen. The file is named
    like the same plot in a datasheet's ``reports:`` block.
    """
    if rows is None or len(rows) == 0:
        QMessageBox.information(
            parent, "TeX Export",
            "Nothing to export — draw a scatter plot with an X and a Y first.",
        )
        return

    from chipify import export_latex
    from chipify.report_service import default_plot_name
    from chipify.reports import PlotSpec

    group = "" if group_col in ("", "None") else group_col
    stem = default_plot_name(PlotSpec(
        "scatter", options={"x": x_col, "y": y_col, "group": group}))
    out_dir = _latex_dir()
    try:
        csv_path, tex_path = export_latex.generate_scatter_latex_export(
            out_dir, stem, rows, x_col, y_col, group,
        )
    except ValueError as exc:
        QMessageBox.information(parent, "TeX Export", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Scatter LaTeX export failed: %s", exc)
        QMessageBox.critical(parent, "TeX Export", f"Export failed:\n{exc}")
        return
    log.info("Exported scatter LaTeX to %s", out_dir)
    QMessageBox.information(parent, "TeX Export", f"Exported:\n  {tex_path}\n  {csv_path}")
