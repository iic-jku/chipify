# Plan: plot gaps, non-blocking plot loading, no 500-run cap

Against `f5eadbf`.

## Goals

1. Every plot supplies PNG, SVG and LaTeX export, behaves the same in the main
   window and the Multi-Plot Dashboard, and groups by a swept parameter where
   that makes sense.
2. Loading a waveform plot is fast and never freezes the GUI.
3. No cap on the number of overlaid runs: "First N" with N > 500 draws N runs.

## Findings (measured on a Windows development machine)

- `transient_loader.select_run_ids` truncated every selection to `RUN_CAP = 500`
  (`transient_loader.py:96, :146`), including a report's `runs:`.
- `_draw_xy_overlay` / `draw_bode_plot` read the CSVs with `pd.read_csv`, one
  per file, inside the draw on the GUI thread. A real 900-run folder (291 rows
  each) parses in 0.75 s with `read_csv`, 0.20 s with `np.loadtxt`; 5000-sample
  files cost 6.5 ms each.
- Drawing: about 0.3 ms per curve to create the artists and 0.25 ms per curve to
  render (291 samples). Merging curves into one NaN-separated path or a
  LineCollection does not render faster; decimation saves under half.
- One parsing thread keeps the GUI thread responsive (largest gap 4 ms); two
  threads are 1.3x faster, four are slower (GIL).
- Every view redraws on `data_changed` even when hidden; the Plots tab re-reads
  every CSV. The dashboard redraws every cell on every live chunk.
- The waveform CSV loading existed four times (`plot_manager` twice,
  `export_latex._build_xy_table`, `transient_loader.load_analysis_df`).

## Part A: loading

- **A1** `chipify/overlay_data.py` (headless): `read_waveform_csv` (an
  `np.loadtxt` fast path, pandas fallback for empty cells, quoted headers or
  anything else unusual), a byte-bounded LRU `WaveformCache` keyed by
  `(path, mtime_ns, size)`, and `load_overlay(view, ...) -> OverlayData`
  holding the curves after equations and transforms (spectrum FFT, Bode dB and
  continuous phase), the time autoscale and the data limits.
- **A2** The overlay drawers take an optional `data=`; without it they load
  synchronously (reports, PDF, CLI). The TeX overlay generators build their
  table from the same `OverlayData`.
- **A3** `gui_qt/services/overlay_loader.py`: one process-wide single-thread
  pool, a generation counter per surface (stale results dropped), cancel
  between files, progress. The Plots tab and dashboard cells load through it;
  a change of grouping only restyles.
- **A4** Time-boxed incremental drawing: axes, legend and layout drawn once,
  then curves added in ~50 ms batches with `draw_artist` + `blit`; legend and
  spines drawn on top at the end; the curve hover adopts the finished buffer as
  its blit background instead of a full `canvas.draw()`.
- **A5** Hidden tabs and a hidden dashboard mark themselves stale and redraw on
  show. Dashboard live updates are throttled; waveform cells ignore live chunks
  like the Plots tab.
- **A6** `RUN_CAP` removed.

## Part B: plot gaps

- **B1** One registry for TeX availability and grouping, read by the Analytics
  tab, the dashboard, the Plots tab and the report renderer.
- **B2** Ungrouped overlay TeX draws failing runs red; spectrum TeX; spectrum
  window selector in the dashboard cell.
- **B3** Histogram TeX draws the spec limits; one `spec_limits` helper.
- **B4** Headless `chipify/plot_data.py` for the yield matrix, correlation,
  tornado and fail-breakdown data; pgfplots matrix TeX for the yield matrix and
  correlation heatmap; the Reports dialog offers swept inputs only for a
  `corner_yield` plot's `x` / `y`.
- **B5** Tornado: grouping as grouped bars, and TeX.
- **B6** Fail breakdown TeX as a plain TikZ pie.
- **B7** QQ, ECDF and Yield-vs-Spec: grouping, TeX (`groupplots`), report types
  `qq`, `ecdf`, `yield_vs_spec`; plot plugin API gains `supports_group`,
  `supports_latex` and `export_latex`.

## Verification

Unit and GUI tests (offscreen) for each step, pixel comparison against
`f5eadbf` for refactored plots, pdflatex compiles of every new TeX output, an
event-loop probe while large overlays load (no gap over 100 ms), the full
suite, the CI mypy set, Linux, and real simulators in IIC-OSIC-TOOLS.

## Out of scope

Faster pan/zoom after loading (matplotlib re-renders every curve), the other
spectrum follow-ups, TeX for third-party plot plugins that do not implement the
new hook.
