# Plan: probe nets in the Schematic tab

Status: implemented. Planned against `acf1dbc`; line numbers refer to that commit. Where the code
differs from the first draft, this text describes the code.

The facts below were checked with xschem 3.4.8RC, ngspice 47 and VACASK 89e888d in
IIC-OSIC-TOOLS, on the source-follower example and on real testbenches.

## Goal

A click on a wire monitors its voltage, as in LTspice or Cadence:

1. **Step 1, name and capture.** Pointing at a wire, pin or label in the Schematic tab highlights
   the whole net and shows its name in the simulation, e.g. `v(x1.tail)`. A click selects the net,
   and a button adds it to the testbench's captured signals. The next run records it.
2. **Step 2, plot.** If the loaded run recorded the net, the click plots it in a panel below the
   schematic, over the selected runs, as the Plots tab would.

A net that was not recorded cannot be plotted afterwards. chipify keeps only the signals listed in
the datasheet, because a sweep of hundreds of runs with every net would be too large.

## Findings

1. **xschem names the nets itself.** With the testbench open, `xschem select instance x1` and
   `xschem descend` open a sheet, also headless. `xschem resolved_net <label>` then gives the name
   as seen from the testbench: `#net1` becomes the netlist's `net1`, an inner net becomes
   `x1.tail`, and a port becomes the net outside. In the example's `x1`, `vss` is `GND` and `vbias`
   is `net2`. The names were compared with the vectors of a real ngspice run on six testbenches,
   sheet by sheet; on the largest, with 39 sheets, that was 508 names besides ground. All existed,
   except two kinds that must not be offered: xschem's `__UNCONNECTED_PIN__0` for an open pin, and
   a net whose only device is missing from the netlist.
2. **Names cannot be outdated.** With every `lab=` removed from the `.sch` files, the names were
   the same. xschem derives them from the connections, not from the file.
3. **Buses and arrays.** A bus `b[0..7]` resolves to `b0,b1,…,b7`, inside a sub-schematic to
   `x1.D[1],x1.D[0]`. The netlist and the tree name the elements of an array instance (`xcdec12`),
   while the schematic holds `xcdec1[2..0]`. `xschem expandlabel` lists the elements in order, and
   `xschem descend <n>` opens the n-th.
4. **Positions are exact with an explicit area.** `xschem print svg <file> 40000 28000 x1 y1 x2 y2`
   draws exactly that area: `X = (x - x1) * s`, `s = min(40000/(x2-x1), 28000/(y2-y1))`. On four
   sheets with 16 to 79 wires, in two container images, the largest error was 0.05 of 40000 units.
   `xschem get bbox` gives the area, `instance_pin_coord` the pins, and `instance_bbox` the box of
   a label including its text. `wire_coord` returns nothing for wire 0. The `N` lines of the `.sch`
   have the same order as xschem's wires and fill that gap.
5. **Time.** Picture and nets of one sheet took 0.17 s for a testbench, 0.3 s one level down and
   0.6 s three levels down. The picture alone takes 0.06 to 0.2 s.
6. **ngspice records only what the deck saves.** One `save` or `.save` is enough to drop everything
   else, and xschem writes `.save i(v1)` by itself for a source with `savecurrent`. If one vector is
   missing, `wrdata` writes nothing at all. The example's transient bench saves `v(outp)` and
   `v(outn)`. Capturing `v(inp)` as well makes its run fail with `CAPTURE_ERROR` today; with one
   more `save v(inp)`, all three are recorded. Of 31 testbenches looked at, 11 save only specific
   vectors. In a deck without any `save`, an added one does the opposite: it drops everything else.
7. **VACASK behaves alike, with three differences.** Levels are separated by a colon and names are
   case-sensitive (`x1:Tail`). A node it cannot find ends the analysis without output. `save all`
   keeps everything only while it stands alone; next to a specific `save`, only that is kept.
   chipify finds `x1:tail` in the `.raw`, but not `v(x1:tail)`, `v(x1.tail)` or `v(in)`
   (`analyses.py:96`).
8. **Bus bits need quotes in ngspice.** `wrdata f v(d[3])` stops with "bad v() syntax", and
   `v(d<1>)` fails in `save` as well, because ngspice takes `<` for a redirection. In quotes,
   `"d[3]"` and `"d<1>"` work in both commands, and `"d[3]"` also inside `mag()`. VACASK needs
   nothing special: xschem writes the node as `'OUT[1]'`, and `save v('OUT[1]')` finds it.
9. **A loaded run is read with the current datasheet** (`history_controller.py:68`). Once an added
   net is saved, `current_stim` lists it for older runs too. Only the run's CSV files show whether
   it was recorded.
10. **Analyses of a bench.** The tree's SPICE netlist contains the ngspice control block. It does
    not contain the code blocks of VACASK benches; their `analysis tran1 tran …` lines are in the
    text of the `.sch`.
11. **Highlighting is fast enough.** In a prototype on the real view, the highlight followed the
    mouse in 3 to 10 ms (median) and in 30 ms at most, on a sheet with 234 wires and 290 pins.

## Step 1: name and capture

### The deck records what is captured (`engines/`, `analyses.py`)

This part also helps signals typed into the editor.

- New engine method `complete_deck(deck, signals)`, which by default returns the deck unchanged. It is
  called on the **rendered** deck, in the worker (`simulator.py:374`, before `--case` keeps its
  copy) and in the netlist export (`netlist_export.py:132`). `_finalize_netlist` is the wrong place,
  because it sees the template: testbenches keep a second control block inside a Jinja `if False` block. Its
  `save` would count, and the added line would then be the only one in the deck.
- Only nets which the deck's own capture lines name are added. The export of an older run therefore
  stays the deck that ran.
- ngspice: if the deck has `save` lines and none of them says `all`, `save v(…)` is added after the
  first `.control`. It names the captured signals of the form `v(net)` that the deck does not save
  yet. Signals written in another form (`vout`, `i(v1)`) are left alone, as today. A deck that lacks
  nothing stays byte-identical.
- VACASK: the same after `control`, as `save v('x1:Tail')`, and only if every `save` in the deck
  names specific quantities (none of `all`, `default`, `full`).
- For ngspice, names with `[ ]` or `< >` are written in quotes, in `wrdata` and in the added `save`
  (finding 8).
- `_lookup_signal` also tries `v(x1.tail)` as `x1.tail` and `x1:tail`, so the same datasheet entry
  works with both engines.

**Decided: chipify adds the `save` line**, only in the netlist it simulates, never in the `.sch`. The
testbench otherwise holds every simulator command. This one belongs to the capture chipify writes
already (`setplot`, `wrdata`) and names only signals the datasheet asks for.

### Nets of a sheet (`engines/xschem.py`)

- `export_svg` passes the area explicitly (xschem's bounding box plus a margin) and returns it.
- `sheet_nets(testbench, path, sch, area, …) -> list[NetShape]` opens the testbench, descends to
  `path` and returns the net of every wire, pin and label with its position in the picture. The area
  is the exported one: on the descended sheet xschem measures another bounding box. It uses `_run_xschem_process` and the
  private config folder, like the other preview calls.
- Its Tcl runs inside a `proc`. xschem's own scripts share the global variables: in the probe they
  overwrote one named `path`.
- Open pins are left out. If xschem cannot descend or does not know `resolved_net`, the sheet stays
  a plain picture and the line below it says that its nets are not available.

### Service (`uikit/services/net_probe.py`, no Qt)

- `net_at(shapes, x, y, tolerance)`: the nearest wire or pin, else the label under the point.
- `bench_analyses(…)`: which of transient, DC sweep and AC the testbench runs (finding 10). Noise is
  left out, because its vectors are not node voltages.
- `captured(document, testbench, net)`: the datasheet entries that record a net. It accepts
  `v(x1.tail)`, `x1.tail`, `"d[3]"` and `x1:tail`, ignoring case, with or without an alias.
- `Hierarchy` keeps the nets on each sheet's netlist lines. Only those can be captured, since one
  missing vector costs every run its waveforms (finding 6).

### Tab (`gui_qt/tabs/schematic_tab.py`)

- The nets load after the picture, as a job of their own, so the picture appears as fast as today.
  They are cached with the tree and dropped with it when a file changes.
- The highlight lies over the picture, with a pen of fixed screen width. It covers every wire and
  pin of the net on the sheet. A selected net stays selected on other sheets, because the resolved
  name is its identity: `outp` in the testbench is also highlighted inside `x1`.
- A click selects, dragging still pans, and Esc clears the selection. A double click still fits the
  picture, but no longer when it hits a net. A click on a bus opens a menu with its bits.
- The line below the picture shows the net and what can be done with it:

  | Net | Line | Button |
  |---|---|---|
  | not captured | `v(x1.tail)`, not captured | *Capture*, with a menu if the bench runs several analyses |
  | in the datasheet | `v(x1.tail)`, captured (transient) | *Stop capturing* |
  | ground | ground, always 0 V | none |
  | not in the netlist | nothing simulated connects to it | none |
  | bench runs no transient, DC sweep or AC | no waveforms in this testbench | none |

- *Capture* is enabled once the tree has loaded, because it needs the netlist. Sheets marked "not
  simulated" have no nets to pick.

### Editor (`gui_qt/tabs/editor_tab.py`)

- `set_signal(testbench, kind, net, on) -> bool` adds or removes an entry of a `*_signals`
  list in the document. The change stays unsaved like a typed one, and *Run* saves it
  (`autosave_for_run`, 866).
- It works in Form and in Raw view. In Raw view the text is written anew from the data, which drops
  its comments, as an edit in the Equations tab does today. Raw text that is not valid YAML is left
  alone, with a message.
- The name is stored with the case of the schematic. ngspice ignores case, VACASK's `save` does not.

## Step 2: plot

### One overlay plot instead of three (`gui_qt/services/overlay_plot.py`)

The Plots tab (`plots_tab.py:325-429`) and the dashboard cell (`multiplot_window.py:403-521`) each
hold about 100 lines for the same cycle: request, load, draw in batches, hover, messages, cancel.
The panel would be the third copy. A class `OverlayPlot` takes over that cycle on a given canvas.
Both switch to it first, with their tests unchanged.

### Only the shown testbench (`overlay_data.py`, `overlay_loader.py`)

Two testbenches can both record `v(outp)`, and `matched_files` (161) returns every testbench's file
of a run. `OverlayRequest`, `load_overlay` and `matched_files` get an optional `testbench`. Without
it they behave as today.

### Panel (`gui_qt/widgets/probe_panel.py`)

- It sits below the schematic in a splitter, opens with the first plotted net and can be closed.
- A click on a recorded net plots it. Ctrl+click adds or removes a net, e.g. to compare `outp` with
  `x1.tail`.
- Controls as in the Plots tab: analysis (only if there are several), runs, group by, image export
  and TeX export. A captured net is an ordinary signal, so the Plots tab, the dashboard and the
  reports offer it as well, without a new plot type.
- After a run, a selected net that is now recorded is plotted without another click.
- Instead of an empty plot, the panel says why there is none: no run is loaded, or this run did not
  record the net and the next one will.
- If a schematic of the tree is newer than the run's files, the panel says that net names may have
  changed. This matters most for `net1`-style names, which xschem renumbers.

## Docs

`CHANGELOG.md` and the feature list in `README.md`; `context.md`: when and where `save` is added,
the explicit export area, Tcl in a `proc`, and the CSV files as the proof that a net was recorded.
`PLUGINS.md`: `complete_deck` as an optional method of an engine plugin. No new datasheet key or CLI
flag.

## Not in this plan

- **Currents and device values** (`gm`, `vth`). They need other `save` forms per engine and a click
  on a device instead of a net.
- **Recording every net**, so that any net can be clicked after the run.
- **Operating-point voltages written into the schematic.**
- **Nets inside an extracted (PEX) netlist.** Extraction renames and splits them. The nets of the
  testbench around it work.
- **Several analyses of the same kind in one testbench.** Capture reads `tran1`, `ac1` or `dc1`, as
  today.

## Tests

- **Deck:** no `save`, `save all`, specific saves, only `.save i(v1)`, a net that is already saved,
  and a `save` inside a Jinja `if False` block; the same for VACASK, including `save all`; quoted bus bits
  in `save`, `wrdata` and `mag()`; the export of a run older than the added net; the `.raw` lookup
  of `v(in)`, `v(x1.tail)` and `v(OUT[1])`.
- **xschem:** the commands and the parsing of their output, wire 0, buses, array instances, open
  pins, and a failed descent that leaves the picture in place.
- **Service:** the nearest net wins; tolerance; labels; every form of an existing entry; analyses of
  ngspice and VACASK benches; a net that is missing from the netlist.
- **Editor:** add and remove in both views; the change counts as unsaved and *Run* saves it; invalid
  raw YAML stays untouched.
- **Tab:** highlight, click against drag, double click on and beside a net, bus menu, Esc, the
  selection on another sheet, no job while hidden, no nets on sheets that are not simulated. The
  geometry needs no QtSvg, so these tests also run where it is missing.
- **Step 2:** the existing Plots tab and dashboard tests pass unchanged after the extraction; the
  testbench filter; a net that the run did not record; the plot after a finished run; both exports.
- Each fix is broken once on purpose to see its test fail.

## Verification

1. The full suite on Windows and in the Linux CI check, mypy, and the GUI tests with PySide6 6.7.0
   and the current version.
2. In both container images: every net name against ngspice's vectors, as for finding 1.
3. In both engines: click a net in the source-follower example, run, and see its curve. For ngspice
   once each with specific saves, with `save all` and without any `save`. The columns recorded
   before must be identical to a run without the added net.
4. The rendered decks of the examples and of real testbenches, before and after: byte-identical
   where nothing was missing.
5. Screenshots in the night and light themes, looked at for the highlight on a dense sheet.
6. The examples' verifier.

## Order

Each part is usable on its own: the deck, the nets with the tab and the editor, the shared overlay
plot, and the panel.
