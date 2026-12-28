# Copyright (c) 2026 Santiago Hofwimmer
import copy
import logging
from pathlib import Path

import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.artist import Artist
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D
from matplotlib.markers import MarkerStyle
from matplotlib.ticker import FixedLocator, FuncFormatter, MaxNLocator
from chipify import buses as _buses
from chipify import data_loader as _dl
from chipify import plot_data
from chipify import settings
from chipify.overlay_style import FAIL_HEX, OverlayStyle
from chipify.palette import category_color

log = logging.getLogger("chipify.plot_manager")

# NOTE: ``scipy.stats`` (~0.8s to import, and it drags in ``scipy.spatial``) is
# imported lazily inside ``draw_histogram`` — the only consumer — so it stays off
# the GUI launch path. ``app._start_import_warmup`` pre-imports it on a background
# thread after the window is shown, so the first histogram fit isn't laggy either.


# Default palette used when no theme dict is supplied (preserves the
# pre-theming behaviour: dark axes with white text).
_DEFAULT_THEME: dict = {
    "bg":          "#1a1a1a",
    "fg":          "white",
    "grid":        "gray",
    "spine":       "white",
    "legend_bg":   "#2b2b2b",
    "legend_edge": "gray",
    "legend_text": "white",
    "accent":      "#3484F0",
}


#: Light theme for paper output. Lets the PDF report draw through the same
#: histogram renderer the GUI and the standalone figures use, instead of
#: keeping a second implementation just to get white-background styling.
PRINT_THEME: dict = {
    "bg":          "white",
    "fg":          "#2b2b2b",
    "grid":        "#c8c8c8",
    "spine":       "#c8c8c8",
    "legend_bg":   "white",
    "legend_edge": "#c8c8c8",
    "legend_text": "#2b2b2b",
    "accent":      "#1a5fa8",
}


def _resolve_theme(theme: dict | None, bg_color: str | None = None) -> dict:
    """Return a complete theme dict, filling missing keys from defaults.

    If *bg_color* is supplied (legacy callers), it overrides ``theme["bg"]``.
    """
    base = dict(_DEFAULT_THEME)
    if theme:
        base.update({k: v for k, v in theme.items() if v is not None})
    if bg_color is not None:
        base["bg"] = bg_color
    return base


def param_plugin_modes() -> set[str]:
    """Names of plot plugins that take a measurement selector (supports_param).

    Lives here beside the mode dispatch rather than in the tabs: the Analytics
    tab and the dashboard cell both need it and had byte-identical copies.
    """
    try:
        from chipify.plugin_loader import get_plot_plugins
        return {cls.name for cls in get_plot_plugins()
                if getattr(cls, "supports_param", False)}
    except Exception:  # noqa: BLE001
        return set()


#: Analytics modes that colour by a swept input ("Group by").
GROUPED_ADV_MODES = ("Scatter Plot", "Sensitivity (Tornado)")


def mode_supports_group(mode: str) -> bool:
    """True when Analytics *mode* offers grouping by a swept input.

    The scatter and the tornado, plus plot plugins declaring
    ``supports_group``. The yield matrix, the correlation heatmap and the fail
    pie do not group: their axes or their single pie already are the grouping
    (evaluated per plot type when the grouping rule was set). One answer for
    the Analytics tab and the dashboard cell.
    """
    if mode in GROUPED_ADV_MODES:
        return True
    try:
        from chipify.plugin_loader import get_plot_plugins
        return any(cls.name == mode and getattr(cls, "supports_group", False)
                   for cls in get_plot_plugins())
    except Exception:  # noqa: BLE001
        return False


def xy_axis_options(mode, df, stim, derived_cols=()) -> list[str]:
    """X/Y choices for an Analytics *mode*, for the tab and the dashboard cell.

    The Corner Yield Matrix pivots on discrete inputs only (``PlotColumns``),
    so it offers the swept parameters; the scatter offers every plottable
    column. The cell once shared the scatter's list with the matrix, which
    then offered measurements: one row or column per sample.
    """
    if mode == "Corner Yield Matrix":
        return _dl.compute_plot_cols(df, stim).sweep_params
    return _dl.scatter_axis_columns(df, stim, derived_cols)


_adv_plot_columns = plot_data.adv_plot_columns


_FAIL_COLOR = FAIL_HEX

#: The scatter's passing-point colour (``export_latex.SCATTER_PASS_HEX``).
_PASS_COLOR = "#2ecc71"


def _marker_path(marker: str):
    """The path ``ax.scatter`` draws for *marker*, in marker units."""
    style = MarkerStyle(marker)
    return style.get_path().transformed(style.get_transform())


class _OverlayStyle(OverlayStyle):
    """The figure's side of :class:`chipify.overlay_style.OverlayStyle`.

    The policy is shared with the TeX export; this adds what only the figure
    needs: matplotlib's own viridis for the run shades and ``Line2D`` legend
    handles.
    """

    def __init__(self, signals, run_ids, group_map=None, group_label="",
                 pass_map=None, bits=False):
        super().__init__(signals, run_ids, group_map=group_map,
                         group_label=group_label, pass_map=pass_map,
                         shade=plt.cm.viridis, bits=bits)

    def legend_handles(self, roles=()) -> list:
        """The handles, or only those whose colour key has one of *roles*."""
        return [Line2D([0], [0], color=self.resolve(key), linewidth=1.5,
                       linestyle=ls, label=label)
                for key, ls, label in self.legend_entries()
                if not roles or key[0] in roles]


class _ValueTexts(Artist):
    """The texts in the value boxes of a stacked plot's digital block.

    Chosen and placed while drawing, so they fit after every zoom and resize
    and in an export at another resolution.
    """

    _SIZE = 8.0

    def __init__(self, ax, texts, x_scale: float, color) -> None:
        super().__init__()
        self._texts = [_buses.ValueText(t.pane, t.x0 * x_scale, t.x1 * x_scale, t.y, t.text)
                       for t in texts]
        self._color = color
        self._font = FontProperties(size=self._SIZE)
        #: What the last draw showed, for tests.
        self.shown: list[str] = []
        self.set_in_layout(False)
        self.set_zorder(4)
        ax.add_artist(self)

    def draw(self, renderer) -> None:
        ax = self.axes
        if not self.get_visible() or ax is None:
            return
        _w, h, d = renderer.get_text_width_height_descent("0F", self._font, False)
        fits = _buses.fitting_texts(self._texts, ax.get_xlim(), ax.bbox.width, _w / 2)
        gc = renderer.new_gc()
        gc.set_foreground(self._color)
        gc.set_clip_rectangle(ax.bbox)
        flip = renderer.get_canvas_width_height()[1] if renderer.flipy() else None
        self.shown = [t for _x, _y, t in fits]
        for x, y, text in fits:
            px, py = ax.transData.transform((x, y))
            w = renderer.get_text_width_height_descent(text, self._font, False)[0]
            py = py - h / 2 + d
            renderer.draw_text(gc, px - w / 2, py if flip is None else flip - py,
                               text, self._font, 0)
        gc.restore()
        self.stale = False


class PlotManager:
    @staticmethod
    def draw_histogram(fig, ax, canvas, df, current_stim, param, dist_type,
                       group_col, bins_val, do_zoom, comp_run, theme=None,
                       tight=True):
        import scipy.stats as stats  # lazy: keeps scipy off the GUI launch path
        from chipify import data_loader as _dl

        # Takes the FULL results frame and scopes it here, to the runs where
        # this measurement's own testbench produced data. Callers used to
        # pre-filter with valid_rows, which empties the frame as soon as any
        # *other* testbench fails and blanked every chart in the app.
        valid_df = _dl.plot_rows(df, current_stim, [param])
        th = _resolve_theme(theme)
        ax.clear()
        ax.set_facecolor(th["bg"])
        ax.grid(True, linestyle='--', alpha=0.3, color=th["grid"])
        for spine in ax.spines.values():
            spine.set_edgecolor(th["spine"])
        ax.tick_params(colors=th["fg"])
        title_suffix = f" grouped by {group_col}" if group_col != "None" else ""
        ax.set_title(f"Distribution of: {param}{title_suffix}", color=th["fg"], pad=10)
        ax.set_xlabel("Simulated Value", color=th["fg"])
        ax.set_ylabel("Density", color=th["fg"])
        
        b = 'auto' if bins_val == "Auto" else int(bins_val)
        data_min, data_max = float('inf'), float('-inf')
        
        # The same split, order and labels as the TeX export.
        groups = [(label or "Current Run", values) for label, values
                  in _dl.histogram_groups(valid_df, param, group_col)]

        for i, (grp_name, grp_data) in enumerate(groups):
            if grp_data.empty: continue

            if min(grp_data) < data_min: data_min = min(grp_data)
            if max(grp_data) > data_max: data_max = max(grp_data)

            c = '#3484F0' if group_col == "None" else category_color(i, len(groups))
            label_text, fit_x, fit_y = grp_name, None, None
            
            if len(grp_data) > 1 and dist_type != "None":
                x_fit = np.linspace(min(grp_data), max(grp_data), 100)
                try:
                    if dist_type == "Gauss (Normal)":
                        mu, std = stats.norm.fit(grp_data)
                        fit_y, fit_x = stats.norm.pdf(x_fit, mu, std), x_fit
                        label_text += f" (μ={mu:.3g}, σ={std:.3g})"
                    elif dist_type == "KDE (Smoothed)":
                        kde = stats.gaussian_kde(grp_data)
                        fit_y, fit_x = kde(x_fit), x_fit
                    elif dist_type == "Uniform":
                        loc, scale = stats.uniform.fit(grp_data)
                        fit_y, fit_x = stats.uniform.pdf(x_fit, loc, scale), x_fit
                    elif dist_type == "Log-Normal":
                        shape, loc, scale = stats.lognorm.fit(grp_data)
                        fit_y, fit_x = stats.lognorm.pdf(x_fit, shape, loc, scale), x_fit
                        label_text += f" (s={shape:.2g}, loc={loc:.2g}, scale={scale:.2g})"
                    elif dist_type == "Exponential":
                        loc, scale = stats.expon.fit(grp_data)
                        fit_y, fit_x = stats.expon.pdf(x_fit, loc, scale), x_fit
                        label_text += f" (loc={loc:.2g}, scale={scale:.2g})"
                    elif dist_type == "Chi-Squared":
                        df_stat, loc, scale = stats.chi2.fit(grp_data)
                        fit_y, fit_x = stats.chi2.pdf(x_fit, df_stat, loc=loc, scale=scale), x_fit
                        label_text += f" (df={df_stat:.2g}, loc={loc:.2g}, scale={scale:.2g})"
                except Exception: pass

            counts, bins_plot, patches = ax.hist(grp_data, bins=b, density=True, color=c, alpha=0.5, edgecolor=th["fg"], linewidth=0.5, label=label_text)
            max_hist_height = max(counts) if len(counts) > 0 else 1.0

            if fit_x is not None and fit_y is not None:
                fit_y_safe = np.nan_to_num(fit_y, nan=0.0, posinf=0.0, neginf=0.0)
                fit_y_safe = np.clip(fit_y_safe, 0.0, max_hist_height * 1.5)
                ax.plot(fit_x, fit_y_safe, color=c, linewidth=2)
        
        if comp_run != "None" and comp_run != "-" and group_col == "None":
            try:
                if comp_run == "Latest (simulation_results)":
                    c_path = Path(settings.OUT_DIR) / "simulation_results.csv"
                else:
                    c_path = Path(settings.OUT_DIR) / "history" / comp_run

                c_df = pd.read_csv(c_path)
                if 'sim_error' in c_df.columns:
                    c_df['sim_error'] = c_df['sim_error'].fillna('None').astype(str)
                    c_df.loc[c_df['sim_error'].str.lower() == 'nan', 'sim_error'] = 'None'
                    c_valid = c_df[c_df['sim_error'] == 'None']
                else:
                    c_valid = c_df

                if param in c_valid.columns:
                    c_data = c_valid[param].dropna()
                    if not c_data.empty:
                        if min(c_data) < data_min: data_min = min(c_data)
                        if max(c_data) > data_max: data_max = max(c_data)
                        # Reference histogram overlay
                        ref_label = f"Ref: {comp_run.replace('.csv', '')}"
                        ref_counts, _, _ = ax.hist(
                            c_data, bins=b, density=True,
                            color='#e67e22', alpha=0.32,
                            edgecolor='#d35400', linewidth=0.8,
                            label=ref_label
                        )

                        # Reference fit overlay (same fit type as selected for current run)
                        if len(c_data) > 1 and dist_type != "None":
                            try:
                                x_ref = np.linspace(min(c_data), max(c_data), 120)
                                y_ref = None
                                fit_name = "Ref Fit"
                                if dist_type == "Gauss (Normal)":
                                    mu_ref, std_ref = stats.norm.fit(c_data)
                                    y_ref = stats.norm.pdf(x_ref, mu_ref, std_ref)
                                    fit_name = "Ref Gauss"
                                elif dist_type == "KDE (Smoothed)":
                                    kde_ref = stats.gaussian_kde(c_data)
                                    y_ref = kde_ref(x_ref)
                                    fit_name = "Ref KDE"
                                elif dist_type == "Uniform":
                                    loc_ref, scale_ref = stats.uniform.fit(c_data)
                                    y_ref = stats.uniform.pdf(x_ref, loc_ref, scale_ref)
                                    fit_name = "Ref Uniform"
                                elif dist_type == "Log-Normal":
                                    shape_ref, loc_ref, scale_ref = stats.lognorm.fit(c_data)
                                    y_ref = stats.lognorm.pdf(x_ref, shape_ref, loc_ref, scale_ref)
                                    fit_name = "Ref LogNorm"
                                elif dist_type == "Exponential":
                                    loc_ref, scale_ref = stats.expon.fit(c_data)
                                    y_ref = stats.expon.pdf(x_ref, loc_ref, scale_ref)
                                    fit_name = "Ref Exponential"
                                elif dist_type == "Chi-Squared":
                                    df_ref, loc_ref, scale_ref = stats.chi2.fit(c_data)
                                    y_ref = stats.chi2.pdf(x_ref, df_ref, loc=loc_ref, scale=scale_ref)
                                    fit_name = "Ref Chi2"

                                if y_ref is not None:
                                    max_ref_h = max(ref_counts) if len(ref_counts) > 0 else 1.0
                                    y_ref = np.nan_to_num(y_ref, nan=0.0, posinf=0.0, neginf=0.0)
                                    y_ref = np.clip(y_ref, 0.0, max_ref_h * 1.8)
                                    ax.plot(
                                        x_ref, y_ref,
                                        color='#f39c12', linewidth=2.0,
                                        linestyle='--', alpha=0.9,
                                        label=f"{fit_name}: {comp_run.replace('.csv', '')}"
                                    )
                            except Exception:
                                pass
            except Exception as e:
                log.warning("Could not overlay comparison run %r: %s", comp_run, e)

        spec_min, spec_max = _dl.spec_limits(current_stim, param)

        if spec_min is not None: ax.axvline(spec_min, color='#e74c3c', linestyle='dashed', linewidth=2, label=f'Min Spec ({spec_min:.4g})')
        if spec_max is not None: ax.axvline(spec_max, color='#e74c3c', linestyle='dashed', linewidth=2, label=f'Max Spec ({spec_max:.4g})')

        if do_zoom and data_min != float('inf') and data_max != float('-inf'):
            padding = (data_max - data_min) * 0.05
            ax.set_xlim(data_min - (padding or 0.1), data_max + (padding or 0.1))

        if len(ax.get_legend_handles_labels()[1]) > 0:
            leg = ax.legend(loc='best', facecolor=th["legend_bg"], edgecolor=th["legend_edge"])
            for txt in leg.get_texts():
                txt.set_color(th["legend_text"])

        # Callers that place their axes by hand (the PDF report lays out two
        # per page) must opt out: tight_layout would move them.
        if tight:
            fig.tight_layout()
        canvas.draw()

    @staticmethod
    def draw_adv_plot(fig, ax_dummy, canvas, df, current_stim, mode, x_col, y_col, target, bg_color="#2b2b2b", theme=None, plugin_param=None, group_col=None):
        """Draw one Analytics mode. *group_col* colours the scatter's points,
        the tornado's bars and a group-aware plugin's curves by that column's
        value (a swept input such as ``temp``); the other modes ignore it."""

        # Full frame in, scoped here per mode (see _adv_plot_columns) so one
        # broken testbench costs only its own curves.
        valid_df = _dl.plot_rows(
            df, current_stim,
            _adv_plot_columns(mode, x_col, y_col, target, plugin_param),
        )
        th = _resolve_theme(theme, bg_color=bg_color)
        fg = th["fg"]
        if ax_dummy is None or ax_dummy not in fig.axes:
            fig.clf()
            ax = fig.add_subplot(111)
        else:
            ax = ax_dummy
            # Remove stale colorbars, which survive ax.clear() and otherwise
            # accumulate when one axes is redrawn in another mode. Only
            # colorbars: the PDF summary page draws its fail pie into an axes
            # beside the measurement table, and removing every other axes
            # took the table with it.
            for extra_ax in list(fig.axes):
                if extra_ax is not ax and getattr(extra_ax, "_colorbar", None) is not None:
                    try:
                        fig.delaxes(extra_ax)
                    except Exception:
                        pass
            ax.clear()
        ax.set_facecolor(th["bg"])
        for spine in ax.spines.values():
            spine.set_edgecolor(th["spine"])
        ax.tick_params(colors=fg)
        sc_plot, scatter_df = None, None

        if mode == "Scatter Plot":
            if x_col not in valid_df.columns or y_col not in valid_df.columns: return None, None
            # effective_pass, not global_pass: global_pass ANDs every
            # testbench, so an unrelated broken one would paint every point red.
            pass_mask = _dl.scatter_pass_mask(valid_df)
            group = _dl.group_column(valid_df, group_col)
            if group:
                # Colour is the group value, so the verdict moves to the marker
                # shape: a failing point is a cross. Unlike the waveform
                # overlays, which drop pass/fail when grouped, a shmoo plot
                # without its verdict would lose what it is for.
                group_values = _dl.sort_group_values(valid_df[group].dropna().unique())
                group_color = {v: category_color(i, len(group_values))
                               for i, v in enumerate(group_values)}
                colors = [group_color.get(v, "gray") for v in valid_df[group]]
            else:
                colors = np.where(pass_mask, _PASS_COLOR, _FAIL_COLOR)

            sc_plot = ax.scatter(valid_df[x_col], valid_df[y_col], c=colors, alpha=0.7, edgecolors=fg, linewidths=0.5, picker=5)
            if group and not pass_mask.all():
                # One collection with a path per point rather than one scatter
                # per marker: the hover maps the artist's point index to a row
                # of scatter_df, which a second collection would break.
                sc_plot.set_paths([_marker_path("o") if ok else _marker_path("X")
                                   for ok in pass_mask])
            scatter_df = valid_df.copy()

            ax.set_xlabel(x_col, color=fg)
            ax.set_ylabel(y_col, color=fg)
            ax.set_title(f"Interactive Shmoo Plot: {y_col} vs {x_col}"
                         + (f"  grouped by {group}" if group else ""),
                         color=fg, pad=10)
            ax.grid(True, linestyle='--', alpha=0.3, color=th["grid"])
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)

            if group:
                legend_elements = [
                    Line2D([0], [0], marker='o', color='w', markerfacecolor=group_color[v],
                           label=f"{group}={v}", markersize=8)
                    for v in group_values
                ]
                if not pass_mask.all():
                    legend_elements.append(
                        Line2D([0], [0], marker='X', color='w', markerfacecolor='gray',
                               label='Fail', markersize=8))
            else:
                legend_elements = [Line2D([0], [0], marker='o', color='w', markerfacecolor=_PASS_COLOR, label='Pass', markersize=8),
                                   Line2D([0], [0], marker='o', color='w', markerfacecolor=_FAIL_COLOR, label='Fail', markersize=8)]
            leg = ax.legend(handles=legend_elements, facecolor=th["legend_bg"], edgecolor=th["legend_edge"])
            for t in leg.get_texts():
                t.set_color(th["legend_text"])

        elif mode == "Corner Yield Matrix":
            try:
                matrix = plot_data.corner_yield(valid_df, x_col, y_col)
            except plot_data.TooManyValues as exc:
                ax.text(0.5, 0.5, str(exc), color=fg, ha='center', va='center')
                canvas.draw()
                return None, None
            if matrix is None:
                return None, None
            pivot = matrix.table
            cax = ax.matshow(pivot, cmap='RdYlGn', vmin=0, vmax=1)
            cbar = fig.colorbar(cax, ax=ax, fraction=0.046, pad=0.04)
            cbar.ax.yaxis.set_tick_params(color=fg)
            cbar.outline.set_edgecolor(th["spine"])
            plt.setp(plt.getp(cbar.ax.axes, 'yticklabels'), color=fg)

            for i in range(len(pivot.index)):
                for j in range(len(pivot.columns)):
                    val = pivot.iloc[i, j]
                    if not pd.isna(val):
                        # Mid-range (yellow) cells need black text; saturated cells get fg
                        ax.text(j, i, f"{val*100:.0f}%", ha='center', va='center', color='black' if 0.3 < val < 0.7 else fg)

            ax.set_xticks(range(len(pivot.columns)))
            ax.set_yticks(range(len(pivot.index)))
            ax.set_xticklabels(pivot.columns, color=fg)
            ax.set_yticklabels(pivot.index, color=fg)
            ax.xaxis.set_ticks_position('bottom')
            ax.set_xlabel(x_col, color=fg)
            ax.set_ylabel(y_col, color=fg)
            ax.set_title(matrix.title, color=fg, pad=20)

        elif mode == "Correlation Heatmap":
            corr = plot_data.correlation(valid_df)
            if corr is None:
                ax.text(0.5, 0.5, "Not enough varying data for correlation map.", color=fg, ha='center', va='center', transform=ax.transAxes)
            else:
                active_cols = list(corr.columns)
                # Mask the self-correlation diagonal (always 1.0 → deep red);
                # grey reads as "not informative" instead of "strongly correlated".
                masked = np.ma.masked_where(np.eye(len(active_cols), dtype=bool), corr.values)
                cmap = copy.copy(plt.cm.coolwarm)
                cmap.set_bad('#7f7f7f')
                cax = ax.matshow(masked, cmap=cmap, vmin=-1, vmax=1)
                cbar = fig.colorbar(cax, ax=ax, fraction=0.046, pad=0.04)
                cbar.ax.yaxis.set_tick_params(color=fg)
                cbar.outline.set_edgecolor(th["spine"])
                plt.setp(plt.getp(cbar.ax.axes, 'yticklabels'), color=fg)
                fs = 9 if len(active_cols) <= 12 else 7
                ax.set_xticks(range(len(active_cols)))
                ax.set_yticks(range(len(active_cols)))
                # Bottom labels rotated 45° must anchor at their right end —
                # anchored left they extend under the matrix and get clipped.
                ax.set_xticklabels(active_cols, rotation=45, ha='right',
                                   rotation_mode='anchor', color=fg, fontsize=fs)
                ax.set_yticklabels(active_cols, color=fg, fontsize=fs)
                ax.xaxis.set_ticks_position('bottom')
                ax.set_title("Parameter Correlation Matrix", color=fg, pad=20)

        elif mode == "Sensitivity (Tornado)":
            bars = plot_data.tornado(valid_df, current_stim, target, group_col)
            if bars is None:
                ax.text(0.5, 0.5, "Select a target measurement first.", color=fg, ha='center', va='center')
            elif not bars.bars:
                ax.text(0.5, 0.5, "No varied parameters found.", color=fg, ha='center', va='center')
            else:
                labels = [p for p, _ in bars.bars]
                if bars.grouped:
                    # One bar per group value, side by side within the
                    # parameter's row, in the group's colour; the sign is the
                    # bar's direction, as ungrouped.
                    n = len(bars.groups)
                    height = 0.8 / n
                    for k, g in enumerate(bars.groups):
                        offs = np.arange(len(labels)) - 0.4 + height * (k + 0.5)
                        vals = [v[k] for _, v in bars.bars]
                        ax.barh(offs, np.nan_to_num(vals), height=height,
                                color=category_color(k, n), edgecolor='black',
                                linewidth=0.5, alpha=0.8, label=f"{bars.group}={g}")
                    ax.set_yticks(range(len(labels)))
                    ax.set_yticklabels(labels)
                    leg = ax.legend(facecolor=th["legend_bg"], edgecolor=th["legend_edge"],
                                    loc='best', fontsize=9)
                    for t in leg.get_texts():
                        t.set_color(th["legend_text"])
                else:
                    values = [v[0] for _, v in bars.bars]
                    colors = ['#2ecc71' if v >= 0 else '#e74c3c' for v in values]
                    ax.barh(labels, values, color=colors, edgecolor='black', linewidth=0.5, alpha=0.8)
                ax.axvline(0, color=th["grid"], linestyle='-', linewidth=1)
                ax.set_xlabel("Correlation Impact (Sensitivity)", color=fg)
                ax.set_ylabel("", color=fg)
                ax.set_title(f"Sensitivity Analysis for: {target}"
                             + (f"  grouped by {bars.group}" if bars.grouped else ""),
                             color=fg, pad=15)
                ax.tick_params(colors=fg)

        elif mode == "Fail Breakdown (Pie Chart)":
            breakdown = plot_data.fail_breakdown(valid_df, current_stim)
            if not breakdown.counts:
                color = {"neutral": fg, "error": '#e74c3c', "warn": '#f39c12',
                         "ok": '#2ecc71'}[breakdown.status]
                ax.text(0.5, 0.5, breakdown.message, color=color, ha='center', va='center', fontsize=14, weight='bold')
                ax.axis('off')
            else:
                labels, sizes = list(breakdown.counts.keys()), list(breakdown.counts.values())
                colors = plt.cm.Pastel1(np.linspace(0, 1, len(labels)))
                explode = [0.1 if s == max(sizes) else 0 for s in sizes]
                patches, texts, autotexts = ax.pie(
                    sizes, explode=explode, labels=labels, colors=colors,
                    autopct='%1.1f%%', startangle=140,
                    textprops={'color': fg, 'fontsize': 10},
                    wedgeprops={'edgecolor': th["spine"], 'linewidth': 1},
                )
                for autotext in autotexts:
                    # Pastel slices are light — keep autopct text black for legibility.
                    autotext.set_color('black')
                    autotext.set_weight('bold')
                ax.set_title("Fail Breakdown: Which constraints caused failures?", color=fg, pad=20)
                ax.axis('equal')

        # ── Plugin plot modes ─────────────────────────────────────────────────
        else:
            try:
                from chipify.plugin_loader import get_plot_plugins
                for cls in get_plot_plugins():
                    if cls.name == mode:
                        plugin = cls()
                        kwargs = {"theme": th}
                        # Only param-aware plugins get the measurement filter
                        # (None = "all measurements", the pre-selector layout).
                        if getattr(cls, "supports_param", False):
                            kwargs["param"] = plugin_param
                        # Group-aware plugins colour by a swept input.
                        if getattr(cls, "supports_group", False):
                            kwargs["group"] = _dl.group_column(valid_df, group_col) or None
                        try:
                            plugin.draw(fig, ax, valid_df, current_stim, **kwargs)
                        except TypeError:
                            # Older plugins without theme kwarg — fall back gracefully.
                            plugin.draw(fig, ax, valid_df, current_stim)
                        break
            except Exception as exc:
                ax.text(0.5, 0.5, f"Plugin error:\n{exc}",
                        ha="center", va="center", color="#e74c3c",
                        transform=ax.transAxes)

        if ax_dummy is None:
            fig.tight_layout()
        canvas.draw()
        return sc_plot, scatter_df

    # ── Waveform overlays ────────────────────────────────────────────────────
    # The drawers below keep their historical signatures (the report renderer,
    # the PDF and the tests call them), and draw through one OverlayPainter
    # from an OverlayData. The GUI loads that data on a worker thread and hands
    # it in with ``data=``; everyone else lets the drawer load it here.

    @staticmethod
    def draw_transient_plot(fig, canvas, tran_dir: str, run_ids: list,
                            signals: list, **kw) -> dict:
        """Overlay time-domain waveforms from per-run CSV files."""
        return draw_waveform("transient", fig, canvas, tran_dir, run_ids,
                             signals, **kw)

    @staticmethod
    def draw_dc_sweep(fig, canvas, dc_dir: str, run_ids: list,
                      signals: list, **kw) -> dict:
        """Overlay DC sweep curves from per-run CSV files.

        Expects CSVs with a ``sweep`` column as the X axis (the sweep
        parameter from the testbench's ``.dc`` statement).
        """
        return draw_waveform("dc", fig, canvas, dc_dir, run_ids, signals, **kw)

    @staticmethod
    def draw_noise_plot(fig, canvas, noise_dir: str, run_ids: list,
                        signals: list, **kw) -> dict:
        """Overlay the noise spectral densities of a ``.noise`` analysis.

        Reads the per-run CSVs ``NoiseAnalysis`` writes from ``noise_signals``
        (frequency plus one column per signal, in V/√Hz whichever engine ran)
        and draws them log-log, the usual form of a noise spectrum: a 1/f
        corner and a white floor are straight lines there.
        """
        return draw_waveform("noise", fig, canvas, noise_dir, run_ids,
                             signals, **kw)

    @staticmethod
    def draw_spectrum_plot(fig, canvas, tran_dir: str, run_ids: list,
                           signals: list, **kw) -> dict:
        """Overlay the amplitude spectra (dB) of the transient waveforms.

        Reads the same per-run transient CSVs as ``draw_transient_plot``,
        including ``transient_equations`` results, and takes each curve's FFT
        through :func:`chipify.spectrum.amplitude_spectrum` — the only FFT in
        chipify. *window* is a name from ``spectrum.WINDOWS`` (default Hann);
        an unknown one raises ValueError before anything is drawn.

        The frequency axis is logarithmic, as on the Bode plot: a transient is
        sampled far above the signal's own frequencies, and on a linear axis up
        to Nyquist the fundamental and its harmonics shared the leftmost few
        percent of the plot. A log axis has no 0 Hz, so the DC bin is left out
        and the mean removed (``remove_dc``): the window would otherwise smear
        the bias point over the lowest bins drawn.
        """
        return draw_waveform("spectrum", fig, canvas, tran_dir, run_ids,
                             signals, **kw)

    @staticmethod
    def draw_bode_plot(fig, canvas, ac_dir: str, run_ids: list,
                       signals: list, **kw) -> dict:
        """Stacked Bode plot — magnitude (dB) above, phase (deg) below.

        Each *signal* refers to the base name as declared in ``ac_signals``;
        the underlying CSV is expected to contain ``<sig>_mag`` (linear) and
        ``<sig>_phase`` (degrees) columns produced by ``ACAnalysis``.
        """
        return draw_waveform("ac", fig, canvas, ac_dir, run_ids, signals, **kw)


#: Per view: x label, title prefix, y label, and the messages for "nothing
#: selected" and "no files for the selected runs".
_OVERLAY_TEXT: dict[str, dict[str, str]] = {
    "transient": {
        "x": "Time", "title": "Transient Overlay", "y": "Signal Value",
        "stacked": "Transient",
        "empty": ("No transient data.\nRun a simulation with "
                  "transient_signals defined,\n"
                  "then select signals and click Refresh."),
        "no_files": ("No transient CSV files found for the selected runs.\n"
                     "The simulation may not have used transient_signals, "
                     "or the files have been removed."),
    },
    "dc": {
        "x": "Sweep", "title": "DC Sweep Overlay", "y": "Signal Value",
        "stacked": "DC Sweep",
        "empty": ("No DC sweep data.\nRun a simulation with "
                  "dc_signals defined,\n"
                  "then select signals and click Refresh."),
        "no_files": ("No DC sweep CSV files found for the selected runs.\n"
                     "The simulation may not have used dc_signals, "
                     "or the files have been removed."),
    },
    "noise": {
        "x": "Frequency (Hz)", "title": "Noise Spectrum",
        "y": "Noise density (V/√Hz)",
        "empty": ("No noise data.\nRun a simulation with "
                  "noise_signals defined,\n"
                  "then select signals and click Refresh."),
        "no_files": ("No noise CSV files found for the selected runs.\n"
                     "The simulation may not have used noise_signals, "
                     "or the files have been removed."),
    },
    "spectrum": {
        "x": "Frequency (Hz)", "title": "Spectrum", "y": "Amplitude (dB)",
        "empty": ("No transient data.\nThe spectrum is computed from "
                  "transient_signals: run a simulation with them defined,\n"
                  "then select signals and click Refresh."),
        "no_files": ("No transient CSV files found for the selected runs.\n"
                     "The simulation may not have used transient_signals, "
                     "or the files have been removed."),
    },
    "ac": {
        "x": "Frequency (Hz)", "title": "Bode Plot", "y": "Magnitude (dB)",
        "empty": ("No AC data.\nRun a simulation with ac_signals defined,\n"
                  "then select signals and click Refresh.\n\n"
                  "If you did and still see nothing, check out/chipify.log for a\n"
                  "'... analysis produced no data' warning (the testbench's .ac\n"
                  "may not be producing data to capture)."),
        "no_files": ("No AC CSV files found for the selected runs.\n"
                     "The AC analysis may have produced no data — check "
                     "out/chipify.log for a\n'... analysis produced no data' warning, "
                     "or the files have been removed."),
    },
}


def overlay_message(view: str, data, adir: str = "", run_ids=(), signals=()) -> str:
    """Why an overlay has nothing to draw, or ``""`` when it has curves.

    *adir*, *run_ids* and *signals* are the request; *data* the loaded
    :class:`~chipify.overlay_data.OverlayData` (None when nothing was loaded).
    """
    text = _OVERLAY_TEXT[view]
    if not adir or not run_ids or not signals or data is None:
        return text["empty"]
    if not data.files:
        return text["no_files"]
    if data.curves:
        return ""
    if view == "ac":
        return "AC CSVs found but no '<sig>_mag' / '<sig>_phase' columns matched."
    if data.first_error:
        return f"Could not read any waveform data.\n({data.first_error})"
    if data.transform_error:
        return f"Could not draw any curve.\n({data.transform_error})"
    return "Waveform files exist but contain no matching signal columns."


def draw_overlay_message(fig, canvas, view: str, message: str, theme=None,
                         bg_color: str = "#1a1a1a") -> None:
    """Replace the figure with *message*, as every overlay drew its empty state."""
    th = _resolve_theme(theme, bg_color=bg_color)
    fig.clf()
    fig.patch.set_facecolor(th["bg"])
    ax = fig.add_subplot(111)
    ax.set_facecolor(th["bg"])
    wrap = message == _OVERLAY_TEXT[view]["no_files"]
    ax.text(0.5, 0.5, message, ha="center", va="center", color="gray",
            transform=ax.transAxes, fontsize=11, wrap=wrap)
    ax.axis("off")
    canvas.draw()


#: Most curves an overlay places its legend for with ``loc="best"``.
_BEST_LEGEND_MAX_CURVES = 200


class OverlayPainter:
    """Draws one :class:`~chipify.overlay_data.OverlayData` onto a figure.

    Three steps, so the GUI can spread a large overlay over several event-loop
    turns (``gui_qt/services/overlay_draw``) while reports draw it in one go
    (:func:`draw_waveform`): :meth:`setup` builds the axes, titles and labels,
    :meth:`add` creates the next curves, :meth:`finish` adds the legend.
    Artists and their order are the same either way.
    """

    def __init__(self, fig, data, *, theme=None, bg_color: str = "#1a1a1a",
                 pass_map: dict | None = None, group_map: dict | None = None,
                 group_label: str = "") -> None:
        self.fig = fig
        self.data = data
        self.th = _resolve_theme(theme, bg_color=bg_color)
        styling = {"group_map": group_map, "group_label": group_label,
                   "pass_map": pass_map}
        self.style = _OverlayStyle(data.signals, data.run_ids, **styling)
        #: Per pane, for a stacked plot.
        self.lane_styles = _OverlayStyle.for_lanes(data, **styling)
        self.line_map: dict = {}
        #: For the hover of a stacked plot's digital signals:
        #: ``{line: x -> value text}`` and ``{axes: (x, y) -> hit}``.
        self.value_text: dict = {}
        self.pick: dict = {}
        #: Drawn above the curves by :meth:`finish`.
        self.on_top: list = []
        self._boxes: dict[int, tuple] = {}
        self.axes: dict[str, object] = {}
        self._next = 0
        self._rasterized = data.n_curves > 200

    @property
    def done(self) -> bool:
        return self._next >= len(self.data.curves)

    @property
    def remaining(self) -> int:
        return len(self.data.curves) - self._next

    def setup(self, *, fixed_limits: bool = False) -> None:
        """Clear the figure and build the axes, without curves or legend.

        *fixed_limits* sets the data limits from the loaded data, so the axes
        already have the extent the curves will give them: what lets the GUI
        draw them in batches onto a finished background.
        """
        if self.data.stacked:
            self._setup_stacked()
            return
        th, data = self.th, self.data
        fg = th["fg"]
        spec = data.spec
        text = _OVERLAY_TEXT[data.view]
        self.fig.clf()
        self.fig.patch.set_facecolor(th["bg"])
        if data.view == "ac":
            ax_mag, ax_phase = self.fig.subplots(2, 1, sharex=True)
            self.axes = {"mag": ax_mag, "phase": ax_phase}
            for ax in (ax_mag, ax_phase):
                ax.set_facecolor(th["bg"])
                ax.tick_params(colors=fg)
                for spine in ax.spines.values():
                    spine.set_edgecolor(th["spine"])
                ax.grid(True, which="both", linestyle="--", alpha=0.2, color=th["grid"])
                ax.set_xscale("log")
            ax_mag.set_ylabel("Magnitude (dB)", color=fg)
            ax_phase.set_ylabel("Phase (°)", color=fg)
            ax_phase.set_xlabel("Frequency (Hz)", color=fg)
            title_ax = ax_mag
            title = f"{text['title']} — {data.n_runs} run(s) × {len(data.signals)} signal(s)"
        else:
            ax = self.fig.add_subplot(111)
            ax.set_facecolor(th["bg"])
            self.axes = {"": ax}
            x_label = text["x"]
            if data.x_unit:
                x_label = f"{x_label} ({data.x_unit})"
            ax.set_xlabel(x_label, color=fg)
            ax.set_ylabel(text["y"], color=fg)
            if spec.x_log:
                ax.set_xscale("log")
            if spec.y_log:
                ax.set_yscale("log")
            ax.tick_params(colors=fg)
            for spine in ax.spines.values():
                spine.set_edgecolor(th["spine"])
            ax.grid(True, linestyle="--", alpha=0.2, color=th["grid"])
            title_ax = ax
            prefix = text["title"]
            if data.view == "spectrum":
                from chipify import spectrum
                prefix = f"Spectrum ({spectrum.WINDOW_LABELS[data.window]} window)"
            title = f"{prefix} — {data.n_runs} run(s) × {len(data.signals)} signal(s)"
        title += (f"  grouped by {self.style.group_label}" if self.style.grouped else "")
        title += (f"  [α={data.alpha:.2f}]" if data.n_curves > 50 else "")
        title_ax.set_title(title, color=fg, pad=10)

        if fixed_limits:
            for pane, ax in self.axes.items():
                lim = data.limits.get(pane)
                if lim is not None:
                    ax.update_datalim([(lim[0], lim[2]), (lim[1], lim[3])])
                    ax.autoscale_view()

    def _setup_stacked(self) -> None:
        """One axes per lane over a shared x axis.

        Only the lowest lane has x ticks and one axes behind all of them draws
        the grid: with both in every lane, 17 lanes took 0.8 s per redraw.
        """
        th, data = self.th, self.data
        fg, lanes = th["fg"], data.lanes
        self.fig.clf()
        self.fig.patch.set_facecolor(th["bg"])
        # No hspace here: tight_layout skips a grid with spacing of its own.
        grid = self.fig.add_gridspec(len(lanes), 1,
                                     height_ratios=[ln.height for ln in lanes])
        back = self.fig.add_subplot(grid[:, 0])
        back.set_facecolor(th["bg"])
        back.set_navigate(False)
        back.set_zorder(-1)
        back.tick_params(left=False, labelleft=False, bottom=False, labelbottom=False)
        for spine in back.spines.values():
            spine.set_visible(False)
        back.grid(True, axis="x", linestyle="--", alpha=0.2, color=th["grid"])
        few = len(lanes) <= 6
        self.axes = {}
        for i, lane in enumerate(lanes):
            ax = self.fig.add_subplot(grid[i, 0], sharex=back)
            self.axes[lane.pane] = ax
            ax.set_facecolor("none")
            for spine in ax.spines.values():
                spine.set_edgecolor(th["spine"])
            if i < len(lanes) - 1:
                ax.xaxis.set_visible(False)
            else:
                ax.tick_params(axis="x", bottom=True, labelbottom=True, colors=fg)
                label = _OVERLAY_TEXT[data.view]["x"]
                ax.set_xlabel(f"{label} ({data.x_unit})" if data.x_unit else label,
                              color=fg)
            ax.tick_params(axis="y", colors=fg, labelsize=8)
            _x0, _x1, lo, hi = data.limits.get(lane.pane, (0.0, 1.0, 0.0, 1.0))
            if lane.kind == "digital":
                n = len(lane.rows)
                ax.set_ylim(0, n)
                ax.yaxis.set_major_locator(FixedLocator([n - k - 0.5 for k in range(n)]))
                ax.set_yticklabels(lane.rows)
                ax.tick_params(axis="y", length=0, labelsize=9)
                continue
            pad = 0.08 * (hi - lo) or 0.1 * abs(hi) or 1.0
            ax.set_ylim(lo - pad, hi + pad)
            ax.set_ylabel(lane.label, color=fg, rotation=0, ha="right", va="center",
                          fontsize=9)
            ax.yaxis.set_major_locator(MaxNLocator(4 if few else 2,
                                                   integer=lane.kind == "value"))
            if lane.kind == "value":
                ax.yaxis.set_major_formatter(FuncFormatter(
                    lambda v, _pos, ln=lane: _buses.format_value(
                        int(v) % (1 << ln.bits), ln.bits, ln.format, prefix=True)
                    if data.limits[ln.pane][2] <= v <= data.limits[ln.pane][3] else ""))
        extents = list(data.limits.values())
        if extents:
            x0, x1 = min(e[0] for e in extents), max(e[1] for e in extents)
            back.set_xlim((x0, x1) if x1 > x0 else (x0 - 0.5, x1 + 0.5))
        style = next(iter(self.lane_styles.values()))
        title = f"{_OVERLAY_TEXT[data.view]['stacked']} — {data.n_runs} run(s)"
        if style.grouped:
            title += f"  grouped by {style.group_label}"
        elif data.n_runs > 1:
            title += "  (color = run index)"
        self.axes[lanes[0].pane].set_title(title, color=fg, pad=10)

    def layout(self) -> None:
        """Fit the axes into the figure."""
        self.fig.tight_layout()
        if self.data.stacked:
            # tight_layout spaces the lanes for x labels they do not have.
            self.fig.subplots_adjust(hspace=0.12)

    def _digital_hit(self, x: float, y: float):
        """The value box under (x, y) as the hover's hit, else None: a box is
        pointed at by its inside, not by its outline."""
        box = self._boxes.get(int(np.floor(y)))
        if box is None:
            return None
        line, run_id, signal, x0, x1 = box
        if not x0 <= x <= x1:
            return None
        return line, (run_id, signal), x, np.floor(y) + 0.5, x

    def add(self, count: int | None = None) -> list:
        """Create the next *count* curves (all that are left by default)."""
        data, style = self.data, self.style
        end = len(data.curves) if count is None else min(len(data.curves),
                                                         self._next + count)
        lines = []
        scale = data.x_scale
        for curve in data.curves[self._next:end]:
            ax = self.axes[curve.pane]
            x = curve.x * scale if scale != 1.0 else curve.x
            if data.stacked:
                lines.append(self._add_to_lane(ax, x, curve))
                continue
            (line,) = ax.plot(x, curve.y, color=style.color(curve.run_id, curve.signal),
                              linestyle=style.linestyle(curve.signal),
                              alpha=data.alpha, linewidth=0.8,
                              rasterized=self._rasterized)
            # No `picker`: nothing handles pick events, yet matplotlib ran
            # contains() on every picker curve per click (238 ms at 500).
            label = (curve.signal if not curve.pane
                     else f"{curve.signal} ({curve.pane})")
            self.line_map[line] = (curve.run_id, label)
            lines.append(line)
        self._next = end
        return lines

    def _add_to_lane(self, ax, x, curve):
        """Draw *curve* in its lane of a stacked plot."""
        data, style = self.data, self.lane_styles[curve.pane]
        boxed = curve.pane == "digital" and curve.signal in data.formats
        many = len(data.files) * (len(style.signals) if style.bits else 1)
        (line,) = ax.plot(
            x, curve.y, color=style.resolve(style.lane_color_key(curve.run_id, curve.signal)),
            alpha=1.0 if boxed or many <= 50 else max(0.05, 50.0 / many),
            linewidth=0.8, rasterized=self._rasterized, scalex=False, scaley=False)
        self.line_map[line] = (curve.run_id, curve.signal)
        if curve.decoded is not None:
            self.value_text[line] = (
                lambda at, c=curve: data.value_text(c, at / data.x_scale))
        if boxed:
            self._boxes[int(np.floor((curve.y.min() + curve.y.max()) / 2))] = (
                line, curve.run_id, curve.signal, float(x.min()), float(x.max()))
            self.pick[ax] = self._digital_hit
        return line

    def legend_axes(self):
        """The axes that carries the legend (the magnitude pane of a Bode)."""
        return self.axes["mag" if "mag" in self.axes else ""]

    def finish(self):
        """Add the legend; returns it (None when a stacked plot needs none).

        ``loc="best"`` tests every vertex of every curve against each
        candidate place, on every draw: 0.7 s at 1800 curves, a freeze of its
        own after the batched draw and again on each resize. Above the curve
        count where the overlay is rasterised anyway it takes the upper right.
        """
        th = self.th
        if self.data.stacked:
            return self._finish_stacked()
        many = self.data.n_curves > _BEST_LEGEND_MAX_CURVES
        return self.legend_axes().legend(
            handles=self.style.legend_handles(),
            loc="upper right" if many else "best",
            facecolor=th["legend_bg"], edgecolor=th["legend_edge"],
            labelcolor=th["legend_text"], fontsize=9)


    def _finish_stacked(self):
        """Value texts, the ends of every bus's colour scale and, on the first
        lane, what the colours of all lanes mean."""
        th, legend = self.th, None
        for i, lane in enumerate(self.data.lanes):
            ax, style = self.axes[lane.pane], self.lane_styles[lane.pane]
            roles = (("group", "fail") if i == 0 else ()) + ("bit",)
            handles = style.legend_handles(roles)
            if handles:
                legend = ax.legend(
                    handles=handles, loc="upper right", ncols=len(handles),
                    facecolor=th["legend_bg"], edgecolor=th["legend_edge"],
                    labelcolor=th["legend_text"], fontsize=8, borderpad=0.3,
                    handlelength=1.2, columnspacing=1.0)
                self.on_top.append(legend)
            if lane.kind == "digital":
                self.on_top.append(_ValueTexts(
                    ax, self.data.texts, self.data.x_scale, th["fg"]))
        return legend


def draw_waveform(view: str, fig, canvas, adir: str, run_ids: list,
                  signals: list, *, data=None, pass_map: dict | None = None,
                  bg_color: str = "#1a1a1a", equations: list | None = None,
                  theme=None, group_map: dict | None = None,
                  group_label: str = "", window: str = "") -> dict:
    """Draw one waveform *view* in a single pass; returns the hover's ``line_map``.

    *data* is an :class:`~chipify.overlay_data.OverlayData` already loaded for
    this selection (the GUI's worker thread); without it the CSVs are read
    here. *group_map* (``run_id -> value``) plus *group_label* colour the curves
    by a swept input parameter instead of by run index — see _OverlayStyle.
    """
    from chipify import overlay_data

    if view == "spectrum":
        from chipify import spectrum
        window = spectrum.check_window(window or spectrum.DEFAULT_WINDOW)
    if data is None and adir and run_ids and signals:
        data = overlay_data.load_overlay(view, adir, run_ids, signals,
                                         equations=equations, window=window)
    message = overlay_message(view, data, adir if data is None else "-",
                              run_ids if data is None else ["-"],
                              signals if data is None else data.signals)
    if message:
        draw_overlay_message(fig, canvas, view, message, theme, bg_color)
        return {}
    painter = OverlayPainter(fig, data, theme=theme, bg_color=bg_color,
                             pass_map=pass_map, group_map=group_map,
                             group_label=group_label)
    painter.setup()
    painter.add()
    painter.finish()
    painter.layout()
    canvas.draw()
    return painter.line_map


#: Waveform view -> overlay plotter. A view is what is drawn; the analysis kind
#: whose CSVs it reads is ``transient_loader.VIEW_KINDS[view]``. The one table
#: behind the Plots tab, the dashboard cell and the report renderer, which each
#: carried a copy of it before the spectrum became a fourth view.
WAVEFORM_DRAWERS = {
    "transient": PlotManager.draw_transient_plot,
    "dc": PlotManager.draw_dc_sweep,
    "ac": PlotManager.draw_bode_plot,
    "noise": PlotManager.draw_noise_plot,
    "spectrum": PlotManager.draw_spectrum_plot,
}
