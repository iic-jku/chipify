<p align="center">
  <img src="./doc/images/logo.png" alt="Chipify" width="440">
</p>

# Chipify
![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)

(c) 2026 Santiago Hofwimmer BSc

Institute for Integrated Circuits and Quantum Computing, Johannes Kepler University (JKU), Linz, Austria

[Link to repository](https://github.com/iic-jku/chipify/)

[Link to Youtube Channel (tutorials following soon)](https://www.youtube.com/@chipify-eda)

> [!WARNING]
> This repository is a Work in Progress.

> [!IMPORTANT]
> It is recomended to use the [IIC-OSIC-TOOLS](https://github.com/iic-jku/iic-osic-tools) container. Otherwise, you have to install [Ngspice](https://github.com/ngspice/ngspice), [Xschem](https://github.com/StefanSchippers/xschem) and [IHP-Open-PDK](https://github.com/IHP-GmbH/IHP-Open-PDK) manually as prerequisites.

> [!IMPORTANT]
> Currently, only the [IHP-Open-PDK](https://github.com/IHP-GmbH/IHP-Open-PDK) is fully supported, but more will follow soon

![GUI](./doc/images/chipify.png)

**Chipify** is a high-performance EDA (Electronic Design Automation) tool for
**mismatch simulations, parameter sweeping, and yield analysis**. It wraps
[Xschem](https://xschem.sourceforge.io/) (schematic capture) and
[Ngspice](https://ngspice.sourceforge.io/) (circuit simulation) to automate
Monte-Carlo and corner sweeps, run them in parallel, and turn the raw results
into plots, yield matrices, and reports.

It ships with both a **PySide6 (Qt) desktop GUI** and a **headless CLI**, plus
a plugin system for custom plots, reports, and expressions.

![Histogram View](./doc/images/chipify_hist.png)
![Scatter Plot](./doc/images/chipify_scatter.png)

## Features

- **Parallel sweeps** — multiprocessing pool runs Monte-Carlo / corner cases across all cores.
- **Datasheet-driven** — describe parameters, tests, and pass/fail specs in a single YAML file.
- **Sweep ranges** — lists, `from`/`to`/`step` and `from`/`to`/`points` (linear or logarithmic) ranges picked by type in the GUI, plus the `range`, `linspace` and `logspace` DSL (safely parsed, no `eval`).
- **Design parameters** — mark device dimensions such as W or L as design parameters and get the yield of every design point.
- **Yield & statistics** — pass/fail yield, histograms with distribution fits, corner yield matrices.
- **Safe custom expressions** — derive new metrics with a sandboxed evaluator (no arbitrary code execution).
- **Reports** — export to PDF, Markdown, and LaTeX; PNG/SVG plot exporters.
- **Pluggable** — add your own plots, reports, expressions, and exporters (see [PLUGINS.md](PLUGINS.md)).
- **Buses in waveform plots** — stacked lanes over a shared time axis, digital buses as hex, decimal or binary values.
- **Multi Plot Dashboard** - arrange a selection of plots on a second window.
- **Schematic preview** — the *Schematic* tab shows each testbench as xschem draws it, with a tree to open every sub-schematic. Click a net to capture it, and to plot it once a run has recorded it.

![Multi Plot Dashboard](./doc/images/multi-plot.png)

## Prerequisites

Chipify is a *wrapper* around external EDA tools, so these must be installed and
available on your `PATH`:

- **Python 3.11+**
- **[Ngspice](https://ngspice.sourceforge.io/)** — the SPICE simulator
- **[Xschem](https://xschem.sourceforge.io/)** — schematic capture / netlist generation
- *(optional)* **[VACASK](https://vacask.fke.uni-lj.si/)** + PyOPUS — alternative simulation backend
- *(Linux)* **PySide6 system libraries** — the Qt GUI runs on `PySide6-Essentials`
  (installed automatically by pip; only QtCore/QtGui/QtWidgets and, for the
  schematic preview, QtSvg/QtSvgWidgets are used, all part of Essentials, so the
  larger PySide6 Addons aren't needed). Qt still needs a few shared libraries that
  pip can't install:
  - **`libegl1` / `libgl1`** (`libEGL.so.1` / `libGL.so.1`) are dlopened when Qt
    is imported — required even for the headless test suite. Without them you get
    `ImportError: libEGL.so.1: cannot open shared object file`.
  - **`libxcb-cursor0`** (Qt ≥ 6.5) is needed by the `xcb`/XWayland platform for
    the on-screen GUI; without it a Wayland session falls back to native Wayland,
    where dropdown menus don't close on selection.

  `install.sh` installs all of these automatically on Debian/Ubuntu; elsewhere
  install them with your package manager (e.g. `apt install libegl1 libgl1
  libxcb-cursor0`). System libraries can't be declared in
  `setup.py`/`pyproject.toml`, so they're handled by `install.sh`.

It is highly recommended to install and run Chipify inside the [IIC-OSIC-TOOLS](https://github.com/iic-jku/iic-osic-tools) docker container. This way, all the required tools plus a bunch of open source PDKs are already installed.

## Installation

```bash
python3 -m pip install chipify
```

## Quick start

### Desktop GUI

```bash
chipify
```

This opens the desktop application where you can edit datasheets, launch sweeps,
and explore results interactively.

### Headless CLI

See the [chipify-examples](https://github.com/iic-jku/chipify-examples)
repository for documented example datasheets and how to run them. Place your
datasheet YAML in the input folder (`datasheets/` by default), then:

```bash
chipify-cli -c my_design.yaml          # run a single datasheet
chipify-cli -c my_design.yaml --reports  # ...and write what its reports: block asks for
chipify-cli --batch ./datasheets       # run every *.yaml in a directory
chipify-cli --batch ./datasheets --reports      # ...plus one combined PDF for all of them
chipify-cli --batch ./datasheets --report-only  # rebuild the reports from finished runs
chipify-cli -c my_design.yaml --json   # also print a JSON summary (handy for CI)
chipify-cli --batch ./datasheets --strict       # fail the exit code on FAIL/ERROR cases
chipify-cli -c my_design.yaml --markdown report.md
```

Results are written to the output folder (`out/` by default), including
`simulation_results.csv` and any generated reports. Every run is also kept in
`history/` with a `.meta.json` sidecar recording what produced it (chipify
version, the PDK that `$PDK` selects and its revision, the datasheet's hash and
a copy of it, the settings and engines used).
Run `chipify-cli --help` for the full list of options.

In batch mode each datasheet gets its own folder, `out/<datasheet>/` (results,
`history/`, waveforms in `analysis_data/`, `reports/`). With `--reports` the batch
also writes one combined PDF, `out/reports/<timestamp>/batch_report_<timestamp>.pdf`:
a summary page with one row per datasheet (runs, valid, passed, yield, time,
start page), each datasheet's `description:` and its failing measurements,
followed by every datasheet's own report, with one bookmark per datasheet.
`--report-only` rebuilds all of this from each datasheet's newest finished run
without simulating, for example after editing the `reports:` blocks.

The exit code is 0 when every datasheet ran, whatever the yield, and 1 when
one could not run (a fatal error, an abort, no finished run for
`--report-only`). `--strict` also judges the results, for a CI job or a
Makefile check target: exit code 3 when a case is out of spec, 4 when a case
gave an ERROR (no trustworthy value, outranks 3), with one line per datasheet
saying how many cases. 1 still outranks both, and 2 is a rejected command
line. It is opt-in because a Monte Carlo run is often meant to show failing
samples. With `--report-only` the finished runs are judged against the
datasheet's current limits.

Settings can be changed for one invocation without editing `settings.json`,
for example on a compute server:

```bash
chipify-cli --batch ./datasheets --only 'corners_*'   # just some datasheets (repeatable)
chipify-cli --batch ./datasheets --cores 8 --timeout 3600 --out /scratch/run1
```

`--only` matches a datasheet's file name or stem, shell-style and case-sensitive;
the combined report then covers the selection. `--cores` and `--timeout` replace
`num_cores` and `sim_timeout_sec` (seconds per simulation) for this run, and
`--out` replaces the output folder, `chipify.log` included. A run keeps the
settings it started with: editing `settings.json` while it runs does not change it.

### Before a long sweep

```bash
chipify-cli -c my_design.yaml --preflight      # check it; simulates nothing
chipify-cli -c my_design.yaml --case 12        # simulate case 12 only
chipify-cli --batch ./datasheets --case 0      # smoke test: case 0 of every datasheet
```

`--preflight` loads and validates each datasheet, counts its cases, resolves
each testbench's engine, generates every netlist (missing schematics, symbols
and include files show up here) and renders the first case, which catches a
misspelled parameter in a testbench. Its exit code is 1 when anything would
fail. `--case K` simulates the single case with run id K (`000012` for 12) with
the run's settings and keeps, in `out/debug/<datasheet>/case_<id>/`, each
testbench's deck exactly as the simulator got it, the simulator's log and the
captured waveforms; during a sweep these only exist as scratch files that the
next case overwrites. Neither writes anything to `history/`.

### Replaying a failing case

After a run with failing cases the CLI lists their case numbers and prints the
command that replays one of them, to be run in the project folder:

```bash
chipify-cli -c <out>/history/run_<ts>.datasheet.yaml --templates-dir <out>/history/run_<ts>_templates --timeout 10 --case 72
```

It uses the datasheet and the netlists the run archived, and its time limit. To
type it for an older run, give `<out>`, the output folder, as an absolute path:
`-c` looks for a relative one in the input folder.

A seed alone does not bring a mismatch case back once the schematic was edited:
ngspice draws in the order of the netlist, so a moved device gets another
device's draw. A case with seed 0 never comes back: ngspice rejects this seed
and draws at random, so start seed sweeps at 1.

Files a netlist includes are not archived, so the replay reads today's version
of the PDK's models, of the model files in `work/` and of an extracted netlist.
The run's `.meta.json` names the PDK that `$PDK` selected (`pdk`) and its
revision (`pdk_revision`, from the file `COMMIT` or `SOURCES` in
`$PDK_ROOT/$PDK`, empty for a git clone). A netlist that names its models by
absolute path can use another PDK, and so can VACASK, which takes its models
from the setting `vacask_pdk_dir`.

### Interrupted runs

A run keeps every case it finishes, as it goes, in
`history/run_<ts>.rows.jsonl`. If it is stopped, crashes, is killed (out of
memory, a container stop, the host going to standby), the finished cases stay
there, and the same command with `--resume` simulates only the rest:

```bash
chipify-cli -c my_design.yaml --resume
```

The run continues with its own netlists (archived when it started) and its own
settings; `--cores` and `--timeout` given with `--resume` still apply, for
example a longer timeout for the cases that timed out. It is refused if the
datasheet changed since the run started, and only the datasheet's newest run
can be continued. A run stopped in the GUI can be continued this way too.

A batch keeps a record of how far it got (`out/batches/batch_<ts>.json`).
`chipify-cli --batch ./datasheets --resume` continues the newest batch of that
folder if it was cut short: datasheets that had finished are loaded, not
simulated again (they still appear in the summary and the combined report),
the interrupted one resumes its run, and the rest start. A batch that ran to
the end is not resumed; rerun its failed datasheets with `--only`.

A datasheet's optional one-line `description:` (top-level key, also editable in
the GUI's Datasheet Editor) appears on its report cover and on the summary
page. An optional `project.yaml` in the project root sets the batch report's
title (`name`) and subtitle (`description`), and `datasheet_order` sets the
order (by default, by file name; unlisted files follow in that order):

```yaml
name: bandgap
description: Chipify characterization report, IHP SG13CMOS5L, ngspice-47
datasheet_order: [corners_op.yaml, corners_tc.yaml, corners_ac.yaml]
```

## Configuration

User preferences are stored in `settings.json` in the directory you launch
Chipify from (CPU cores, simulator engine, theme, live plotting, …). The file
is created/updated by the GUI's settings dialog. Custom equations live in the
datasheet YAML (`equations:` / `transient_equations:`), not in `settings.json`.

### Folder paths

By default Chipify uses this layout under the working directory:

| Folder         | `settings.json` key | Default        |
| -------------- | ------------------- | -------------- |
| Input datasheets | `in_dir`          | `datasheets/`  |
| Simulation output | `out_dir`        | `out/`         |
| Model files (`*.lib`/`*.mod`/`*.inc` staged for simulation) | `work_dir` | `work/` |
| Testbench files | `tb_dir`           | `tb/`          |

To relocate any of them, set the corresponding key in `settings.json` to an
absolute or relative path, e.g.:

```json
{
  "out_dir": "results",
  "in_dir": "/data/chipify/datasheets"
}
```

Any key that is missing or blank falls back to its default. Paths are resolved
when Chipify starts, so changes take effect on the next launch.

### Sweep parameters, design parameters and result names

The Datasheet Editor's *Sweep Parameters* tab writes these for you; in the
YAML a parameter is a list, a single value, a range-DSL string, or a mapping:

```yaml
parameters:
  temp: [-40, 27, 125]                                   # list
  seed: range(1, 101)                                    # range DSL
  vdd:  {from: 1.62, to: 1.98, step: 0.18}               # step, end value included
  fin:  {from: 1.0e3, to: 1.0e6, points: 4, scale: log}  # points: lin (default) or log
  W_M1: {role: design, from: 1.0e-6, to: 5.0e-6, step: 1.0e-6}
  L_M1: {role: design, values: [0.5e-6, 1.0e-6]}
```

`role: design` marks a design parameter (a device's W or L) as opposed to a
condition (temperature, supply, corner, seed, the default). Every combination
of the design parameters' values is a design point: the Measurements tab, the
PDF and the Markdown report show the yield of each, over all conditions.

A testbench result can get its own name in chipify with `alias:`; the
simulator is still asked for the testbench's name:

```yaml
tests:
  tb_amp:
    gain: {min: 40, alias: gain_ol}                       # column, specs, plots: gain_ol
    transient_signals: [v(out), {signal: v(in), alias: vin}]
```

### Buses in waveform plots

Captured signals whose names differ only in consecutive numbers, such as
`v(out3)` to `v(out0)`, are shown as one bus, `out[3:0]`. Choose *Layout:
Stacked* in the Plots tab to get one lane per signal and the bus as a row of
values. Chipify picks the format and the threshold (half of the highest level)
from the waveforms; a right-click on the bus in the signal list changes them
and writes an optional block to the datasheet:

```yaml
buses:
  out:  {format: unsigned, threshold: VDD/2}   # volts or an expression of the parameters
  x1.b: {format: analog}                       # all bits as waveforms in one lane
  d:    {format: binary, reverse: true}        # d0 is the most significant bit
```

The formats are `auto`, `hex`, `unsigned`, `signed`, `binary`, `analog`,
`bits` (one lane per bit) and `logic` (one digital row per bit). A single
signal takes `analog` or `logic`. A report plot is stacked with `layout`:

```yaml
reports:
  plots:
    - {type: transient, signals: [v(in), 'out[3:0]'], layout: stacked}
```

### Importing SPICE netlists (skip schematic entry)

By default each testbench netlists an Xschem schematic (`tb/<name>.sch`) for you.
If you don't use schematic entry, set the optional per-testbench `source: netlist`
key — Chipify then loads an existing SPICE deck for that testbench directly and
skips Xschem. The deck is located by convention, next to where the schematic
would live: `tb/<name>.spice` for ngspice, `tb/<name>.sim` for vacask.

```yaml
tests:
  gain_tb:                # loads tb/gain_tb.spice instead of tb/gain_tb.sch
    engine: ngspice       # selects the simulator (and the .spice/.sim extension)
    source: netlist       # default is "xschem"
    gain:
      min: 40
      unit: dB
```

In the desktop GUI this is the per-testbench **Source** dropdown (`xschem` /
`netlist`). The `engine:` key still chooses the simulator. Downstream everything
is unchanged — parameter sweeps, measurement capture, pass/fail specs, and
reports all work exactly as with a schematic.

Authoring an imported netlist:

- **Swept parameters** are substituted via Jinja2 `{{ param }}` placeholders in
  the deck (e.g. `V1 vdd 0 {{ vdd }}`). A value that isn't a placeholder is the
  same for every sweep point.
- The whole deck is rendered as a Jinja2 template, so **avoid stray literal
  `{...}` braces** (inline expressions like `{R*2}`) — they raise a template
  error. Precompute such values in a `.control`/`.param` form that doesn't use
  bare braces.
- **ngspice (managed capture):** name your `let`/`meas` vectors after the
  datasheet measurement keys and add your analysis (`tran`/`dc`/`ac`) in a
  `.control` block. Do **not** hand-write `echo MY_DATA:`/`wrdata` lines —
  Chipify injects those from the datasheet, just as it does for Xschem output.
- **vacask:** provide a `.sim` deck that writes a `.raw` consistent with the
  Spectre path; Chipify extracts scalars/waveforms from the `.raw` file (and any
  `measure:` expressions) in the datasheet.
- **Model files** referenced via `.include`/`.lib` can be given three ways:
  - a **bare filename** (`.include models.lib`) — put the file in `work/`
    (`*.lib`/`*.mod`/`*.inc` are staged into the scratch dir automatically);
  - a **relative path** (`.include ../macros/amp.spice`) — resolved against the
    directory of the testbench itself, and baked into the deck as an absolute
    path before it runs. If the file isn't there, that testbench fails with an
    error naming the path and the directory searched; the rest of the sweep
    still runs;
  - an **absolute path** — used as-is.

  The same applies to `include` / `ahdl_include` / `load` in a vacask `.sim`
  deck. Chipify runs the deck from a scratch dir, not from `tb/`, which is why
  the relative paths have to be resolved up front.

Re-running against pre-generated templates (the `--templates-dir` flag) still
takes precedence over a per-testbench `source: netlist`.

## Running the examples

The examples for chipify can be found [here](https://github.com/iic-jku/chipify-examples)

## Project layout

```
chipify/            # engine (no GUI-toolkit deps)
  cli.py            # CLI entry point + GUI launcher
  simulator.py      # multiprocessing simulation engine
  schema.py         # datasheet validation + range DSL
  expression.py     # sandboxed expression evaluation
  settings.py       # project folder paths (configurable via settings.json)
  app_config.py     # persistent preferences + logging
  data_loader.py    # results loading / pass-fail / history (shared, headless)
  uikit/            # toolkit-agnostic GUI-support layer (state, services, plugin facade)
  gui_qt/           # PySide6 (Qt) desktop GUI (tabs / controllers / workers / widgets)
tests/              # pytest suite for the core engine + GUI smoke tests
```

See [context.md](context.md) for the full architecture overview and
[PLUGINS.md](PLUGINS.md) for the plugin API.

## Development

```bash
pip install -e .
pytest                                   # run the test suite
python -m mypy chipify/settings.py       # strict type-checking (see pyproject.toml)
```

## License

Licensed under the [Apache License 2.0](LICENSE).
