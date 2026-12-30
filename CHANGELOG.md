# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Schematic tab** (GitHub issue #2): the testbenches of the selected
  datasheet as xschem draws them, in xschem's dark or light colours to match
  the theme, zoomable (wheel, drag, *Fit*). A tree beside the picture lists
  every schematic below the testbench, taken from the netlist's `sch_path`
  lines, and shows each one when selected, with its SPICE path (`x1.x3`).
  A schematic no instance uses, for example because an extracted netlist
  replaces it, is listed as *not simulated*. Instances whose symbol xschem
  cannot find are named above the picture, with their schematic.
  *Open in xschem* opens the shown schematic in xschem from the project root,
  so symbols resolve as in a run; back in chipify, the tab redraws edited
  schematics by itself and keeps the selected one and the zoom. xschem runs
  only when the tab is shown, on a worker thread; an imported netlist
  (`source: netlist`), a missing xschem or a PySide6 without QtSvg gets a
  message instead of a picture.
- **Click a net in the Schematic tab to capture and plot it.** Pointing at a
  wire, pin or label highlights the whole net and shows its name in the
  simulation (`v(x1.tail)`); a click selects it, also on the other sheets.
  *Capture* adds it to the testbench's captured signals and *Stop capturing*
  removes it; the next run records it. A net the loaded run recorded is
  plotted in a panel below the schematic, over the selected runs, grouped and
  exported as in the Plots tab; Ctrl+click compares several nets. The names
  come from xschem's connectivity, so unnamed nets, ports, buses and array
  instances work too. Nets of schematics that are not simulated cannot be
  picked.
- **Buses in the waveform plots.** Signals whose names differ only in
  consecutive numbers (`out3` … `out0`, `d[7]` … `d[0]`, `d<1>`, `d<0>`) are
  one entry of the signal list, `out[3:0]`, which opens to its bits. The new
  *Layout: Stacked* of the Plots tab, the dashboard and the Schematic tab's
  panel draws transient and DC sweep plots with one lane per analog signal or
  bus over a shared axis, and digital buses as rows of boxes with their value
  (hex, unsigned, signed or binary) below them. With more than eight runs a
  digital bus becomes a lane with its value as a staircase per run. The format
  is chosen from the waveforms: a bus between its levels for much of the time,
  or the outputs of a comparator bank, is drawn as waveforms in one lane. A
  right-click on a signal changes the format, the threshold and the bit order;
  the choice is saved in the datasheet's new `buses:` block. Reports take
  `layout: stacked` and bus names in `signals:`; PNG, SVG and TeX export
  include the lanes and values. *Overlay* stays the default.
- **A whole bus in the Schematic tab**: a click on a bus also offers
  *All N bits*, which captures and plots them together.
- **The Datasheet Editor has a tab bar**: *Sweep Parameters*, *Testbenches*,
  *Equations* and *Reports*, instead of three columns side by side and a
  Reports dialog. Each part gets the full width, so no field is cut off.
- **Design parameters and yield per design point.** A sweep parameter is a
  *condition* (temperature, supply, corner, seed: what every design has to
  survive) or a *design parameter* (a device's W or L: what picks the
  design), `role: design` in the datasheet. Every combination of the design
  parameters' values is one design point. The Measurements tab lists them
  with their runs, yield, smallest Cpk and status, marks the best one (highest
  yield, then highest Cpk), and its *Design point* selector shows the results
  of one point in every table below. The PDF and Markdown reports get the
  same table, and the PDF cover names the design parameters. The overall
  yield and `--strict` still pool every run.
- **Sweep ranges without typing a range DSL.** Each parameter row has a type:
  *List* (one field per value, no quotes for text), *Step* (from, to, step,
  the end value included), *Linear* or *Logarithmic* (from, to, number of
  points; the logarithmic bounds are values, not exponents). The row shows how
  many values it sweeps and from what to what, flags a field that holds no
  number and states what is wrong with the range; a line below the rows shows
  the number of cases. The datasheet gets a mapping form for this,
  `vdd: {from: 1.62, to: 1.98, step: 0.18}`,
  `fin: {from: 1.0e3, to: 1.0e6, points: 4, scale: log}`,
  `W: {role: design, values: [1.0e-6, 2.0e-6]}`. Lists, scalars and
  `range`/`linspace`/`logspace` strings stay valid; the editor leaves a
  parameter as it was written until it is edited.
- **Aliases for testbench results.** A measurement may carry `alias:` and a
  captured signal may be written `{signal: v(in), alias: vin}`: the simulator
  is still asked for the testbench's name, and chipify uses the alias
  everywhere else (result columns, specs, equations, plots, reports, waveform
  CSV columns). Two testbenches that measure a value of the same name can now
  run in one datasheet when one of them gets an alias.
- **Captured signals are a list** in the Testbenches tab, like the
  measurements: one row per signal with its analysis (Transient, DC Sweep,
  AC / Bode, Noise), its name and an optional alias, and *+ Add Signal*.
- **Waveform plots load without freezing the window.** The Plots tab and a
  dashboard *Plots* cell read the per-run CSVs on a worker thread and draw the
  curves in batches, so the GUI keeps responding while a large overlay loads
  (measured on the development machine: the window stopped answering for
  10 to 40 s while 500 runs loaded; now the longest event-loop pause is
  about 0.1 s on an idle machine, and a 900-run, 1800-curve overlay is
  complete in under 3 s). The previous plot stays up until the new data is
  there, the tab shows "Loading n / N files…" with a *Cancel* button, and
  changing only the grouping redraws from the data already loaded.
  *Refresh* reads the files again.
- **Faster waveform reading.** The CSVs are parsed with a lean reader (about
  3.5 times faster than before for the short files a sweep writes) and kept
  in a cache that the Plots tab, the dashboard, the TeX export and the plugin
  context share; a rewritten file is read again.
- **TeX export for every plot.** The corner yield matrix, the correlation
  heatmap, the sensitivity tornado, the fail breakdown (a plain TikZ pie, no
  extra package), the spectrum and the QQ, ECDF and Yield-vs-Spec plots now
  export pgfplots `.tex` plus `.csv` from the Analytics tab, the Plots tab,
  the dashboard cell and `latex` in `reports:`. Each file is built from the
  same computation as the figure. The distribution plots need
  `\usepgfplotslibrary{groupplots}`, like the Bode plot.
- **Grouping for the tornado and the distribution plots.** *Group by* in the
  Analytics tab and the dashboard cell, and `group:` in `reports:`: the
  tornado draws one bar per group value for each parameter (the grouping
  parameter itself is left out), the ECDF and Yield-vs-Spec plots one curve
  per group (the ECDF legend with each group's yield), the QQ plot one point
  set and fit per group.
- **Report types `qq`, `ecdf` and `yield_vs_spec`** for the distribution
  plots, with optional `param` (one measurement; without it every
  measurement as a panel grid) and `group`.
- The dashboard's *Plots* cell has the FFT window selector of the Plots tab
  for its spectrum, saved with the dashboard.
- Plot plugins can declare `supports_group` (the host passes `group=`) and
  `supports_latex` with an `export_latex()` method (see PLUGINS.md).
- The Datasheet Editor's **New…** dialog can start from an existing datasheet
  instead of the blank template ("Start from"). The new file is a copy of the
  saved datasheet with its comments, equations, reports block and
  description, so a variant (say, a mismatch datasheet with fewer seeds for a
  quicker run) is an edit of the original rather than a rewrite from scratch.
- **Spectrum** of transient waveforms: a *Spectrum* mode in the Plots tab and
  the Multi-plot dashboard, and a `type: spectrum` plot for the datasheet's
  `reports:` block (PNG, SVG, PDF). It is the FFT of the captured
  `transient_signals` and `transient_equations`, so the testbench needs no
  change. `window:` is `hann` (the default), `blackman_harris` or
  `rectangular`. Amplitudes are peak values in dB, so a 0.5 V sine reads
  -6 dB at its frequency, over a log frequency axis like the Bode plot's; the
  DC level is removed first and not drawn. SPICE time steps are uneven, so the
  waveform is resampled onto an even grid first; for a clean spectrum, bound
  the step and skip the settling in the testbench's `.tran`.
- **Grouping in the scatter plot**: a *Group* selector in the Analytics tab and
  in the dashboard's scatter cell, and `group:` on a `type: scatter` plot in
  `reports:`. The points are coloured by the value of a swept parameter
  (`temp`, `corner`, …), in numeric order, and a failing point is then drawn
  as a cross instead of red, so the verdict stays visible.
- **TeX export of the scatter plot**: a *TeX Export* button in the Analytics
  tab (Scatter Plot mode), and `latex` as a format of a `type: scatter` plot
  in `reports:`. It writes a pgfplots `.tex` and its `.csv` with exactly the
  plotted points, in the figure's colours and with its legend; a text axis,
  such as a corner sweep, gets named ticks at the figure's positions.
- **Export from the Multi-plot dashboard**: every cell has an export button
  (the save icon) with *Image (PNG, SVG, …)* for any plot and *TeX* where the
  matching main-window tab has it (histogram, scatter, transient, DC sweep,
  Bode). Before, a dashboard plot could not be exported at all.
- **Noise spectrum**: `noise_signals:` under a testbench captures the
  spectral densities of its `.noise` analysis, and a *Noise* view in the Plots
  tab and the Multi-plot dashboard, a `type: noise` plot in `reports:` (PNG,
  SVG, PDF, `latex`) and the TeX button draw them log-log in V/√Hz, grouped
  like the other overlays. On ngspice name vectors of the `noise1` plot, for
  example `onoise_spectrum`, `inoise_spectrum` or `onoise_<device>`; the
  integrated totals (`onoise_total`, current plot after `noise`) stay scalar
  measurements captured by the testbench as before. On VACASK name `onoise`,
  `n(<instance>)` or `gain`: VACASK writes power densities (V²/Hz) and the
  power gain, which are stored as their square roots, so the CSVs of both
  engines are in V/√Hz. The Datasheet Editor has a *Noise* row per testbench.
- **The replay command of a failing case.** After a run with failing cases the CLI
  lists their case numbers and prints the `--case` command that replays the
  first one with the datasheet and the netlists the run archived and with its
  time limit, so that a mismatch case keeps its draws after the schematic was
  edited. The CLI's worst-case analysis names the case number of each outlier.
- The `.meta.json` sidecar records the PDK that `$PDK` selects (`pdk`) and its
  revision (`pdk_revision`), read from `COMMIT` or `SOURCES` in
  `$PDK_ROOT/$PDK`.

### Changed
- Above 200 curves an overlay's legend sits in the upper right instead of
  the "best" place: matplotlib's search for it tested every vertex of every
  curve on each draw (0.7 s at 1800 curves).
- The waveform values in an overlay's TeX CSV can differ from before in the
  last digit: the new reader parses exactly, pandas' default parser did not.
- The time unit of a transient overlay is chosen from all runs, not from the
  first file's.
- The Reports dialog offers only swept inputs for a `corner_yield` plot's
  `x` and `y`, not every column.
- The Reports dialog is the Datasheet Editor's *Reports* tab. Its edits are
  part of the datasheet like those of the other tabs: *Save Datasheet* writes
  them, the unsaved-changes prompt and the save before a run include them.
  *Generate now* saves the datasheet first.
- *+ Add Parameter* picks a free name (`new_param_1`, …); a second click used
  to replace the first new parameter.

### Fixed
- A simulation run as root, as in a CI container, deleted `/dev/null` when the
  testbench's `.control` block did not end with `quit` (GitHub issue #4):
  ngspice ran with `-r /dev/null`, and after such a deck it deletes the `-r`
  path if nothing was written to it, which always looks true for `/dev/null`.
  Every later `> /dev/null` then wrote into a regular file. The rawfile is now
  `sim_<pid>.raw` in `FAST_TMP`, next to the deck and the log, and the run
  removes it.
- A VACASK run took another `.raw` file in the scratch folder for its own
  output if that name sorted first, for example one that an ngspice testbench
  of the same project had written with `write`. It now reads only what its own
  run wrote.
- A captured node voltage that the testbench's own `save` lines leave out made
  the run fail with `CAPTURE_ERROR`. chipify now adds the missing `save` to the
  netlist it simulates (ngspice and VACASK; the `.sch` stays as it is). A
  testbench without a `save`, or with `save all`, is simulated unchanged.
- Bus bits such as `v(d[3])` and `v(d<1>)` can be captured with ngspice, which
  needs their names in quotes, and `v(x1.tail)` with VACASK, which calls the
  node `x1:tail`.
- *Generate Reports* rendered the `reports:` block the datasheet had when the
  run was loaded, so a block edited and saved since then (also through the
  Reports dialog's *Generate now*) was ignored. It reads the block from the
  results' datasheet now.
- The Measurements tab's *Simulation Errors* table was never cleared: every
  refresh, one per live chunk during a run, appended the same errors again.
- A waveform overlay drew at most 500 runs: "First N" with N = 1200 (or a
  report's `runs: first:1200`) silently drew the first 500. Every selected run
  is drawn now.
- The TeX export of a histogram had no spec-limit lines; it now draws the
  figure's dashed red *Min Spec* / *Max Spec* lines with their legend entries.
- The TeX export of an ungrouped transient, DC sweep, Bode or noise overlay
  drew failing runs in the run colour; it now draws them red with a "Failing
  run" legend entry, as the figure does.
- Every view redrew on every data change, hidden tabs and a closed dashboard
  included (the Plots tab re-read its CSVs each time), and the dashboard
  redrew every cell on every live simulation chunk. Hidden views now redraw
  when they are shown, and live chunks update the dashboard at most once per
  live-plot interval and leave its waveform cells alone, as the Plots tab
  does.
- The tornado correlated a text sweep parameter (a corner) with the wrong
  rows when some rows had been left out (an errored testbench): the factor
  codes were paired by position, not by row.
- TeX exports stopped pdflatex on `σ` (the QQ plot's axis label); `σ`, `μ`,
  `µ`, `²`, `√` and `—` in titles and labels are now written as TeX.
- The Multi-plot dashboard's *Signal* selector listed the transient signals
  in every waveform view, so a DC sweep or Bode cell could only draw "All
  Signals". It now lists the selected view's signals, as the Plots tab does.
- The TeX export of a grouped transient, DC sweep or Bode plot ignored the
  grouping: the curves were coloured by run index or signal and the legend had
  no group entries, while the figure was coloured by the group value. The
  `.tex` now has the figure's colours, line styles (one per signal when
  grouped) and legend, from the Plots tab, the dashboard cell and `latex` in
  a `reports:` plot. The grouped histogram's TeX export had the same gap; it
  now draws one histogram and fit per group, with the fit parameters in each
  group's legend entry. A single-signal overlay's legend line now has the
  first run's colour, as in the figure.
- The Bode plot's phase jumped by 360° wherever it crossed ±180°, in the
  figure and in its TeX export, because the phase is captured wrapped. Both
  now draw a continuous phase, unwrapped from the first frequency point; the
  stored CSVs keep the captured values, so older runs plot continuously too.
- The scatter plot in the Analytics tab offered no scalar-equation results on
  its X and Y axes, while the dashboard's scatter did. Both now offer the same
  list: swept inputs, measurements, then equation results. The Reports dialog
  also offers the datasheet's equation results before the first run.
- A `scatter`, `corner_yield` or `tornado` report plot naming a column the run
  does not have wrote an empty image (or a "Select a target measurement
  first." note) without a word. It is now left out with a warning that names
  the column.
- The PDF report's measurement summary never showed its fail-breakdown pie:
  the page had an empty axes below the table whenever runs failed. The call
  drawing it raised an error that was silently ignored; a failure there is
  now logged.
- Grouped plots with more than ten groups (or overlays with more than ten
  signals) reused colours: twelve temperatures got nine colours, and the
  first two groups the same one. Up to ten groups keep their colours; beyond
  that every group gets its own, along a gradient in the groups' order. The
  TeX exports use the same colours. The grouped histogram also listed its
  groups in data order (`27, -40, 100`); it now sorts them like the other
  plots.
- The Corner Yield Matrix in the Multi-plot dashboard offered every column
  for its axes, measurements included, which gave one matrix row or column
  per sample. Like the Analytics tab, it now offers the swept parameters.
- Choosing another datasheet in the GUI, or creating one with **New…**, threw
  away unsaved edits in the Datasheet Editor without a word: loading rereads
  the file. It now asks to save, discard or cancel; Cancel keeps the edits and
  puts the selector back. Saving first also puts the edits into a New… copy
  of the open datasheet. Switching between Form View and Raw YAML is not
  counted as an edit, so an untouched datasheet never asks.
- Starting a run from the GUI rewrote the selected datasheet even when nothing
  had been edited, whenever the editor would save it differently from the
  file. For some datasheets that is always so: the rewrite dropped every
  comment and wrote a sweep value such as `1.0e-14` as `1e-14`, which YAML
  reads back as text, not a number. The save before a run now only writes
  when there are unsaved edits.

## [0.2.3] - 2026-11-09

### Added
- `chipify-cli --strict` puts the verdict into the exit code: 3 when a case
  is out of spec, 4 when a case gave an ERROR (outranks 3), for CI jobs and
  Makefile check targets. Without it the exit code stays 0 whenever every
  datasheet ran, even below 100 % yield, because a Monte Carlo run often fails
  samples on purpose. 1 (a datasheet could not run) outranks both.
- `chipify-cli --preflight` checks a datasheet (or a `--batch`) without
  simulating: case count, each testbench's engine, its netlist and the
  rendering of the first case; exit code 1 when anything would fail.
- `chipify-cli --case K` simulates one case only and keeps each testbench's
  deck, simulator log and waveforms in `out/debug/<datasheet>/case_<id>/`,
  without writing history; `--batch DIR --case 0` is a smoke test of every
  datasheet.
- Interrupted runs keep what they simulated. Every finished case is written
  to the run's journal (`history/run_<ts>.rows.jsonl`) as the sweep goes,
  instead of all results only after the last case, which made a host standby,
  a container stop, an out-of-memory kill or a cancel lose the whole
  datasheet. `chipify-cli -c <datasheet> --resume` continues the run: only the
  cases without a result (or lost with a worker process) are simulated, with
  the run's own netlists and settings; it is refused when the datasheet has
  changed since the run started.
- `chipify-cli --batch DIR --resume` continues a batch that was cut short,
  from its record in `out/batches/`: datasheets that had finished are loaded
  instead of simulated again, the interrupted one resumes its run, the others
  start. Each JSON summary line now names its history run (`"run"`).
- `chipify-cli` options for one invocation, without editing `settings.json`:
  `--cores N` and `--timeout SEC` replace `num_cores` and `sim_timeout_sec`,
  `--out DIR` replaces the output folder (results, history, waveforms,
  reports and `chipify.log`), and `--only PATTERN` (repeatable, matching a
  datasheet's file name or stem) runs only some datasheets of a `--batch`.
- Run sidecars (`*.meta.json`) record what produced the run: the chipify
  version and the folder it ran from, the datasheet's SHA-256 and a copy of it
  as parsed (`history/run_<ts>.datasheet.yaml`), the run's settings as its
  workers used them, and each testbench's engine. `git_commit` remains the
  commit of the project folder, not of chipify.
- `chipify-cli --batch DIR --reports` writes one combined PDF,
  `out/reports/<timestamp>/batch_report_<timestamp>.pdf`: a summary page with
  one row per datasheet (runs, valid, passed, yield, time, start page), the
  datasheets' descriptions and failing measurements, then every datasheet's
  own report, with one bookmark per datasheet. The `batch_summary` JSON line
  gains `combined_report`. Title and subtitle come from `name` and
  `description` in `project.yaml`; its new `datasheet_order` key sets the
  batch order (by default, by file name).
- `--report-only` writes the reports (and, with `--batch`, the combined PDF)
  from each datasheet's newest finished run, without simulating again.
- Datasheet `description:` key: one line shown on the report cover and on the
  batch summary page, editable in the Datasheet Editor's form view.
- `reports: plots_per_page: 2` puts two of the configured plots on each
  portrait A4 page of the PDF report, each at reduced height (about 3.7 in
  instead of 5.6 in), with the plot's name above it. Default stays one plot
  per page. Also in the Reports dialog ("Plots per PDF page").
- Hovering a curve in the **Plots** tab (and the dashboard's `Plots` cell)
  draws that curve thicker and fully opaque, and shows the run's details in
  the same tooltip the scatter plot uses: run id, the sample under the cursor,
  PASS/FAIL, and the swept parameters. Works on all three analysis kinds,
  including both panes of the Bode plot. With many runs overlaid the *nearest*
  curve is picked, so pointing at an outlier answers "which run is that?"
  without reading the legend. The highlight is undone as soon as the pointer
  moves away or leaves the plot, so it never reaches an export.
- Measurements tab: Errors column, amber ERROR status, and a SIMULATION ERRORS
  section naming the testbench, failing corner and simulator message, plus a
  scrollable log panel and an "Open Log" button.
- Logging is enabled for CLI runs and the log banner records the running
  chipify version and install path.
- Waveform overlays (Transient / DC sweep / Bode) can be grouped by a swept
  input parameter: curves are coloured by the parameter's value (`temp=-40`,
  `temp=27`, …) with the signal carried by line style. Available in the Plots
  tab and in the Multi-plot dashboard.
- New optional `reports:` block in the datasheet declares figures and reports to
  generate: plot type, axes/signals, grouping and output formats (any
  `ExporterPlugin` extension such as `png`/`svg`, plus `latex` where a pgfplots
  generator exists). Produced by `chipify-cli --reports` or the GUI's
  *Generate Reports* button into `out/reports/<timestamp>/`, with a `.latest`
  pointer. Previously a CLI run produced no figures at all.
- The `reports:` block is now editable in the GUI: **Reports…** in the Datasheet
  Editor opens a dialog for the plots, formats and documents, saved into the
  datasheet through the same writer the equations panel uses.

### Changed
- A history run (`history/run_<ts>.csv`) is named after the start of the run,
  not its end, and its waveform folders (`analysis_data/<kind>/<ts>/`) carry
  the same timestamp. Its sidecar exists from the first case on, marked
  `"complete": false` until the run finishes.
- The CLI and the GUI save a finished run the same way (`run_store.save_run`).
  CLI runs now keep the netlist templates they simulated in
  `history/run_<ts>_templates/`, as GUI runs already did, so a sample of a CLI
  run can be exported as a netlist and the run repeated with `--templates-dir`.
- In `--batch` mode a datasheet's waveforms are written to
  `out/<datasheet>/analysis_data/`, next to its results, instead of the shared
  `out/analysis_data/`. Single-datasheet runs and the GUI are unchanged.
- Run sidecars (`history/run_*.meta.json`) store `analysis_dirs` / `tran_dir`
  relative to the output folder, so a moved or copied `out/` keeps its
  waveforms. Older sidecars with absolute paths still load.
- `pypdf` is now a dependency (it merges the batch report).
- Persisted netlist templates (netlist export and `--templates-dir`) now carry
  absolute host paths for any include that was written relatively. They are
  project- and machine-specific; regenerate them after moving a project or
  upgrading past this version.
- Errors are now scoped per testbench (`<tb_path>__error`) instead of a single
  per-row `sim_error`. A testbench that fails no longer hides the results of the
  testbenches that succeeded, and a measurement with no usable run reports
  ERROR rather than a vacuously-true PASS.
- The CLI analyzer and the Markdown/PDF reports read the shared measurements
  service, so all four surfaces agree on a verdict and report errors.
- Report histograms zoom to their data by default. With spec limits far outside
  the spread the bars previously collapsed into slivers against a spec-width
  axis; `zoom: false` restores the wide view.
- `Export PDF Report` and `Generate Reports` are unified into one button and one
  code path. PDF output moves from the `out/reports/` root into the run's
  `out/reports/<timestamp>/` folder with everything else; when a datasheet
  declares no `reports:` block the button still offers a one-click PDF.
- Markdown and PDF reports now use the same engineering-unit formatting
  (`373.5 m`, `2.686 G`); they previously disagreed on the same numbers.
  Dimensionless values such as Cpk keep the plain form.
- Internal: run selection for waveform overlays lives once in
  `transient_loader.select_run_ids` instead of three copies with two different
  vocabularies, and a datasheet's `runs:` key now takes the same tokens as the
  GUI (`all_valid`, `failing`, `first:N`).
- The `Transient` tab is now `Plots`, since it has long covered DC sweep and
  Bode as well; the dashboard's waveform cell gained the same analysis-kind
  selector. Dashboards saved with the old `Transient` cell still open.

### Fixed
- Editing `settings.json` while a sweep ran changed the cases still to come:
  every worker read the settings again for each case, so a new
  `sim_timeout_sec` (or VACASK path) applied from the middle of the run on. A
  run now keeps the settings it started with.
- The waveform hover lost its tooltip if a full redraw was still queued when
  the pointer reached a curve: Qt ran that redraw inside the hover's own
  repaint, the hover reset itself for it, and the tooltip and the highlight
  stayed away until the next mouse move. The hover now shows them again on
  the fresh frame, without an extra redraw. (Reproduced on an offscreen Qt
  canvas with the redraw queued on purpose; no chipify code path that queues
  one at that moment was found, and a visible failure in the GUI was not
  reproduced.)
- On Windows, where `ngspice.exe` is a GUI program, chipify opened an ngspice
  window for every simulation and again for every run sidecar (to read the
  version). It now starts the console build `ngspice_con.exe` that ships next
  to it; when only the GUI build is installed, simulations still use it but
  the sidecar leaves the version empty instead of opening a window.
- The optional PyOPUS reader for VACASK `.raw` files never ran: chipify
  imported a `RawFile` class that PyOPUS does not have (it exposes
  `raw_read`), and every run warned that it fell back to an "ASCII-only"
  parser. PyOPUS is now used when installed, and the built-in parser, which
  reads ASCII and binary files alike, takes over silently when it is not.
  Both return identical data for VACASK's OP, DC sweep, AC and transient
  output.
- A VACASK crash was recorded as the last five lines of its log, line breaks,
  caret line and file offsets included, without the exit code. Like ngspice's,
  it is now one line: how VACASK ended and the log's first error line, e.g.
  `CRASH: vacask exited with code 1: Parser syntax error, unexpected newline`,
  still followed by the path of the saved full log.
- A native VACASK deck ending in the usual single newline crashed every run
  with "Parser syntax error, unexpected end of file, expecting newline":
  Jinja2 removed the template's final newline when rendering. Rendering now
  keeps it, in the simulation and in the per-sample netlist export alike.
  The extra blank line some decks carried as a workaround is no longer needed.
- VACASK `measure:` expressions on AC data used only the real part of every
  complex vector: `last(abs(vout))` of an RC filter at 1 MHz gave 2.5e-6
  instead of 1.6e-3, and its phase read 0°. Complex vectors now stay complex
  (`abs`, `real`, `imag`, `degrees(angle(...))` and `db` work as expected),
  and a measure whose result is still complex is an error that says how to
  reduce it, as is a value named after a complex AC vector without a
  `measure:`.
- VACASK: a declared `transient_signals` / `dc_signals` / `ac_signals` entry
  that was missing from the `.raw` output was written as a column of zeros,
  so the run kept a flat, apparently valid waveform. The capture now fails,
  and its note names the missing signal(s) and the signals the `.raw` does
  contain.
- A declared waveform that was not captured (ngspice or VACASK) was only
  noted in the `<tb>__<kind>_capture` column: `sim_error` stayed `None` and
  the run passed with its curves missing. It now fails that testbench's row
  with `CAPTURE_ERROR`, so the run counts as a crash, no longer passes, and
  the testbench's measurements report ERROR for it.
- A worker process that died abruptly (out-of-memory kill, crash) stalled the
  sweep for good: the pool replaced the worker but never resolved the case it
  was running, so progress stopped one short of the total and only Stop ended
  the run. The lost case is now recorded as `WORKER_LOST` with the worker's
  exit code or signal, and the sweep finishes.
- Two testbenches of one datasheet that declared the same measurement name
  shared one result column: the later testbench overwrote the earlier one's
  value, while the error scope still pointed at the first. A measurement named
  like an input parameter, or any name equal to one of chipify's own result
  columns (`run_id`, `sim_error`, `<measurement>_pass`, ...), overwrote that
  column the same way. Such a datasheet is now rejected with an error naming
  both places.
- A custom equation named like a measurement, an input or a bookkeeping
  column replaced that column's values, while the measurement kept its pass
  flags from the simulation: an out-of-spec replacement still showed PASS and
  100 % yield. Equations can now only add columns. Such an equation (or a
  second one with the same name) is skipped with a ✗ line saying the name
  already exists.
- Removing a custom equation, or changing its expression to one that fails,
  left its old column in the loaded results, still offered by every plot.
  Equations are now re-applied to the results as simulated.
- A run loaded from history (GUI) or by `--report-only` showed the
  datasheet's current limits next to the pass/fail flags saved with the run:
  after tightening a limit, a value outside it still read PASS with zero
  failures. Reloaded runs are now graded against the limits they are shown
  with.
- `chipify-cli` rewrote `simulation_results.csv` without its
  `.meta.json` sidecar, so a sidecar left by an earlier GUI run stayed next
  to the new results: loading them restored that run's datasheet name and
  waveform directories. The CLI now writes the sidecar with the CSV.
- A run whose recorded waveform directory no longer exists (or that never
  captured an analysis kind) silently showed the waveforms of the newest run
  instead. Such a run now has no waveform data; only runs that recorded no
  waveform directories at all (older results) still fall back to the newest.
- Selecting another datasheet in the GUI kept the previous datasheet's run
  loaded, so every tab showed it under the new name, and *Generate Reports*
  then combined the new datasheet's path with the old run's tests. Selecting a
  datasheet now loads its newest run, or shows no results when it has none,
  and reports always name the datasheet the loaded run was parsed from.
- A datasheet block of the wrong type was skipped without a word: a list
  under `tests:` became a plan with no testbenches, which ran every case
  error-free and reported 100 % yield, and limits written as a list
  (`gain: [9, 11]`) meant no limits at all. Wrong block types are now schema
  errors, and a simulation refuses to start when the datasheet has no
  testbench, or a testbench declares no measurement, `measure:` or signals.
  Empty blocks (`tests:` with nothing under it) still load, so a datasheet
  can be built up step by step.
- The Fail Breakdown chart (GUI and report) said "100% Yield!" for a run in
  which every testbench crashed, because crashed runs are not counted as spec
  failures. It now says that no run produced a usable value, and when some
  runs errored it says how many instead of claiming full yield.
- `chipify-cli` (including `--report-only`) never applied the datasheet's
  scalar `equations:`, so a report plot of a derived quantity was skipped as
  a missing measurement while the GUI drew it. The CLI now applies them
  before the summary and the reports, and prints any equation it had to
  skip. Saved result CSVs still hold only the simulated columns.
- Two report plots that resolved to the same file name (two histograms of one
  measurement with different bins, a repeated `name:`, or names differing
  only in case) were reported as two files while the second overwrote the
  first. The later plot is now saved with a `_2` suffix and a warning.
- An image exporter that raised (for example a user exporter plugin) aborted
  the whole report run, so later plots and the PDF / Markdown report were
  never written. The failure is now a warning for that one file.
- `chipify-cli --batch` (with or without `--report-only`) stopped at the first
  datasheet that was not valid YAML or failed the schema: later datasheets
  never ran and no batch summary or combined report was written. That
  datasheet is now recorded as failed with its error, and the batch goes on.
- `range(...)` parameters were turned into floats, so `seed: range(200)`
  rendered `.option SEED = 3.0` and the results stored `seed = 3.0`. `range`
  values are now integers. (ngspice still rejects a seed of `0` in any form
  and then seeds from the clock, so start seed sweeps at 1, e.g.
  `range(1, 201)`.) A fractional argument such as `range(2.5)` was silently
  truncated and is now a schema error pointing at `linspace()`.
- A testbench whose schematic used a symbol xschem could not find was
  simulated anyway: xschem leaves the instance out (`* x1 - <symbol> IS
  MISSING !!!!`) and exits as it does for a clean schematic. The testbench
  now fails before simulation with an error naming the instance and symbol.
  (VACASK's `--spectre` netlists drop such an instance without any marker,
  so this check covers the ngspice path only.)
- ngspice capture injection treated any text `.control` / `.endc` as the
  control block, including a comment such as `* this .control block ...`:
  the `MY_DATA` echo and waveform capture then landed at the comment, giving
  `NO_MY_DATA_FOUND` or missing waveforms, and `set num_threads=1` was
  inserted after every mention. Only real `.control`, `.endc` and
  `quit`/`exit` lines count now (also behind the `* {{ NL }}` prefix).
  Netlists of benches without such comments are unchanged.
- An ngspice crash was reported as the last five lines of its log: an
  out-of-memory kill read as a progress line, and a fatal error near the top
  (a missing library) was cut off. `CRASH` now says how ngspice ended (exit
  code, or the killing signal, with SIGKILL flagged as a likely
  out-of-memory kill) and quotes the log's first error line. Runs whose
  values are missing (`INVALID_OUTPUT(... got 0)`, `NO_MY_DATA_FOUND`, as in
  a shell without the PDK setup) now carry the simulator's first error line
  too, and `CAPTURE_ERROR` rows are classified as such in the error table.
- A datasheet none of whose testbenches could be netlisted (for example all
  moved to another folder) still dispatched every case, each one failing:
  9000 runs, 9000 crashes. The simulation now stops before dispatch with the
  netlist errors. A missing schematic is named as such instead of "xschem
  wrote no netlist". A datasheet where only some testbenches fail still runs
  the others.
- Run sidecars recorded the ngspice version as `******`, the first line of
  the `ngspice --version` banner. They now record `ngspice-<n>`.
- Every click in a Transient, DC sweep or Bode plot made matplotlib test
  each curve for a pick nothing listened to: up to 238 ms per click with 500
  overlaid runs. The overlay curves no longer register for picking.
- Hovering a dense waveform overlay could name the wrong run: past 120,000
  samples per plot the hover index kept only every n-th sample, and the thinned
  curves cut corners (at 500 runs, 476 of 600 cursors placed on a curve got
  another run's tooltip). The index now keeps every sample and checks only
  the curve sections near the cursor, so the hover costs the same per mouse
  move. Building it, once per redraw, takes longer (about 0.4 s instead of
  0.1 s at 500 runs of 5000 samples on the development machine).
- Hover tooltips (scatter and curves) could be drawn partly off the plot: on
  HiDPI screens the placement compared logical canvas size with physical
  mouse positions, and a tooltip too tall for the room above the point was
  flipped below without checking the room there. A tooltip now goes on the
  side where it fits, or is kept inside the canvas when neither side does.
- The waveform hover took the drawing done by a figure export (a PNG at export
  resolution, or an SVG) as its saved background, so if the plot was not
  redrawn afterwards the next hover could restore a picture of the wrong
  size. Export drawings are now ignored. (The mechanism is covered by a test;
  a visible failure in the GUI was not reproduced.)
- Killing `chipify-cli` (or stopping the container it runs in) left its
  worker processes running: each finished its case and went on to the cases
  already queued for it, starting one simulator after another. A worker now
  treats the death of its chipify process like the Stop button: it kills the
  running simulator and starts no further case.
- Runs made with `chipify-cli --batch` never appeared in the GUI's history
  list, which only looked in `out/history`, not in the batch folders
  `out/<stem>/history`. They are now listed with the selected datasheet's
  other runs, as `<stem>/run_<timestamp>.csv`.
- `chipify-cli` could hang after writing a report's PNGs and before the PDF
  existed when `DISPLAY`/`WAYLAND_DISPLAY` was set and PySide6 installed (e.g.
  in IIC-OSIC-TOOLS): matplotlib picked the Qt backend. The CLI now pins Agg.
- Batch datasheets shared one waveform folder per second and restarted their
  run ids at `000000`, so two datasheets on the same testbench could overwrite
  or read each other's waveforms without any error.
- A history run loaded in the GUI (or for a report) showed the *newest* run's
  waveforms: nothing restored the run's own waveform directories from its
  sidecar. `data_loader.load_csv` now does.
- A testbench referencing a macro or model file by a **relative** path failed
  while the same path written absolutely worked. Netlists are re-written into
  the RAM scratch dir before they run (ngspice executes from `FAST_TMP`, vacask
  from a per-worker subdir of it), so a relative `.include` resolved against
  the scratch dir instead of `tb/`. Include-family directives (`.include`,
  `.inc`, `.lib`, and `include`/`ahdl_include`/`load` for vacask) are now
  resolved to absolute paths at netlist-generation time, against the directory
  of the testbench itself. Bare filenames are unchanged — they still come from
  `work/` staging — and a path that doesn't exist next to the testbench now
  fails that testbench with an error naming the path and the directory
  searched, instead of a bare simulator crash.
- Crashed worker batches are recorded as WORKER_LOST rows instead of silently
  vanishing from the results; `run_sim` raises on unexpected failure and returns
  None only on user abort, so a failed run can no longer end in silence.
- Waveform overlays matched no files for any run loaded from a results
  CSV. `run_id` parses back as an integer, so the lookup asked for `run_4`
  while the file is `run_000004__<tb>.csv`; only a run still in memory from a
  live simulation ever drew.
- The PDF report only ever contained histograms. A configured scatter,
  transient, DC sweep, Bode, correlation or tornado plot was written as an
  image but never reached the report, which instead showed an automatic
  histogram per measurement plus a correlation page nobody asked for. When a
  datasheet declares `reports: plots:`, the report's figure pages are now
  exactly those plots, in order, rendered through the same call that writes the
  standalone image. Datasheets without a `plots:` list keep the automatic
  sections.
- The page-header banner was never visible. `axis("off")` also skips an
  axes' background patch, so every report page drew its white banner text on
  white — "Measurements (1 / 1)", "Histograms (1 / 4)" and the rest were in the
  PDF's text layer but invisible on the page.
- Figures embedded in the PDF kept the dark on-screen palette, while the
  same plot exported as a PNG came out light — the report path bypassed the
  exporters' white-paper re-skin.
- Custom equations could not be deleted. Removing a row without then
  pressing Apply was silently undone by the next table reload (a mode switch or
  datasheet reload put the equation straight back), and clicking Remove with no
  row selected did nothing and said nothing. Removing now saves immediately,
  falls back to the focused row, reports when there is nothing to remove, and an
  unsaved edit discarded by a reload is announced instead of vanishing.
- A measurement rendered differently in different formats. The PDF report
  had its own histogram implementation that ignored the datasheet's `reports:`
  spec, so a plot configured `group: temp` came out grouped as a PNG and
  ungrouped in the PDF. Both now use one renderer and one set of options.

## [0.2.2]

- switch to PySide6-Essentials

## [0.2.1]

- improve stability, fix bugs

## [0.2.0]

- Post-refactor baseline: multiprocessing simulation engine, CustomTkinter GUI,
  sandboxed expression evaluation, plugin system, and PDF/Markdown/LaTeX reports.

### Added
- Modular simulator-engine architecture (`chipify/engines/`): each simulator
  is one `BaseSimulator` class resolved through a registry, mirroring the GUI
  plugin system. New engines can be added as a single built-in module, a
  drop-in plugin file in `~/.chipify/plugins/` (see PLUGINS.md, "Simulator
  engine plugin"), or via `register_engine()`. The datasheet schema, the CLI
  `--simulator` choices, the Settings dialog, and the editor's per-testbench
  engine dropdown all read the registry instead of hardcoded name lists.
  `chipify.simulator` keeps re-exporting the engine API for compatibility.
- `sim_timeout_sec` setting (Settings → Simulation → "Per-run timeout"):
  the per-simulation wall-clock limit was previously hardcoded to 10 s.
- QQ plot, ECDF + Spec Limits, and Yield vs Spec Curve now render like the
  histogram: a measurement selector plots the single chosen output full-size,
  with an "All measurements" checkbox restoring the previous panel grid.
  Plot plugins can opt into the selector via `supports_param = True`
  (see PLUGINS.md → PlotPlugin).
- Custom equations (scalar and transient) are stored **in the datasheet**
  (top-level `equations:` / `transient_equations:` YAML blocks) so they travel
  with the design. The CUSTOM EQUATIONS panel edits the active datasheet;
  equations still in `settings.json` are used as a fallback and migrated out
  on the panel's next Apply.
- Transient-equation results appear as selectable signals in the Multi-Plot
  Dashboard's Transient cells (the main Transient tab already listed them);
  signal lists now refresh immediately when equations change, preserving the
  current selection.
- `PluginContext.specs()` exposes the datasheet's `equations` /
  `transient_equations` blocks; `netlists()` resolves plugin-engine netlist
  extensions.
- Built-in distribution plot modes registered via the PlotPlugin interface
  (`chipify/plot_plugins/`): QQ plot (normality check), ECDF with spec
  limits, and yield-vs-spec curve. User plugins with the same name override
  the built-ins.
- `README.md` with project overview, prerequisites, install, and quick-start.
- Apache-2.0 `LICENSE`.
- `CONTRIBUTING.md` and GitHub issue/PR templates.
- GitHub Actions CI running `pytest` and `mypy` on push and pull request.
- Documented example datasheet under `examples/`.
- Configurable project folder paths (`in_dir`, `out_dir`, `work_dir`, `tb_dir`)
  via `settings.json`, falling back to the default structure when unset.

### Changed
- The `work_dir` project folder default was renamed `tmp/` → `work/`: it never
  held temporary data (the RAM-backed scratch dir does) — it is the input
  folder for `*.lib`/`*.mod`/`*.inc` model files staged next to the netlists.
  An explicit `work_dir` in `settings.json` keeps working unchanged.

### Fixed
- Correlation matrix: `run_id` (an index, not data) and the per-run duration
  bookkeeping column no longer appear as correlated parameters (GUI and PDF
  report), and the axis labels are anchored so long names stay visible.
- The correlation matrix in the PDF report now greys out the self-correlation
  diagonal like the GUI, instead of rendering it as deep-red 1.00 cells.
- Multi-Plot Dashboard: a dashboard opened before the first data load lost its
  saved cell selections (and persisted the degraded config on close); saved
  selections are now restored when the data arrives.
- Multi-Plot Dashboard: cells in the right-hand grid columns were cut off at
  the window edge. The per-cell controls row forced an ~830 px minimum cell
  width; controls now wrap onto two rows, combos may shrink (popups still
  show full text), and grid columns share the viewport width evenly.
- Histogram selectors (main tab and dashboard cells) no longer offer input
  parameters as "measurements" — a distribution of an input is just the sweep
  grid. Inputs remain available for grouping and as scatter X/Y axes.
- A Jinja2 template-rendering error (e.g. a parameter-name typo in a
  testbench) now fails only that testbench's row with
  `TEMPLATE_RENDER_ERROR`; previously the exception silently discarded the
  whole worker batch of cases from the results. Engines that raise from
  `run()` are contained the same way (`ENGINE_ERROR`).
- AC waveform extraction from VACASK `.raw` files no longer crashes when the
  parsed bucket lacks the X-axis sentinel (`or`-chaining evaluated numpy
  arrays whose truth value is ambiguous).
- Analysis-capture failure notes now quote the *actual* engine's name and
  log tail; on VACASK runs they previously quoted a stale ngspice log.
- A non-numeric `MY_DATA` token now records NaN plus a failed flag for that
  measurement instead of silently omitting the column.
- An unknown engine name (e.g. a typo'd `simulator_engine` in settings.json)
  now logs a warning before falling back to ngspice.
- Stale *copies* of staged VACASK `.osdi` files are refreshed when the PDK
  changes (symlinked ones always tracked the source already).
- Histogram TeX export: measurement names with SPICE syntax (`v(out)`, …) are
  sanitised for the output filenames, the success dialog shows the paths that
  were actually written, and an all-NaN series reports "nothing exported"
  instead of a false success message.

### Removed
- SSH/remote-dispatch feature (not ready for release); preserved on the
  `feature/remote-dispatch` branch for future work.
