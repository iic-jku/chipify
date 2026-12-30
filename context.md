# Project Briefing: Chipify

## 1. Project Overview
*   **Project Name:** `Chipify` (Core CLI/Engine & PySide6 (Qt) Desktop GUI).
*   **Purpose:** A high-performance EDA (Electronic Design Automation) tool for mismatch simulations, parameter sweeping, and yield analysis wrapping around Xschem and Ngspice.
*   **Core Tech Stack:** Python 3.11+, `PySide6` (Qt GUI), `pandas` (Data Crunching), `matplotlib` & `scipy` (Visualization & Stats), `multiprocessing` (Parallel execution), `jinja2` (Netlist templating), `asteval` (sandboxed expression evaluation).

---

## 2. File Architecture & Modules (v0.2 — post-Phase-1 refactor)

### Engine (no Tk deps)

| Module | Purpose |
|---|---|
| `settings.py` | Project paths (`IN_DIR`, `OUT_DIR`, `WORK_DIR`, `TB_DIR`, `FAST_TMP`). The four project folders are configurable via `settings.json` (keys `in_dir/out_dir/work_dir/tb_dir`); missing/blank ⇒ default structure. `FAST_TMP` is fixed. |
| `util.py` | Domain objects: `Stimuli`, `Test`, `Value`. Delegates YAML parsing to `schema.py`. |
| `schema.py` | `validate_datasheet()` — validates `datasheet.yaml` against typed schema; `expand_parameter()` (the one expansion of a sweep parameter: list, scalar, range DSL, or the `{role, values / from-to-step / from-to-points}` mapping); safe `_parse_range_dsl()` for `range/linspace/logspace` strings. |
| `expression.py` | `SafeEvaluator` — sandboxed `asteval`-backed evaluator with `numexpr` fast path. Replaces all `eval()` / `df.eval()` call-sites. |
| `templating.py` | `render_netlist()` — the one Jinja2 configuration for per-sample netlists (simulation workers and the netlist export): `StrictUndefined`, and `keep_trailing_newline` because VACASK needs the deck's final newline. |
| `run_store.py` | `save_run()` — the one way a finished run is written, for the CLI and the GUI alike: latest CSV, history copy, both sidecars, the archived netlist templates, the datasheet snapshot (`Stimuli.source_bytes`, the bytes it parsed, with their SHA-256 in the sidecar) and the `.latest` waveform pointers. The run's settings and engines arrive as `df.attrs["run_settings"]` / `["engines"]` from `run_sim`. |
| `app_config.py` | Persistent user preferences (`settings.json`), application-wide logging setup. |
| `simulator.py` | Multiprocessing simulation engine (`NgspiceSimulator`, `VacaskSimulator`). File-based abort via `/tmp/sim_work/abort.flag`. |
| `plot_manager.py` | All Matplotlib logic. Avoids GUI bloat. |
| `data_loader.py` | Results loading / pass-fail / plot-column classification / history — shared by the engine, exporters, and GUI; headless, no GUI deps. |
| `spectrum.py` | `amplitude_spectrum()` — the one FFT, behind the Plots tab's Spectrum view, the dashboard cell and `type: spectrum` report plots. Headless. |
| `overlay_style.py` | `OverlayStyle` — the waveform overlays' colour / line-style / legend policy, shared by the figures and their TeX export. Headless. |
| `overlay_data.py` | The waveform overlays' data: CSV reader, shared cache, `load_overlay()` → `OverlayData` (curves after equations / FFT / Bode, limits). Read by the figures, the TeX export, reports and the plugin context. Headless, thread-safe. |
| `buses.py` | Buses among the captured signals: found by name, `buses:` settings, automatic format, decoding, value texts. Headless, no matplotlib. |
| `plot_data.py` | What the yield matrix, correlation heatmap, tornado and fail breakdown show, computed once for the figure and the TeX. Headless. |
| `bode.py` | `continuous_phase()` — the unwrapped Bode phase, drawn by the figure and the TeX export. Headless. |
| `reports.py` | Vocabulary for the datasheet's `reports:` block: `PlotSpec` / `ReportsConfig` and the `PLOT_TYPES` registry. |
| `report_service.py` | Renders that block headlessly to `out/reports/<timestamp>/` — the single path behind `--reports`, the GUI button and the one-click PDF (`config=pdf_only_config()`). |
| `cli.py` | Entry point for headless execution or launching the GUI (`run_gui()` → Qt app). |

### Toolkit-agnostic GUI-support layer (`chipify/uikit/`)

```
uikit/                      – NO GUI-toolkit imports; unit-testable headlessly
├── state.py                – AppState (single source of truth) + Signal pub/sub
├── services/
│   ├── equation_service.py – apply_scalar_equations, apply_transient_equations (via SafeEvaluator)
│   ├── measurements.py     – measurement_rows / equation_rows / worst_cases / error_rows / design_points (PASS/FAIL/ERROR stats; shared by GUI + analyzer + md/pdf exports)
│   ├── transient_loader.py – resolve_analysis_dir, list_analysis_signals, load_analysis_df,
│   │                         list_kind_signals, run_pass_map / run_group_map (waveform grouping)
│   ├── hover_bubble.py     – the tooltip bubble + fmt_value, shared by both hover managers
│   ├── scatter_hover.py    – matplotlib scatter hover/click manager
│   ├── curve_hover.py      – waveform-curve hover: nearest-curve hit test, blitted tooltip + highlight
│   ├── netlist_export.py   – per-sample SPICE netlist rendering (pure)
│   ├── schematic_preview.py – the Schematic tab's testbench list, hierarchy and nets (cached), SVG export
│   ├── net_probe.py        – nets picked in the Schematic tab: hit test, datasheet entries, CSV columns
│   ├── yaml_editor_service.py – get_params_dict, get_tests_dict, ParamForm + param_form_from_yaml /
│   │                         param_form_to_yaml (parameter rows), sync_form_to_yaml
│   └── plugin_context.py   – PluginContext facade handed to tab plugins (see PLUGINS.md)
└── widgets/
    └── yaml_dumper.py      – QuotedString, FlowDict + inline-list YAML representers
```

### Qt GUI Package (`chipify/gui_qt/`)

```
gui_qt/
├── app.py                  – QApplication bootstrap + main() (the `chipify` GUI entry point)
├── main_window.py          – QMainWindow shell: left control panel + QTabWidget + status bar
├── theme.py                – night/dark/light palettes → QSS + QPalette; plot_theme()
├── controllers/            – simulation_controller, history_controller (Qt signals, no after())
├── workers/sim_worker.py   – QThread worker emitting queued progress/chunk/finished signals
├── services/               – throttle, canvas_menu (QMenu), figure_export, latex_export,
│                             overlay_loader / schematic_loader (worker threads),
│                             overlay_plot (load, draw and hover of one overlay on a canvas)
├── tabs/                   – editor / schematic / measurements / histogram / analytics / plots / equations
└── widgets/                – settings_dialog, run_annotation_dialog, mpl_canvas, helpers,
                              param_rows + flow_layout (Sweep Parameters tab), reports_panel,
                              probe_panel (waveforms of the nets picked in the Schematic tab)
```

Plugins: the Qt GUI loads `QtTabPlugin`s; legacy Tk `TabPlugin`s are detected and skipped with a warning (`plugin_loader.warn_unsupported_tab_plugins()`).

### Tests (`tests/`)

| File | Covers |
|---|---|
| `test_expression.py` | SafeEvaluator sandbox, helpers, SPICE sanitization, security |
| `test_util_range_dsl.py` | `_parse_range_dsl` whitelist, `validate_parameters` |
| `test_parameter_forms.py` | the parameter mapping form: role, inclusive step, points, errors, `design_params` |
| `test_result_aliases.py` | measurement and signal aliases: schema, capture lines, CSV columns, engine lookups, collisions |
| `test_design_points.py` | yield per design point: service, PDF page, Markdown table |
| `test_equation_service.py` | apply_scalar/transient equations, NaN propagation |
| `test_yaml_editor_service.py` | get_params_dict, get_tests_dict, parameter rows ↔ YAML, sync_form_to_yaml |
| `test_data_loader_history.py` | `data_loader.list_history_runs` |
| `test_netlist_export.py` | per-sample netlist rendering (pure logic) |
| `test_plugin_context.py` | `PluginContext` facade, JSON-serialization |
| `test_gui_qt_smoke.py` | Qt GUI smoke tests (offscreen): window, tabs, themes, worker, plugins |
| `test_measurements_errors.py` | Per-testbench error scoping, ERROR status, `error_rows`, lost-batch rows |
| `test_curve_hover.py` | Waveform-curve hover: nearest-curve hit test, tooltip text, redraw lifecycle |
| `test_xschem.py` | xschem netlisting (missing symbols), the preview's SVG export, netlist and hierarchy tree |
| `test_schematic_preview.py` / `test_schematic_tab.py` | Schematic tab: testbench list, tree cache, when xschem runs, messages, picture and tree, picking, capturing and plotting nets |
| `test_net_probe.py` | Net picking without Qt: hit test, analyses of a testbench, spellings of a signal, CSV columns |
| `test_buses.py` | Bus names, settings, decoding, automatic format, value texts |
| `test_bus_display.py` | Stacked plots: lanes, PNG/SVG/TeX, hover, reports, the bus menu, the same choice in every view |
| `test_complete_deck.py` | The `save` lines chipify adds, quoted bus bits, the `.raw` lookup of node voltages |

---

## 3. Critical Technical Constraints (DO NOT REVERT)

### Process Management & Abort System (`simulator.py`)
*   Do **NOT** use `ProcessPoolExecutor`, `Manager().Event()`, or signals to stop simulations. They fail to kill underlying Ngspice C-processes and cause RAM leaks.
*   **The Fix:** File-based abort flag at `FAST_TMP/abort.flag` (`/tmp/sim_work/abort.flag`). The worker loop polls `os.path.exists(flag)` every 0.1 s; if found, it executes a hard `process.kill()`. GUI stop button → `simulation_controller.stop_simulation()` → `simulator.abort_simulation()`.
*   **Orphaned workers:** `abort.is_aborted()` is also true in a worker whose chipify process died (`abort.parent_gone()`, via `multiprocessing.parent_process()`, which tracks the creating process for spawn and forkserver alike). A killed CLI therefore stops its workers through the same poll-and-kill path as the abort flag, and `simulate_case_batch` starts no further case once aborted. No signals involved.
*   **Lost tasks:** `Pool` replaces a worker that dies abruptly but never resolves the task it was running, so that AsyncResult stays unready forever. Each worker writes its process name into a claim file per batch (`FAST_TMP/claims_*/batch_<i>`), and `simulator._LostBatchDetector` turns unready batches whose claimant has left `multiprocessing.active_children()` into `WORKER_LOST` rows. After a lost task the pool must be `terminate()`d, never `close()`d: a closed pool waits for its task cache to drain, so `join()` would never return.
*   **A run's record starts before its first case** (`run_store.begin_run`, called by `run_sim` once the netlists exist): the sidecar with `"complete": false`, `planned_runs`, the datasheet copy, the templates archive and the journal `history/run_<ts>.rows.jsonl`, one line per finished worker batch (`{"t": <unix time>, "rows": [...]}`, flushed and fsynced). `run_store.save_run` completes the same record (`df.attrs["run_ts"]`) and deletes the journal. History listings only glob `run_*.csv`, which is what keeps an unfinished run out of the GUI's history and `--report-only`; never give a journal or snapshot a `.csv` name. `--resume` (`run_store.find_unfinished`) only takes the datasheet's newest run, refuses another datasheet hash, case count or engine set (run ids are positions in `generate_cases`), reuses the archived templates and the result-shaping settings (everything but `num_cores`, `chunk_size`, `process_start_method`), and reruns only missing cases and `WORKER_LOST` rows. A record or journal that cannot be written disables resuming, never the sweep. A `--batch` (not `--report-only`) keeps `<out>/batches/batch_<ts>.json` (`run_store.BatchRecord`: each datasheet `pending`/`running`/`done` with its history run/`failed`, replaced atomically after every change, `complete` once the loop ends, also when datasheets failed); `--batch DIR --resume` takes the newest record of that folder only if it is not complete, loads `done` datasheets from their recorded run and resumes the others' unfinished runs.
*   **A run's settings are pinned in its workers.** `run_sim` takes the config once (plus the CLI's `--cores` / `--timeout` as `overrides`), keeps `app_config.RUN_KEYS` with the resolved worker count, chunk size, start method and timeout, and sends that dict with every batch; `simulate_case_batch` pins it with `app_config.set_run_overrides()` for the batch, so every `load_config()` in a worker (the per-case timeout, the VACASK engine's binary and paths) returns the run's values. Workers read the config per case, so without the pin an override never reached them and a `settings.json` edit changed a running sweep. Never pin in the parent process: in the GUI the settings dialog reads the config and would save pinned values back into `settings.json`. The one exception is `simulator.run_case` (the CLI's `--case`), which simulates in its own process and pins only for that case.
*   **`--preflight` and `--case` write no history** (`simulator.preflight`, `simulator.run_case`): they reuse case generation, engine resolution and netlisting, never start a pool, and `run_case` passes `keep_dir` to `_simulate_single_case`, which saves each deck exactly as handed to `engine.run()` (the text the simulator runs) and the engine's log via `run_log_tail`, so the engine API stays as it is. After a sweep with failing cases the CLI prints the `--case` command of the first one (`cli._print_replay`), which names the run's `history/run_<ts>.datasheet.yaml` and `run_<ts>_templates/`: renaming them, or limiting `-c` to the input folder, breaks the commands already printed.
*   **ngspice's `-r` is a file of its own (`FAST_TMP/sim_<pid>.raw`), never `/dev/null`.** After a deck that does not `quit`, ngspice deletes the `-r` path if its file position is 0, which it always is for `/dev/null`; as root that deleted the device (GitHub issue #4). Dropping `-r` is no way out: ngspice before version 41 then exits 1 after a deck that simulates only in `.control` and does not `quit`. `VacaskSimulator.run` links the files of `FAST_TMP` into its own folder and takes the first `.raw` there as its output, so it leaves out every `.raw`.

### Scalar capture: chipify owns the `MY_DATA:` line (`simulator.py`)
*   ngspice scalar measurements come back on a single `MY_DATA:` **stdout** line. **Do not hand-write `echo MY_DATA:` in a testbench** — `NgspiceSimulator._finalize_netlist` (called by `generate_test_template`) auto-injects it from the datasheet's `value_lst` (`echo MY_DATA:$&<key0> $&<key1> …`, in order) via `_inject_capture`, and strips any stale hand-written one so only chipify's survives.
*   **Anchors are whole lines** (`ngspice._RE_CONTROL` / `_RE_ENDC` / `_RE_QUIT`): `.control`, `.endc` and `quit`/`exit` count only as their own lines, optionally behind the `* {{ NL }}` prefix testbenches use to hide a command from xschem's own simulation. Matching plain text made a comment mentioning `.control` the anchor.
*   **The contract:** each scalar key under `tests.<tb>` must name an ngspice vector the testbench defines with `let`/`meas` — `$&<key>` has to resolve (the key is `Value.source`; an `alias:` only renames the result, see "Result names" below). The run side parses the same line positionally back into `value_lst`, so chipify controls both ends and the order can't drift. Waveforms work the same way: declare `transient/dc/ac/noise_signals` and chipify injects the `wrdata`/`setplot` capture (`analyses.py`).
*   Vacask is unaffected — it extracts scalars from the `.raw` file (named `meas` results / `measure:` exprs) or its own `printf "MY_DATA: …"`.
*   **Imported netlists (`source: netlist` key):** a testbench may set `source: netlist` (default `xschem`) to load an existing deck at `tb/<tb_path><engine.netlist_ext>` (`.spice`/`.sim`, via `safe_tb_file`) instead of netlisting a `.sch` via xschem. The ngspice path runs the imported deck through the same `_finalize_netlist`, so managed capture is identical; vacask reads the `.sim` verbatim and captures from the `.raw` as usual. `--templates-dir` still short-circuits before the engine, so it overrides `source: netlist`.

### Xschem netlists with missing symbols (`engines/xschem.py`)
*   `run_xschem` rejects a SPICE netlist containing xschem's `* <inst> - <sym> IS MISSING !!!!` comment (`missing_symbols`), which fails that testbench via `template_error`. The exit code cannot be used: xschem 3.4.8RC returns rc=10 for clean schematics too. `--spectre` netlists drop a missing instance with no marker, so the VACASK xschem path is not covered.

### Schematic preview (`engines/xschem.py`, `uikit/services/schematic_preview.py`, `gui_qt/tabs/schematic_tab.py`)
*   **Export with `xschem -q -x --command "xschem print svg {<file>} 40000 28000"`, never `--svg --plotfile`.** Headless xschem has no window to zoom to fit, so `--svg` exports its default 1000×700 view at the origin; a schematic's objects sit at negative coordinates and the picture comes out empty (rc 0, no message). `--tcl "set dark_colorscheme 0|1"` picks xschem's light or dark colours (`theme.is_light`). An export without any drawing element is an error.
*   **The canvas is 40000×28000 (`SVG_CANVAS`), not the automatic `0 0`.** QtSvg cuts font sizes to whole pixels: on the automatic 1000×700 canvas labels are up to 43 % too small, and on a large sheet they reach size 0, which Qt draws oversized.
*   **`screen_lines` rewrites the line widths.** Headless xschem writes `stroke-width: 0.24` whatever the canvas: nearly invisible at 1000×700, gone at `SVG_CANVAS`. Wires become 1.5 px and buses 3 px at every zoom (`vector-effect: non-scaling-stroke`). Buses have their width inline and dashes are in canvas units, so the stylesheet alone is not enough. Both elements get their layer's whole pen inline: before Qt 6.10, one stroke property on an element hides the stylesheet's others (colour included), and it is not drawn.
*   **The preview's xschem calls get their own `USER_CONF_DIR`** (`_private_conf_tcl`): every xschem call, headless ones too, puts its schematic on the *Open recent* list in `~/.xschem` (10 entries). `run_xschem` still does.
*   **The tree comes from a SPICE-mode netlist** (`hierarchy_netlist`, `schematic_tree`), whatever the testbench's engine: xschem writes `** sch_path: <.sch>` first and before every `.subckt` it netlists from a schematic. Only those cells are children: PDK devices are `X` instances too, of model-library cells. xschem also netlists a cell whose instance it leaves out (`spice_ignore=true`, the schematic beside its extracted twin); it is in the tree with `simulated=False`, so every `sch_path` is. Spectre netlists write `// sch_path:` and drop missing instances without a marker.
*   **Every xschem call goes through `_run_xschem_process`** (cwd = `PROJECT_ROOT`, stdin closed, timeout, kill). `run_xschem` passes the simulation's abort flag; the preview passes its own cancel event and **never reads the abort flag**, so *Stop Simulation* does not blank it. The preview writes into `FAST_TMP/schematic_preview/`, which `run_xschem`'s scan of the direct entries of `FAST_TMP` never sees, and never through `run_xschem` (it would share `FAST_TMP/<stem>.spice` with a run).
*   **The tab runs xschem only when shown.** Unlike the plot tabs it does not draw in the never-shown window under construction, which would start xschem at startup. A datasheet or theme change reloads it when visible and marks it stale otherwise; tests call `reload()` directly. Jobs run on their own single-thread pool (`schematic_loader`, on a `SingleThreadPool` of `gui_qt/services/worker_pool.py`), so a slow netlist never holds up other loads.
*   **QtSvg is optional at runtime**: it is in PySide6-Essentials, but some builds lack Qt's SVG library (MSYS2: "DLL load failed"). Only `schematic_tab.svg_classes()` imports it, and the tab shows a message without it; its picture tests skip there.
*   The SVG is not cached (an export takes about 0.1 s; a `.sch`-keyed cache would miss `.sym` edits). The tree is cached under the stat signature of every schematic in it and the `.sym` beside it; *Refresh* rebuilds it for `xschemrc` or library edits.
*   **On show and on `QEvent.WindowActivate` the tab asks `schematic_preview.changed`** and redraws only if a file changed. The check runs on the worker: a stat takes 4 to 8 ms on a Docker-mounted project. A failed netlist drops the cached tree, so it is not retried on every window switch. A reload of the same testbench keeps the schematic, the zoom and the open branches.

### Nets in the Schematic tab (`engines/xschem.py`, `uikit/services/net_probe.py`, `gui_qt/tabs/schematic_tab.py`)
*   **Net names come from xschem's connectivity** (`resolved_net` on the sheet opened from the testbench, `sheet_nets`), never from the `lab=` text of the `.sch`, which can be out of date. The resolved name (`x1.tail`, `net1`) is a net's identity: it is what the simulator calls it and what keeps a selection across sheets.
*   **The picture's area is explicit.** `export_svg` prints xschem's bounding box plus a margin and returns that area; `sheet_nets` places the wires with it. It cannot be computed on the descended sheet: below the top level xschem fills in some texts and its bounding box differs.
*   **Tcl for xschem runs inside a `proc`.** xschem's own scripts share the global variables and overwrote one named `path`. `wire_coord` returns nothing for wire 0 (3.4.8RC); `_first_wire` reads it from the file.
*   **Only nets of the netlist can be captured** (`NetlistNets`): xschem also names the net of an open pin and of a device it left out, and one unknown vector costs a run its whole capture.
*   **The run's CSV columns are the proof that a net was recorded** (`net_probe.recorded_columns`), not `current_stim`: a loaded run is read with the current datasheet, which lists nets added after it.
*   Capturing goes through `editor_tab.set_signal`, an unsaved edit like a typed one; *Run* saves it. The Raw view's text is written anew from the data, so its comments are lost.
*   `load_overlay(testbench=…)` reads one testbench's files: two testbenches can both record `v(out)`.

### Captured signals and the deck's `save` (`complete_deck`)
*   One `save` in a deck drops every other vector, and `wrdata` writes nothing when one of its vectors is missing. The engine's `complete_deck` therefore adds a `save` for captured nets the deck does not save. A deck without any `save`, or with `save all`, stays byte-identical: a first `save` would drop everything else, and VACASK's `save all` only counts while it stands alone.
*   It runs on the **rendered** deck (the worker and the netlist export), never on the template: testbenches keep a second control block inside a Jinja `if False` block, whose `save` would count.
*   It adds only nets the deck's own capture lines name, so the export of an older run stays the deck that ran.
*   ngspice takes `<` for a redirection and stops at `v(d[3])`: `analyses.ngspice_vector` quotes such names in every command. VACASK separates levels with a colon and is case-sensitive, which is why a captured net keeps the schematic's case.

### Safe Expression Evaluation (`expression.py`)
*   **Never** call Python `eval()`, `exec()`, or `df.eval(engine='python')` directly in user-facing code.
*   **The Fix:** Route all expression evaluation through `SafeEvaluator` (module-level singleton: `from chipify.expression import default_evaluator`). It blocks `__import__`, `open`, `exec`, and dunder attribute access via `asteval`.
*   **Never cast measure data to float.** AC vectors are complex: `evaluate_spice_measure` and the `db`/`first`/`last` helpers keep them complex (`expression._numeric`), and a measure result that is still complex raises `ExpressionError` (`_real_result`). The float cast kept only the real part, with nothing but a numpy ComplexWarning.

### YAML Range Parsing (`schema.py`)
*   **Never** use `str.replace("range(","")` or raw `eval()` to expand YAML range strings.
*   **The Fix:** `_parse_range_dsl(value)` uses `ast.parse` + an allowlist (`range`, `linspace`, `logspace`) with constant-only arguments. Any other node raises `SchemaError`.
*   **One expansion per parameter:** `schema.expand_parameter(name, raw) -> (values, role)` handles every form (list, scalar, DSL string, mapping) for the loader and for the editor's value preview, so the preview shows what a run sweeps. The mapping form holds exactly one of `values`, `from/to/step`, `from/to/points` (`scale: lin|log`) plus an optional `role: condition|design`; numbers go through `float()` because PyYAML reads `1e-6` (no dot) as a string. `step` includes `to` (relative tolerance 1e-9), values are rounded to 12 significant digits and stay `int` when from, to and step are whole; `points` with `scale: log` is `np.geomspace` over the bounds as values, not exponents. The count is checked against `MAX_PARAM_VALUES` before any value is built, so a mistyped step fails at once instead of building a huge list on a keystroke.
*   `stim.params` stays `name -> list` (so `generate_cases`, the Jinja render and every reader are unchanged); the roles live in `Stimuli.design_params`. `Stimuli._load_from_yaml` copies the validated attributes one by one, so a new attribute must be copied there too.

### Matplotlib Ghosting (`plot_manager.py`)
*   When drawing plots with colorbars, calling `ax.clear()` leaves ghost colorbars stacking up.
*   **The Fix:** Always use `fig.clf()` then `ax = fig.add_subplot(111)` when switching plot modes.

### Sweep vs Output Column Separation
*   The "Corner Yield Matrix" requires discrete inputs. Mixing continuous output columns causes a pivot table crash.
*   **The Fix:** `data_loader.compute_plot_cols()` returns a typed `PlotColumns` dataclass separating `sweep_params` from numeric output columns. `data_loader.valid_rows(df)` is the single filter for `sim_error == 'None'`.

### No vacuous plans
*   `validate_datasheet` rejects a block of the wrong type (`_mapping_block`, list-valued limits, string-valued `*_signals`, non-mapping `measure:`); it used to skip them, so a list under `tests:` became an empty plan. Empty (`null`) blocks still load, because a datasheet is built up in the GUI.
*   `run_sim` refuses a plan with no testbench, or a testbench with no measurement, `measure:` or signals (`_check_executable_plan`): every case of such a plan comes back without a verdict column, and `global_pass` reads that as passed.
*   It also refuses to dispatch when *no* testbench could be netlisted (`_check_any_netlist`). One failed testbench still fails only its own rows; the rule only stops a run whose every case is a foregone failure.

### One results column per name (`schema._check_result_columns`)
*   Results are stored by name alone (`sample[name]` per run), so `validate_datasheet` rejects a measurement (value or `measure:` entry) declared by two testbenches, a measurement named like an input parameter, and any datasheet name equal to a column chipify writes itself (`data_loader.RESERVED_COLUMNS`, `<tb>__error`, `<tb>_overall_pass`, `<measurement>_pass`). A shared column let one testbench overwrite another's value while the error scope still pointed at the first.
*   The check runs on chipify's names (aliases included) and also rejects two values of one testbench stored under one name (`gain: {alias: x}` next to `x:`). Two testbenches measuring the same testbench name are fine once one of them has an alias.

### Result names: alias vs testbench name (`util.Value`, `analyses.Analysis`)
*   A measurement's YAML key is the testbench's name for it; `alias:` is the name chipify gives it. A captured signal is `v(out)` or `{signal: v(in), alias: vin}`. `Value.name` / `Analysis.signals` are chipify's names, `Value.source` / `Analysis.sources` the testbench's (equal without an alias).
*   **Only the engines read the testbench names:** the ngspice `MY_DATA` echo (`$&<source>`), the `wrdata`/`let` capture lines, the VACASK `.raw` lookups. Everything else uses chipify's names: result columns and verdicts, specs, equations, plots, reports, and the waveform CSV columns (`persist_to_csv` writes `signals`). Never key a result by `source` outside an engine, and never ask a simulator for `name`.
*   A `measure:` entry is either its own result (a value chipify computes, keyed by its own name, no alias) or, when it is named like a measurement's testbench name, the definition of that measurement (the VACASK `.raw` path, `vacask._vacask_extract_results` step 2). The alias then renames the result as usual, and the entry is neither evaluated again (`simulator._eval_scalar_measures`) nor counted as a column (`_check_result_columns`, the Reports tab's names).
*   An alias renames a result's column, so runs saved before the alias keep the old column name.

### Error Handling in DataFrames
Errors are recorded at **two scopes**, because a datasheet can hold several testbenches and one of them failing must not invalidate the others.

*   **Per testbench** — `<tb_path>__error` (`data_loader.TB_ERROR_SUFFIX`), written by `simulator._record_error`. `'None'` when that testbench succeeded. This is the authoritative scope for anything measurement-related.
*   **Per row** — `sim_error` is the roll-up of every testbench failure in that run (accumulated, `' | '`-joined), used for run-level yield and plotting.

Which filter to use:

*   `data_loader.valid_rows(df)` — row-level. Only for plotting and yield: it keeps a row only when *every* testbench in it succeeded.
*   `data_loader.measurement_ok_mask(df, tb_path, name)` — per measurement. Required for measurement statistics. Also excludes NaN values, so an engine that silently fails to resolve a signal is caught.
*   Both fall back to `sim_error` when the per-testbench column is absent, so pre-existing history CSVs keep loading.

**Never compute measurement statistics from a `valid_rows`-filtered frame.** A testbench that fails in every corner sets `sim_error` on every row, `valid_rows` then returns *nothing*, and `Series([]).all()` is vacuously `True` — which is exactly how a completely failed run used to report `PASS` with blank statistics. `uikit/services/measurements.py` takes the **full** frame and scopes validity itself; `measurement_rows`, `worst_cases` and `error_rows` are the single implementation shared by the Qt tab, `analyzer.py`, `md_export.py` and `pdf_export.py`.

A measurement's status is `PASS` / `FAIL` / `ERROR` (`measurements.STATUS_*`). `ERROR` means at least one run produced no trustworthy value at all — a different problem from an out-of-spec `FAIL`, and never reported as `PASS`.

**Plots follow the same rule.** `data_loader.plot_rows(df, stim, columns)` returns the rows usable for the measurements being plotted; an empty `columns` means no constraint. `plot_manager.draw_histogram` / `draw_adv_plot` take the **full** frame and scope it themselves (`_adv_plot_columns` maps each mode to the measurements it plots), so tabs must not pre-filter — passing a `valid_rows` frame blanked every chart as soon as any testbench failed.

Yield *visualisations* use `data_loader.effective_pass(df)`, not `global_pass`: `global_pass` ANDs every testbench, so one permanently broken testbench drives it false everywhere and flattens the Corner Yield Matrix to 0 %. `effective_pass` ignores the testbenches that errored in a row (NaN when none ran, so those rows drop out of a `mean`), and the matrix names the excluded testbenches in its title. `global_pass` remains correct for run-level yield counts.

`run_sim` returns `None` **only** on user abort; every other failure raises, so callers must report it rather than mistake it for a cancellation.

A run reloaded from history (`HistoryController.on_select`, `cli._load_finished_run`) goes through `data_loader.regrade(df, stim)`: every view prints the datasheet's *current* limits, so the saved `<name>_pass` / `<tb>_overall_pass` flags are recomputed with `Value.isPass` against them. No datasheet snapshot is stored with a run, so "the verdict at the time" cannot be reconstructed.

A declared analysis (`transient/dc/ac_signals`) that produced no waveform CSV is a **testbench error** (`CAPTURE_ERROR`, recorded through `_record_error`), not only the `<tb>__<kind>_capture` diagnostic note: as a note alone it left `sim_error` `'None'` and the run passing with its curves missing. Engines name the cause through `BaseSimulator.capture_error(kind)`; the VACASK writers raise `analyses.CaptureError` for a declared signal missing from the `.raw` and never substitute zeros.

### Auto-generated reports (`reports.py` + `report_service.py`)
*   The datasheet's optional `reports:` block declares which figures and reports a run should produce; `schema._validate_reports` turns it into a `ReportsConfig` on `Stimuli.reports`, exactly as `equations:` becomes `Stimuli.equations`.
*   `PLOT_TYPES` in `reports.py` is the **single registry** the validator, the renderer and the tests read. Adding a plot type is one entry — a type that is not in the render matrix fails `test_registry_and_test_matrix_stay_in_step`.
*   `report_service.generate_reports` is headless: figures come from the same `PlotManager` entry points the tabs use, drawn on a `FigureCanvasAgg`; images are written by the `ExporterPlugin` registry (so a user exporter is a usable `formats:` value), and PDF / Markdown / LaTeX delegate to the existing generators. **No plotting code lives in the service.**
*   Each plot is rendered under its own guard: a spec naming a missing measurement, or a waveform directory that was never produced, records a warning in `ReportResult.warnings` and the remaining plots still render. `latex` is only honoured for the types whose `PlotType.supports_latex` is true.
*   Output goes to `out/reports/<timestamp>/` with an `out/reports/.latest` pointer — the convention `simulator.write_analysis_pointers` uses for analysis data.
*   Opt-in: `chipify-cli --reports`, or the GUI's *Generate Reports* button (which works on whatever run is loaded, including one picked from history).

### Loaded results keep their datasheet
*   `Stimuli.yaml_path` records the file a plan was parsed from. `MainWindow._run_report_job` and `reapply_equations` use the loaded stim's path (`_results_yaml_path`), not the datasheet combo: the combo can change without a reload (the ↺ rescan resets it), and a report once paired the selected datasheet's path with another run's tests.
*   Selecting a datasheet (`_on_datasheet_changed`, `set_active_datasheet`) clears the results and loads that datasheet's newest run, so the tabs never show one datasheet's run under another's name.

### One report path, one run-selection, one formatter
*   `report_service.generate_reports(..., config=...)` overrides the datasheet's block. That override *is* the one-click PDF: `MainWindow` has a single `_run_report_job` helper and no separate `export_pdf`, so both write to `out/reports/<timestamp>/` and share the guard / status / dialog handling. A PDF must never land loose in `out/reports/` again.
*   `transient_loader.select_run_ids(df, mode, n=, custom=)` owns run selection for the Plots tab, the dashboard cell **and** a datasheet's `runs:` key, including the padding. There is **no run cap**: "First N" with N = 1200 draws 1200 runs (a cap of 500 once cut larger selections silently); the GUI keeps large overlays usable by loading and drawing them off the critical path (below), not by dropping runs. Canonical modes are `all_valid` / `failing` / `first` / `custom`; `RUN_MODE_LABELS` maps the GUI labels onto them and `schema._validate_reports` validates `runs:` against the same vocabulary, so the datasheet and the GUI cannot disagree about which runs a plot covers.
*   `measurements.fmt_eng` is the engineering-unit formatter shared by the Markdown and PDF reports (`373.5 m`, `2.686 G`). `measurements.fmt_value` stays the plain 4-digit form for the GUI table and for **dimensionless** quantities — Cpk must never be rendered as `380 m`.
*   `plot_manager.param_plugin_modes()` is the one home for the plugin-mode lookup the Analytics tab and the dashboard cell both need.
*   `tests/test_no_duplicate_functions.py` fails on any module-level function name defined in two files, with an `_ALLOWED` map carrying the reason for each deliberate exception (`main`, `fmt_value`) — the audit is re-run by the suite rather than by hand.

### Batch runs and the combined report (`cli.py`, `report_service.generate_batch_report`)
*   `--batch` gives every datasheet its own output root, `out/<stem>/`: results, `history/`, `analysis_data/` (via `run_sim(out_dir=…)` and `write_analysis_pointers(…, out_dir)`) and `reports/`. Run ids restart at `000000` for every run, so a shared waveform folder let two datasheets on one testbench read each other's curves without any error. Waveforms always live under the run's own output root.
*   Sidecars store `analysis_dirs` relative to that root (`run_meta.output_root`). `run_meta.analysis_dirs_for` resolves them (old absolute paths still work), and `data_loader.load_csv` restores them into `df.attrs`, so a reloaded history run finds its own waveforms rather than the `.latest` pointer's.
*   Recorded directories are authoritative: `transient_loader.resolve_analysis_dir` returns `""` when the run recorded its waveform directories but the one for that kind is missing or was never captured. The `.latest` / newest-subdir guesses are only for runs that recorded none.
*   The combined PDF is a summary page followed by the datasheets' own report PDFs, merged with pypdf (`pdf_export.generate_batch_pdf`): **nothing is rendered twice**. The summary is laid out before it is drawn, so its page count, and with it every section's start page, is known up front. A datasheet whose `reports:` block asks for no PDF gets one rendered in a scratch dir for the combined report only; its own outputs stay exactly as declared.
*   Summary numbers come from `result_summary` / `measurement_rows`, the same as each datasheet's cover. `--report-only` rebuilds everything from each datasheet's newest `history/run_*.csv`.
*   **Exit codes** (`cli.EXIT_*`): 1 when a datasheet could not be run, loaded or checked, 2 is argparse's. Results reach the exit code only with `--strict` (`cli._strict_exit_code`): 4 when a case has a `sim_error`, else 3 when a case is not `global_pass` or the run has no cases, from the same `result_summary` counts the summary line prints; 1 outranks both. Keep it opt-in: a Monte Carlo datasheet is often meant to fail samples, and judging by default would turn such batches red.
*   The CLI pins matplotlib's Agg backend at the top of `main()`: `pdf_export` draws through pyplot, which picks QtAgg when a display and PySide6 are present and then hangs a headless run.

### The PDF contains exactly the configured plots
*   `report_service.render_spec(spec, df, stim, out_root=…, theme=…, figsize=…)` is the public renderer for one plot spec. `pdf_export._add_report_plots` calls it once per entry in `reports: plots:` and gives each its own page — the renderers all `fig.clf()`, so they cannot share one.
*   `reports: plots_per_page: 2` stacks two plots per portrait page at reduced height. Because the renderers cannot share a figure, each plot is drawn on its own A4-wide figure of `_SLOT_H` inches, saved as a one-page PDF, and placed onto the page with pypdf after the report is closed (`_place_slots`): vector throughout, never rasterised. Without pypdf it falls back to one plot per page with a warning.
*   With a `plots:` list the report's figure pages are **exactly** those plots; `_add_histograms` / `_add_correlation` only run when nothing is declared. `generate_pdf_report(reports_config=…, out_root=…)` takes the effective config so a PDF-only run still gets the automatic sections.
*   Pages are written inside `exporters._white_bg.white_background(fig)` — the same re-skin the PNG/SVG exporters apply. `PdfPages.savefig` bypasses `save_with_white_bg`, so without it the report embedded the dark on-screen palette while the exported image of the same plot came out light.
*   Plot pages are **portrait A4** like every other page. The renderers lay out for their own proportions, so `_fit_axes_to_band` remaps the union of their axes into `_PLOT_BAND` — proportionally, which keeps the Bode magnitude/phase pair stacked and a colorbar beside its heatmap. Letting a plot fill the sheet would stretch it into a tall strip.
*   Pages carry the standard `_page_header` banner. `white_background(fig, axes=…)` takes the plot axes only, so the re-skin does not white out the banner.

### One histogram, every output format
*   `reports.histogram_options(spec)` is the single place a histogram's `fit` / `group` / `bins` / `zoom` are resolved, and `reports.histogram_spec_for(stim, param)` finds the datasheet's spec for a measurement. Both the standalone figure (`report_service`) and the PDF report page (`pdf_export._add_histograms`) go through them, so a measurement cannot render differently in two formats.
*   `pdf_export` no longer has its own histogram implementation. It draws through `PlotManager.draw_histogram` with `plot_manager.PRINT_THEME` and `tight=False` (its axes are placed by hand, so `tight_layout` would move them), then `_finish_pdf_hist` applies the page's type scale, pins the legend left and adds the μ/σ/Cpk badge. The old `_draw_hist_ax` — which hardcoded `bins="auto"`, no grouping and an always-on zoom — is gone.
*   **`zoom` defaults to True for report figures.** A spec far wider than the spread (a ±10 mV limit on a 60 µV distribution) otherwise collapses every bar into a sliver against a spec-width axis. The PDF always behaved this way; the default makes every format agree. Set `zoom: false` in the plot spec to see distant spec lines instead.

### Equations panel edits
*   The table is a staging area that `▶ Apply` persists — but **removing a row saves immediately**, because a deletion left pending was reverted by the next `reload()` and looked like "I cannot delete this". Add/edit still need Apply.
*   `_dirty` tracks hand edits (`itemChanged`, suppressed while `_loading`), so a `reload()` that drops unsaved work says so rather than reverting silently. `_apply()` returns a bool so a removal knows whether it actually persisted.
*   **Equations only add columns.** `equation_service.apply_scalar_equations` refuses an equation whose name is already a column of the frame (measurement, input, bookkeeping, earlier equation): a replaced measurement kept its simulated pass flags. `MainWindow.reapply_equations` therefore drops the previous `derived_cols` before re-applying, which is exactly the frame as simulated; a removed or newly failing equation would otherwise keep its old column.

### Unsaved datasheet edits (`gui_qt/tabs/editor_tab.py`)
*   Loading a datasheet rereads the file, so `MainWindow._on_datasheet_changed` and **New…** call `editor_tab.confirm_unsaved_changes()` first (Save / Discard / Cancel; Cancel puts the selector back on the open datasheet).
*   `has_unsaved_changes()` compares the visible view (form data or raw text) with `_clean_snapshot`, **not** with the file: the form's own round trip changes untouched values (`1.0e-14` comes back as the string `'1e-14'`, a bound written `2.1e9` as a float), which flagged real datasheets as edited right after loading.
*   **Every path that writes the datasheet or reloads it calls `_mark_clean()`** (load, `_save`, `set_document_key`, `autosave_for_run`), and a Form/Raw switch re-baselines only when the editor was clean before it. A new writer without it makes the prompt fire after a save.
*   `autosave_for_run` (the save before a GUI run) writes only when `has_unsaved_changes()` is True. Comparing "what Save would write" with the file rewrote untouched datasheets on every Run because of that same round trip, dropping comments and turning `1.0e-14` into a string.
*   **Every part of the form hands back what it loaded until it is edited.** A parameter row (`param_rows.ParamRow.get()`) returns its loaded YAML value while its fields still show it (`ParamForm` equality), so `range(10)` is not rewritten as a mapping and `1.0e-14` stays a float; untouched signal rows write the entries they came from. A new form field must keep that property.

### The Datasheet Editor's tabs (`gui_qt/tabs/editor_tab.py`)
*   Form view = description + `QTabWidget`: **Sweep Parameters**, **Testbenches**, **Equations** (the `EquationsTab` panel, still persisting itself on Apply because Apply also recomputes derived columns), **Reports** (`widgets/reports_panel.ReportsPanel`). Raw YAML replaces all four, so a Raw→Form switch reloads the Equations and Reports tabs as well as the form.
*   Parameter rows (`widgets/param_rows.py`): role, type (List / Step / Linear / Logarithmic; Expression only for a stored value no type can show), the type's fields and a preview from `schema.expand_parameter`. The conversions are `yaml_editor_service.param_form_from_yaml` / `param_form_to_yaml`; a condition with a List writes a plain list, everything else a `FlowDict` (inline mapping, `yaml_dumper`). `ChipifyDumper` is a `yaml.Dumper`: an unregistered dict subclass would be written with a Python tag.
*   Captured signals are rows of (analysis, signal, alias), added and removed in place (an empty row is written nowhere, so a rebuild would drop it before it is filled) and grouped back into the `*_signals` lists by `sync_form_to_yaml`.
*   Width-sensitive fields are sized from their own font after `ensurePolished()`: the theme's stylesheet sets every widget's font size at polish time, and the editor's own metrics at build time can differ.

### Editing `reports:` from the GUI (`gui_qt/widgets/reports_panel.py`)
*   The Datasheet Editor's **Reports** tab, because the block belongs to the datasheet — chipify's paradigm is that a datasheet is fully buildable from the GUI.
*   **Edits write through** into `editor.current_yaml_data["reports"]` and are saved by Save Datasheet like the other tabs, so the unsaved-changes prompt and `autosave_for_run` cover them with no code of their own. Only user edits write through (`_write_through`, suppressed while `_loading`): `_commit_displayed` fills the panel's own config, so looking at a plot never marks the datasheet edited. The panel reads `editor.current_yaml_data` afresh each time, because `_sync_to_state` / `set_description` may replace the dict. An empty config renders as `None`, which removes the key instead of leaving an empty husk.
*   The per-plot form is **generated from `reports.PLOT_TYPES`** — a new plot type gets a GUI for free and the panel never becomes a second place that knows the plot vocabulary. `_FIELD_KIND` maps each option *key* (not each type) to a widget kind, so ten entries cover every type.
*   Dropdown names (`_Choices`) merge the loaded run and the datasheet as the editor shows it (`editor.current_document()` through `validate_datasheet`), rebuilt when the tab is shown and when results load: the block must be configurable before the first simulation, and a measurement or alias added in the Testbenches tab is offered before the next run.
*   Values a freshly built combo *displays* are committed into the spec (`_commit_displayed`), because otherwise a field the user can plainly see filled in would be absent from the saved YAML and the schema would reject it on the next load.
*   *Generate now* saves the datasheet, then calls `MainWindow.generate_reports`, which re-reads the block from the results' own datasheet (`stim.yaml_path`, never the selector's fallback): the loaded stim keeps the block it was parsed with.

### Yield per design point (`measurements.design_points`)
*   Parameters marked `role: design` choose the design; every combination of their values is a design point, and its yield is taken over the conditions. `design_points(df, stim)` groups the **full** frame by the design-parameter columns (datasheet value order), with runs / passed / yield from `data_loader.result_summary`, status (ERROR > FAIL > PASS) and min Cpk from `measurement_rows` on the group, and flags the best point (highest yield, then highest min Cpk) when there is more than one. It is the one implementation behind the Measurements tab, the PDF page (`pdf_export._add_design_points`) and the Markdown table; without design parameters it returns `[]` and every view is as before.
*   The Measurements tab's *Design point* selector filters the frame (`design_point_frame`) before every other table; the selection survives refreshes (live chunks) and resets when another datasheet's results load. The overall yield, the CLI summary and `--strict` still pool every run.

### Waveform views and the spectrum (`plot_manager.WAVEFORM_DRAWERS`, `spectrum.py`)
*   A **view** is what an overlay draws; the analysis kind is whose CSVs it reads. `transient_loader.KIND_LABELS` maps the GUI labels to views, `VIEW_KINDS` maps each view to its kind, and `plot_manager.WAVEFORM_DRAWERS` is the one view → plotter table for the Plots tab, the dashboard cell and `report_service` (each used to carry its own copy). A report type names its view with `PlotType.view` when it is not its kind.
*   The spectrum is a view of the **transient** data, not an analysis: no capture of its own, no testbench change. Its curves are the transient's put through the FFT in `overlay_data` (the per-view table `overlay_data.VIEWS`), so run selection, grouping, `transient_equations`, the curve hover and the TeX export behave exactly as for the transient overlay.
*   `spectrum.amplitude_spectrum` is the only FFT. It **resamples onto an even grid** first (ngspice/VACASK steps are uneven, and an FFT that treats them as even puts energy at the wrong frequencies) and returns single-sided peak amplitude with the window's coherent gain divided out.
*   The grid is **half-open**: n − 1 mean steps from `tstart`, without the `tstop` sample, which for a periodic waveform repeats the start. A whole number of simulated periods then fills the FFT record exactly, and uniformly stepped data is used sample for sample. With the end point included the record was one step too long: on a real ngspice run that put -60 dB of leakage beside the tone with the rectangular window and read a -90 dB third harmonic as -79.5 dB. DC is kept unless `remove_dc`, which subtracts the mean of the *resampled* waveform: the mean of the simulator's samples leans toward its dense steps. `window:` values are validated against `spectrum.WINDOWS` in `schema._validate_reports`.
*   The plot uses a **log frequency axis** and `remove_dc=True`, and leaves out bin 0. A transient is sampled far above the signal, so on a linear axis to Nyquist the fundamental and its harmonics shared the leftmost few percent of the plot; and with the mean left in, the window smeared a bias point over the lowest bins drawn (+2 dB at bin 1 for a 0.9 V output), where it can hide a fundamental only a few bins up.
*   No TeX export: `supports_latex` is False, and the Plots tab disables its TeX button in the Spectrum view, because the overlay TeX exporter writes the captured time-domain CSVs and would label them as a spectrum. The dashboard cell has no window selector and uses Hann.
*   The **noise** view is not a spectrum of a transient but its own captured analysis, `analyses.NoiseAnalysis` (`noise_signals:`). ngspice: `setplot noise1` + `wrdata` (after `noise` the current plot is `noise2`, the integrated totals, which is where the `MY_DATA` echo reads the testbench's scalars, so the echo stays first). VACASK: its noise plot also runs over frequency, so `rawfile._analysis_bucket` files a plot holding `onoise` under `"noise"`, not `"ac"`; its V²/Hz densities and power `gain` are stored as square roots, so every noise CSV is in V/√Hz. `draw_noise_plot` is `_draw_xy_overlay` with `x_log` and `y_log`; the TeX export passes `xmode=log, ymode=log` and drops the fixed-point tick style for log axes.
*   Every analysis kind needs a capture class (`ANALYSIS_KIND_TO_CLASS` / `SCHEMA_KEY_TO_CLASS`), a view (`KIND_LABELS`, `VIEW_KINDS`), a drawer (`WAVEFORM_DRAWERS`), a report type (`PLOT_TYPES`), a TeX generator (`export_latex.OVERLAY_LATEX_EXPORTS`, keyed by **view** like `WAVEFORM_DRAWERS`, the one table for the GUI and the report) and a Datasheet Editor row (`editor_tab._ANALYSIS_ROWS`). The run's analysis directories, the plugin API's kinds and the editor's YAML sync read the registry; tests keep the rest in step.

### Waveform overlay grouping (`overlay_style.OverlayStyle`)
*   The Transient / DC sweep / Spectrum / Bode overlays **and their TeX exports** share one colour / line-style / legend policy, `overlay_style.OverlayStyle` (headless). `plot_manager._OverlayStyle` only adds matplotlib's viridis and `Line2D` handles; `export_latex._chipify_curve_styles` turns its colour keys into `\definecolor` names (`cfGrp<i>`, `cfSig<j>`, `cfRun<k>`). The TeX exporter once kept its own copy of these rules, which never learned grouping, so a grouped figure exported ungrouped. Do not add colour rules to either renderer.
*   Ungrouped, colour encodes the signal (or the run index for a single signal) and failing runs are red. The TeX export is not given the pass map, so its failing runs are not red (open gap).
*   Passing `group_map` (`run_id -> value`, from `transient_loader.run_group_map`) plus `group_label` switches colour to the **group value**, line style to the signal, and turns pass/fail highlighting **off** — red would pull failing curves out of the grouping. Legend labels use `temp=27`, matching `draw_histogram`'s convention. Every caller that draws with a group passes the same map to the TeX export (Plots tab, dashboard cell, `report_service._render_waveform`).
*   The Plots tab and the dashboard's `Plots` cell both drive this through the same helpers; the cell's legacy `"Transient"` mode name is migrated in `apply_config`.
*   The **Bode phase** is drawn through `bode.continuous_phase` in the figure and the TeX export: the capture stores the principal value (ngspice `ph()`, `numpy.angle` on the VACASK path), which jumped by 360° at ±180°. Unwrapping happens at plot time, not at capture, so existing runs plot continuously and the CSVs stay as captured.
*   The **grouped histogram** splits its rows with `data_loader.histogram_groups` in the figure and in `export_latex.generate_latex_export(group_series=…)`, so groups, order and colours agree. Its TeX draws one `ybar interval` and fit per group with explicit `area legend` swatches (the default `ybar interval` legend image does not show the fill colour). Without a group the TeX output is byte-identical to before.

### Group and signal colours (`palette.py`)
*   `palette.category_color(i, n)` is the colour of category *i* of *n* for every grouped plot (histogram, scatter, the waveform overlays' groups and signals) and for their TeX exports: tab10 in order up to ten, evenly spaced viridis (0.1 to 0.9) beyond. The palettes are hard-coded there so `export_latex` gets the figure's colours without importing matplotlib.
*   Never sample tab10 with `linspace(0, 1, n)` and index `[i % 10]`: for 12 groups that gave 9 colours, the first two groups the same one.

### Scatter plot: axes, grouping and TeX (`draw_adv_plot` "Scatter Plot", `export_latex.generate_scatter_latex_export`)
*   `plot_manager.xy_axis_options(mode, df, stim, derived_cols)` gives the Analytics tab and the dashboard cell their X/Y lists per mode: the swept parameters for the Corner Yield Matrix (it pivots on discrete inputs, see `PlotColumns`), else `data_loader.scatter_axis_columns` (swept inputs, measurements incl. `measure:` results, then scalar-equation results). The tab once built its own scatter list without the equation results, and the cell gave its yield matrix the scatter's list.
*   `group_col` colours the points by a swept input, ordered by `data_loader.sort_group_values` (also the waveform overlays' order) and coloured by `palette.category_color`. **The verdict moves to the marker** (a failing point is an `X`) instead of being dropped as on the overlays: a shmoo plot without pass/fail loses its purpose.
*   The markers are **one collection with a path per point** (`set_paths`), never one scatter per marker: `ScatterHoverManager` maps the artist's point index to a row of the returned `scatter_df`, which a second collection would break.
*   `data_loader.scatter_pass_mask` is the verdict for the figure and the export; `data_loader.group_column` decides whether a group is usable for both.
*   The TeX export is built from the rows the figure drew (`draw_adv_plot`'s second return value), in the GUI and in `report_service`, so the file holds exactly the plotted points. Its colours come from `SCATTER_PASS_HEX` / `SCATTER_FAIL_HEX` and `palette.category_color`, not matplotlib, so `export_latex` does not import it; `tests/test_scatter_plot.py` keeps them equal to the figure's. A text axis (a corner sweep) is written at matplotlib's category positions (0, 1, … in order of first appearance) with named ticks, because a pgfplots axis needs numbers.
*   A report plot whose required `x` / `y` / `target` names a column the run lacks raises in `_render_advanced` (a warning, the plot left out): the scatter and the yield matrix return early and the tornado draws a "Select a target" note, which the report otherwise wrote as finished images.
*   The dashboard cell exports through the main window's code: `figure_export.export_figure` for images and the `latex_export` functions for TeX, enabled exactly where the matching tab has a TeX exporter. It is one icon button with a menu, because two text buttons pushed the cell past a four-column dashboard (`test_multiplot_cells_fit_viewport`).

### Loading and drawing waveform overlays (`overlay_data.py`, `gui_qt/services/overlay_loader.py`, `overlay_draw.py`)
*   **All overlay CSV reading goes through `overlay_data`**: `read_waveform_csv` (an `np.loadtxt` fast path, pandas for anything unusual), the process-wide `WaveformCache` (keyed by path, mtime and size; byte-bounded; arrays read-only and shared) and `load_overlay(view, …) -> OverlayData`, which holds the drawn curves after equations and transforms, the time unit and the data limits. The figure (`plot_manager.draw_waveform` / `OverlayPainter`), the TeX export, the report renderer and `transient_loader.load_analysis_df` all read it; never call `pd.read_csv` on waveform files in a drawer again (four copies with different rules existed).
*   `PlotManager.draw_*_plot` keep their signatures and take `data=`: the GUI passes the `OverlayData` it loaded, everyone else lets the drawer load synchronously. `report_service._render_waveform` loads once and hands the same data to the figure and the TeX.
*   **The GUI never reads waveform files on its thread.** The Plots tab and the dashboard cell send an `OverlayRequest` (plain values, built on the GUI thread) to the one shared single-thread `QThreadPool` (more threads were slower: the parse holds the GIL often). Each surface's `OverlayLoader` drops a result whose generation is not its newest and stops the worker between files on cancel. The worker must never touch `AppState`, the results frame or a widget. A request equal to the last loaded one redraws from that data (grouping, theme); *Refresh* reloads.
*   **The request, load, draw, hover and message cycle is `gui_qt/services/overlay_plot.py:OverlayPlot`**, shared by the Plots tab, the dashboard cell and the Schematic tab's probe panel. A surface builds the request from its controls and calls `show`.
*   **Drawing is batched** (`SlicedOverlayDraw`): `OverlayPainter.setup(fixed_limits=True)` builds the axes with the worker's limits, one `canvas.draw()` renders the empty frame, then each event-loop turn adds ~25 ms of curves with `draw_artist` + `blit`; legend and spines are drawn on top at the end. There is **no full redraw at the end** — that would be the blocking render again — so the curve hover must `adopt_background()` (else its first motion runs a full `canvas.draw()`), and `prepare()` builds its hit index on a worker thread. The painter's artists equal a one-pass draw's (tested), so later full draws (resize, export) give the same figure.
*   Above 200 curves the overlay legend is placed upper right: `loc="best"` tests every vertex of every curve on each draw.
*   `gui_qt.app.main` calls `gc.freeze()` after building the window: a full collection walked every module's objects again and took up to 170 ms once a large overlay's artists existed. Do not `gc.unfreeze()` anywhere: it would undo this for the whole process.
*   Hidden views do not redraw: the tabs and the dashboard mark themselves stale on `data_changed` when their window is shown but they are not (`helpers.hidden_in_shown_window`; a never-shown window still draws at once, which the offscreen tests rely on) and redraw on show. The dashboard's live updates go through the live-plot `Throttle` and skip waveform cells, as the Plots tab does.

### Buses and stacked waveform plots (`buses.py`, `overlay_data._stack`, `OverlayPainter._setup_stacked`)
*   A plot is stacked when `load_overlay` gets `groups` (`buses.SignalGroup`, plain values, so the worker never needs the results frame). It then fills `OverlayData.lanes`; a `Curve`'s `pane` names its lane. Without `groups` nothing changes for an overlay. The figure and the TeX read the same lanes, texts and limits.
*   **Every surface selects through `transient_loader.waveform_selection`**: names (which may be buses) → signals, groups, or the message when a threshold cannot be computed. Do not resolve buses in a tab.
*   **Bits that switch between the same two time points are one change.** Interpolating each bit's own crossing gave values that never existed, a few picoseconds long.
*   **The automatic format weighs time, not points**, because a simulator puts most points on edges. Levels alone do not separate a code from a comparator bank (both sit at the supplies); a bank is recognised because it fills up from bit 0 (`BusStats`). It is decided once for all loaded runs.
*   A bus with a missing bit is no bus: its value would be wrong. Currents and xschem's automatic names (`net1`) never are.
*   **Lanes share one x axis and one grid axes behind them.** Complete axes per lane took four times as long to redraw, and every zoom step redraws. The value texts are one artist (`_ValueTexts`) that places at most `MAX_TEXTS` while drawing, so they follow zoom, resize and export resolution.
*   The hover reads `OverlayPainter.value_text` and `pick` in the digital block, where a curve's height is not its value.
*   A bus setting is saved at once through `MainWindow.set_bus` → `set_document_key` → `reapply_equations`, like an equation, because plots and reports read the file. It is refused while a simulation runs (`show_results` would end its state) and when the loaded run's datasheet is not the one in the editor.
*   In TeX, column names must not contain a lane's name: the `]` of `out[3:0]` ends a pgfplots option.

### Advanced plots: one computation for figure and TeX (`plot_data.py`, `export_latex.generate_adv_latex_export`)
*   The yield matrix, correlation heatmap, tornado and fail breakdown compute their numbers in `plot_data` (headless); `draw_adv_plot` and the TeX generators both read it, over the same rows (`data_loader.plot_rows` with `plot_data.adv_plot_columns`). `generate_adv_latex_export(mode, …)` is the one TeX entry point for the Analytics tab, the dashboard cell and `report_service._render_advanced`; `export_latex.adv_latex_available(mode)` is the one "has TeX?" answer, and a test keeps `PLOT_TYPES.supports_latex` equal to it.
*   `plot_manager.mode_supports_group(mode)` is the one "can group?" answer for the Analytics tab and the dashboard: scatter, tornado and plot plugins with `supports_group`. Not the yield matrix, the correlation heatmap or the fail pie.
*   The matrix and tornado TeX draw explicit rectangles in axis coordinates (colours from `palette.rdylgn` / `coolwarm`, 33-stop copies of matplotlib's maps), so the output does not depend on the document's pgfplots `compat` level; the pie is plain TikZ. `export_latex._tex_escape` writes σ, μ, ², √, — as TeX: pdflatex stops on them otherwise.
*   The distribution plot plugins compute `Panel` data once and render it with matplotlib or as pgfplots `groupplots`; the ungrouped figures are pixel-identical to the previous ones.
*   `data_loader.spec_limits(stim, name)` is the one reader of a measurement's limits (histogram figure and TeX).

### Waveform-curve hover (`uikit/services/curve_hover.py`)
*   Consumes the ``line_map`` (``Line2D -> (run_id, signal)``) the three overlay plotters already return; the Plots tab and the dashboard cell cache one `CurveHoverState` per redraw and hand it over, because `get_state` runs on every mouse move.
*   **Never** `Line2D.contains()` in a loop (~150 ms per mouse move at 500 runs) and **never** `canvas.draw_idle()` per event (~1 s at 500 curves — the scatter hover can afford it, an overlay cannot). Each axes gets a lazily built index of its curves in *scale space*; only the `transLimits + transAxes` affine is re-read per event, so pan/zoom/resize need no rebuild, and the bubble is blitted over a saved background. Measured: 4 ms per hover against 406 ms for one redraw.
*   **Never decimate the index.** Striding through the samples (the old 120k cap) made the hover name the wrong run in dense overlays. `_CurveIndex` keeps every sample and groups them into at most `MAX_INDEX_CHUNKS` chunks with scale-space bounding boxes; a hit tests the boxes, then measures only the segments of the chunks within reach, which gives exactly the brute-force answer.
*   Distance is to the drawn **segment**, in **pixels**, and the *nearest* curve wins: a sparse DC sweep is hoverable between its samples, a log x axis is not measured in decades, and 500 overlapping Monte-Carlo curves do not all answer with the lowest run id.
*   A log axis maps `x <= 0` to the sentinel `-1000`, not `-inf`, so non-positive samples are masked on the raw values before transforming — otherwise a phantom point a thousand decades left wins every hit near the axes edge. Samples either side of a NaN dropout are never joined into a segment, because matplotlib draws a gap there.
*   `line_map` keys are the six-digit ids from the `run_<id>__<tb>.csv` filenames; the results frame's `run_id` reads back from CSV as an int. The run lookup goes through `transient_loader.pad_run_id`, as `run_pass_map` / `run_group_map` do.
*   Both hover managers can share one canvas (the dashboard cell): their `get_state` callbacks are mutually exclusive on the cell's mode, and both are invalidated *before* each redraw, which is what also covers the cell's error branch.
*   The hovered curve is also drawn thicker, opaque and above its neighbours. Unlike the bubble it is an **ordinary artist**, so: the blit pass redraws it over the restored background (the thicker stroke covers the thin one already there, and simply not drawing it is what un-highlights); its original linewidth/alpha/zorder are saved and put back on every exit path — miss, leave, `invalidate()`; and when a real draw catches it mid-highlight, `_on_draw` restores it, *discards* the frame it just saved and schedules one more draw, because a background with the thick curve baked in would smear it until the next redraw.
*   A full draw can run *inside* the hover's own `blit()`: Qt's `blit()` is a synchronous repaint whose paint event first runs any queued draw. `_repaint` notices it and handles the same motion once more (which saves a clean frame and shows the tooltip again); `_on_draw` must not schedule its extra draw for that case, because a draw queued then would run inside the next blit as well. Motions that hide the tooltip are never replayed.
*   The bubble is animated so ordinary draws skip it — but `savefig` draws animated artists, so leaving the canvas hides it (and restores the curve), keeping both out of `Export…`, the toolbar's own Save, and the TeX export.
*   `HoverBubble._place` works in **physical** pixels (`get_width_height(physical=True)`, `OFFSET` converted from points), like events and window extents, and positions the bubble's box explicitly: beside the point where it fits, else clamped inside the canvas. Before measuring it calls `update_positions` and `update_bbox_position_size`, because both the text's offset transform and the rounded box are otherwise laid out only by the next draw.
*   `HoverBubble.show` makes the annotation visible *before* measuring it: `Text.get_window_extent` reports a 1-pixel box for a hidden artist, so the edge-flip silently never fired and a tall tooltip near the top of the canvas was drawn off it.

---

## 4. Architecture Rules (Phase 1 invariants)

1. **The core and the `uikit/` layer** (`uikit/services/`, `uikit/state.py`, `data_loader.py`, `expression.py`, `schema.py`) **never import a GUI toolkit**. This keeps them unit-testable without a display; all Qt code lives under `gui_qt/`.
2. **Tabs never call `simulator.*` directly.** They dispatch through a controller (`SimulationController`).
3. **State is mutated only through `AppState`.** Subscribers receive notifications via `Signal.emit()`; the `QThread` sim worker delivers cross-thread updates as queued Qt signals.

---

## 5. Development Commands

```bash
# Install (engine only)
pip install -e .

# Install with optional fast vectorised evaluation
pip install -e ".[fast]"

# Run tests
pytest

# mypy strict check on typed modules
python -m mypy chipify/expression.py chipify/schema.py chipify/uikit/state.py \
    chipify/uikit/services/ chipify/uikit/widgets/ chipify/data_loader.py \
    chipify/util.py chipify/app_config.py --strict

# Launch GUI (PySide6/Qt)
chipify
```
