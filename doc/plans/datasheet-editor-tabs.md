# Plan: datasheet editor tabs, parameter roles, guided ranges, result aliases

Against `f5eadbf` plus the uncommitted plot work in the working tree.

## Goals

1. The Datasheet Editor gets its own tab bar: **Sweep Parameters | Testbenches |
   Equations | Reports**. The three side-by-side columns and the "Reports…"
   dialog go away, and no field is cut off any more.
2. Every sweep parameter has a **role**, condition or design parameter. Design
   parameters (W, L, R of a device) give a **yield per design point**: every
   combination of design-parameter values is one candidate design, and its
   yield is taken over the conditions.
3. Ranges are entered through a **type dropdown** (List / Step / Linear /
   Logarithmic) that shows the matching fields, instead of a typed DSL.
4. Every testbench result (measurement or captured signal) gets an optional
   **alias**. When an alias is set, chipify uses it as the result's name.

## Findings

- The testbench card fixed the bound fields at 80 px and the unit at 60 px
  (`editor_tab.py:378-380`); with three columns side by side, values were cut.
- Sweep values were one comma-separated line, split by
  `sync_form_to_yaml` (`yaml_editor_service.py:305-323`); a range had to be
  typed as `range(…)`, `linspace(…)` or `logspace(…)`, and a typo surfaced only
  when the run failed. `range` excludes its end and takes whole numbers only.
- Any parameter already reaches the testbench (`{{ W }}`), but yield, Cpk and
  the verdicts are pooled over every run, so a W/L sweep's yield says nothing.
- A measurement's YAML key is the ngspice vector it echoes (`$&name`,
  `engines/ngspice.py:123`) and the `.raw` name VACASK looks up
  (`engines/vacask.py:250`). Signals are used as `wrdata` vectors and as CSV
  column names (`analyses.py`). Every other reader uses the same name.

## Design

### Parameters (`schema.py`, `util.py`)

The old forms stay valid (list, scalar, DSL string). New mapping form:

```yaml
parameters:
  temp: [-40, 27, 125]                                   # condition, as before
  seed: range(10)                                        # DSL, as before
  vdd:  {from: 1.62, to: 1.98, step: 0.18}               # inclusive step
  fin:  {from: 1.0e3, to: 1.0e6, points: 4, scale: log}  # scale: lin | log
  W_M1: {role: design, from: 1.0e-6, to: 5.0e-6, step: 1.0e-6}
  L_M1: {role: design, values: [0.5e-6, 1.0e-6]}         # list, scalar or DSL
```

- `schema.expand_parameter(name, raw) -> (values, role)` is the only expansion;
  `validate_parameters` and the editor's preview both call it.
- A mapping holds exactly one of `values`, `from/to/step`, `from/to/points`.
  `role` is `condition` (default) or `design`. Unknown keys, two forms, a zero
  or backwards step, `points < 1` and log bounds <= 0 raise `SchemaError`.
- Numbers go through `float()`: PyYAML reads `1e-6` (no dot) as a string.
- `step` includes `to` (relative tolerance 1e-9); values are rounded to 12
  significant digits (0.1 steps give 0.3, not 0.30000000000000004) and stay
  `int` when from, to and step are whole numbers (seed sweeps).
- `points` uses `np.linspace`, or `np.geomspace` for `scale: log` (actual
  bounds, not exponents as in `logspace`).
- `Stimuli.design_params` lists the design parameters in datasheet order.
  `Stimuli._load_from_yaml` copies validated attributes one by one, so it must
  copy this one too. `stim.params` stays `name -> list`.

### Aliases (`schema.py`, `util.py`, `analyses.py`, `engines/`)

```yaml
tests:
  tb_amp:
    gain: {min: 40, alias: gain_ol}
    transient_signals: [v(out), {signal: v(in), alias: vin}]
```

- `Value.name` / `Analysis.signals` are chipify's names (the alias when set);
  `Value.source` / `Analysis.sources` are the testbench's. Only the engines
  read the testbench names: the ngspice `MY_DATA` echo and `wrdata`/`let`
  lines, the VACASK `.raw` lookups. `persist_to_csv` writes the chipify names,
  so CSV headers, plots and transient equations see the alias.
- `measure:` entries are values chipify computes; they get no alias.
- `_check_result_columns` checks the effective names, rejects two results of one
  testbench with the same name, and rejects duplicate signal names within one
  analysis. Two testbenches that both measure `gain` can now be told apart with
  aliases; the error message says so.

### Yield per design point (`uikit/services/measurements.py`)

- `design_points(df, stim)` groups the full frame by the design parameters
  present (case order kept). Each point: its values, runs, passed and yield
  (`data_loader.result_summary`), min Cpk and status (ERROR > FAIL > PASS from
  `measurement_rows` on the group), and the best point (highest yield, then
  highest min Cpk). Without design parameters it returns `[]`.
- Measurements tab: a DESIGN POINTS table (only when there are points) and a
  "Design point" selector that filters the frame for every other table.
- PDF and Markdown reports: the same table, both from `design_points`; the PDF
  cover marks design parameters.
- The CLI's pooled yield, JSON summary and `--strict` are unchanged.

### Editor (`gui_qt/tabs/editor_tab.py`)

- Top bar: title, Form/Raw combo, New…, Save Datasheet. The Form page is the
  description row plus a `QTabWidget`; Raw YAML still replaces the whole page.
- **Unedited rows return their YAML value unchanged.** The form's lossy round
  trip used to mark untouched datasheets as edited and rewrite them on Run.
- Sweep Parameters: Name | Role | Type | type fields | value count | ✕, a total
  case count below. List = one field per value (numbers become numbers, all
  else text, no quotes to type); Step = From/To/Step; Linear and Logarithmic =
  From/To/Points. Strings no type can show (an invalid DSL) appear as
  Expression with the error. A condition with a list writes a plain list,
  everything else a flow mapping (`FlowDict` representer in `yaml_dumper.py`).
  Conversions live in `yaml_editor_service` (`param_form_from_yaml`,
  `param_form_to_yaml`); `range` loads as Step, `linspace` as Linear,
  `logspace(a, b, N)` as Logarithmic with bounds 10^a and 10^b.
- Testbenches: full-width cards. Measurements: Measurement | Alias | Min | Typ |
  Max | Unit | ✕ with widths from the font metrics. Captured signals: a list of
  Type | Signal | Alias | ✕ rows with + Add Signal, grouped back into the
  per-type `*_signals` lists on sync.
- Equations: the existing panel, unchanged (Apply saves and recomputes).
- Reports: `ReportsDialog` becomes `ReportsPanel` (`widgets/reports_panel.py`).
  User edits write through into the editor's document, so Save Datasheet, the
  unsaved-changes prompt and the auto-save before a run cover them; filling in
  displayed defaults does not mark the datasheet edited. "Generate now" saves
  first. The panel reloads with the form and refreshes its name lists when
  shown and when results change.

## Tests

- Parameters: every form and error, inclusive step, rounding, ints, log points,
  `design_params` through `Stimuli(yaml_file)`.
- Aliases: schema names, ngspice injection/echo, CSV headers (incl. AC
  `_mag`/`_phase`), VACASK lookup, collisions.
- Design points: grouping, yield, status, best point, no-op; Measurements tab
  selector and table; PDF page and Markdown table.
- Editor service: round trips for every stored form, untouched rows unchanged,
  signal rows and aliases.
- GUI: tabs, type switch, list fields, role, signal rows, Reports edits flag
  the datasheet unsaved and Save Datasheet persists them; former dialog tests
  move to the panel.

## Verification

- Full suite offscreen and the CI mypy set.
- A scan of real datasheets (temporary copies) loaded into the offscreen editor:
  none flagged unsaved after load, Save without edits leaves the bytes
  unchanged, every parameter row expands like `validate_parameters`.
- End to end in IIC-OSIC-TOOLS on a copy of an introductory example with a
  design-role sweep and aliases, on ngspice and VACASK.
- Offscreen screenshots of the editor tabs and the Measurements tab.
