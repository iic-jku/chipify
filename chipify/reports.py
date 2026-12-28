# Copyright (c) 2026 Santiago Hofwimmer
"""
reports.py – Vocabulary for the datasheet's ``reports:`` block.

Owns the plot-type registry and the typed specs; ``schema.py`` validates raw
YAML into these, and ``report_service.py`` renders them. Same split as
``analyses.py``: the classes live here, the validation lives in the schema.

Adding a plot type is one :data:`PLOT_TYPES` entry — the validator, the
renderer and the tests all read that registry, so a new type cannot be half
wired up.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: Format name for the pgfplots/LaTeX exporters, which are not image savers and
#: so do not come from the ``ExporterPlugin`` registry.
LATEX_FORMAT = "latex"


@dataclass(frozen=True)
class PlotType:
    """One renderable plot kind declared in a ``reports:`` block."""

    #: ``type:`` value in the YAML.
    name: str
    #: Option keys that must be present.
    required: tuple[str, ...] = ()
    #: Option keys that may be present.
    optional: tuple[str, ...] = ()
    #: ``PlotManager.draw_adv_plot`` mode this maps to (advanced plots only).
    adv_mode: str = ""
    #: Analysis kind for waveform overlays ("transient" / "dc" / "ac" / "noise").
    kind: str = ""
    #: Waveform view drawn from that kind's CSVs, when it is not the kind
    #: itself (``plot_manager.WAVEFORM_DRAWERS``): ``spectrum`` reads transient.
    view: str = ""
    #: True when ``export_latex`` has a pgfplots generator for this type.
    supports_latex: bool = False
    #: Option key -> how the Reports dialog edits it, where the type needs
    #: other choices than the key usually has: the yield matrix's ``x``/``y``
    #: are swept inputs, not any column.
    option_kinds: dict[str, str] = field(default_factory=dict)

    @property
    def is_waveform(self) -> bool:
        return bool(self.kind)

    @property
    def waveform_view(self) -> str:
        return self.view or self.kind


#: Every plot type a ``reports:`` block may declare.
#:
#: Every type has a pgfplots generator (``export_latex``); a test keeps
#: ``supports_latex`` in step with ``export_latex.adv_latex_available`` and
#: ``OVERLAY_LATEX_EXPORTS``. A type without one would warn on ``latex``
#: rather than fail, so the plot's other formats are still written.
PLOT_TYPES: dict[str, PlotType] = {
    "scatter": PlotType(
        "scatter", required=("x", "y"), optional=("group",),
        adv_mode="Scatter Plot", supports_latex=True,
    ),
    "corner_yield": PlotType(
        "corner_yield", required=("x", "y"), adv_mode="Corner Yield Matrix",
        supports_latex=True, option_kinds={"x": "axis_sweep", "y": "axis_sweep"},
    ),
    "correlation": PlotType(
        "correlation", adv_mode="Correlation Heatmap", supports_latex=True,
    ),
    "tornado": PlotType(
        "tornado", required=("target",), optional=("group",),
        adv_mode="Sensitivity (Tornado)", supports_latex=True,
    ),
    "fail_breakdown": PlotType(
        "fail_breakdown", adv_mode="Fail Breakdown (Pie Chart)",
        supports_latex=True,
    ),
    # The built-in distribution plot plugins (plot_plugins/distribution_plots).
    # Without `param` they draw every measurement as a panel grid, as the
    # Analytics tab's "All measurements" box does.
    "qq": PlotType(
        "qq", optional=("param", "group"), adv_mode="QQ Plot (Normality)",
        supports_latex=True,
    ),
    "ecdf": PlotType(
        "ecdf", optional=("param", "group"), adv_mode="ECDF + Spec Limits",
        supports_latex=True,
    ),
    "yield_vs_spec": PlotType(
        "yield_vs_spec", optional=("param", "group"),
        adv_mode="Yield vs Spec Curve", supports_latex=True,
    ),
    "histogram": PlotType(
        "histogram", required=("param",),
        optional=("group", "fit", "bins", "zoom"),
        supports_latex=True,
    ),
    "transient": PlotType(
        "transient", optional=("signals", "group", "runs", "layout"),
        kind="transient", supports_latex=True,
    ),
    "dc": PlotType(
        "dc", optional=("signals", "group", "runs", "layout"),
        kind="dc", supports_latex=True,
    ),
    "bode": PlotType(
        "bode", optional=("signals", "group", "runs"),
        kind="ac", supports_latex=True,
    ),
    # The captured .noise analysis (noise_signals), log-log in V/√Hz.
    "noise": PlotType(
        "noise", optional=("signals", "group", "runs"),
        kind="noise", supports_latex=True,
    ),
    # FFT of the transient waveforms (chipify.spectrum); its TeX holds the
    # spectra the figure draws, not the captured time-domain data.
    "spectrum": PlotType(
        "spectrum", optional=("signals", "group", "runs", "window"),
        kind="transient", view="spectrum", supports_latex=True,
    ),
}

#: Keys every plot entry accepts regardless of type.
COMMON_KEYS = ("type", "name", "formats")


@dataclass
class PlotSpec:
    """One figure to render, as declared in the datasheet."""

    type: str
    #: Filename stem; derived from the type and its options when not given.
    name: str = ""
    #: Output formats for this plot; empty means "use the block default".
    formats: list[str] = field(default_factory=list)
    #: Type-specific options (``x``/``y``/``param``/``signals``/…).
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def plot_type(self) -> PlotType:
        return PLOT_TYPES[self.type]

    def resolved_formats(self, defaults: list[str]) -> list[str]:
        return list(self.formats) if self.formats else list(defaults)


#: Default histogram settings for a report figure.
#:
#: ``zoom`` is on because a report histogram is fitted to its data: when the
#: spec limits sit far outside the spread — a ±10 mV spec on a 60 µV
#: distribution — an unzoomed view collapses every bar into a sliver. The PDF
#: report has always done this; applying it to every format is what makes a
#: measurement look the same whichever way it is exported.
HISTOGRAM_DEFAULTS: dict[str, Any] = {
    "fit": "Gauss (Normal)",
    "group": "None",
    "bins": "Auto",
    "zoom": True,
}


def histogram_options(spec: "PlotSpec | None") -> dict[str, Any]:
    """Effective ``fit`` / ``group`` / ``bins`` / ``zoom`` for a histogram.

    The single place these defaults live, so the standalone figure and the PDF
    page cannot render the same measurement differently.
    """
    opts = dict(HISTOGRAM_DEFAULTS)
    for key in opts:
        value = (spec.options.get(key) if spec is not None else None)
        if value is not None and value != "":
            opts[key] = value
    opts["group"] = str(opts["group"] or "None")
    opts["zoom"] = bool(opts["zoom"])
    return opts


def histogram_spec_for(stim: Any, param: str) -> PlotSpec | None:
    """The datasheet's histogram spec for *param*, when it declares one.

    Lets the PDF report render a measurement exactly as the standalone figure
    does — same grouping, bins, fit and zoom — instead of ignoring the block.
    """
    cfg = getattr(stim, "reports", None)
    plots: list[PlotSpec] = getattr(cfg, "plots", None) or []
    for spec in plots:
        if spec.type == "histogram" and str(spec.options.get("param", "")) == param:
            return spec
    return None


@dataclass
class ReportsConfig:
    """The datasheet's whole ``reports:`` block."""

    #: Default output formats applied to plots that don't override them.
    formats: list[str] = field(default_factory=list)
    pdf: bool = False
    markdown: bool = False
    plots: list[PlotSpec] = field(default_factory=list)
    #: Configured plots per PDF page: 1 (full band) or 2 (stacked, each at
    #: reduced height). Only shapes the PDF; image exports are unaffected.
    plots_per_page: int = 1

    def __bool__(self) -> bool:
        """True when the block asks for anything at all."""
        return bool(self.plots or self.pdf or self.markdown)
