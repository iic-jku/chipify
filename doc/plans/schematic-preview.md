# Plan: schematic preview tab (GitHub issue #2)

Status: implemented, against `f5eadbf` plus the then uncommitted work in the working tree.
Line numbers refer to that state. Where the implementation differs from this plan, the plan
has been corrected; the user-facing behaviour is in README.md and CHANGELOG.md, the
constraints in context.md.

The xschem and QtSvg facts below were probed with xschem 3.4.8RC and PySide6
6.11.2 and 6.12.1 in IIC-OSIC-TOOLS, on the source-follower example and on
real testbenches (multi-level, extracted netlists, large sheets).

## Goal

A **Schematic** tab shows each testbench of the selected datasheet as xschem
draws it, with a hierarchy tree that opens every sub-schematic. The tab is
view only; an *Open in xschem* button hands the schematic to xschem for editing.

The issue offered two ways to get there:

- **Embed xschem's web viewer: rejected.** It needs QtWebEngine, which is in
  PySide6-Addons and several hundred MB (chipify depends on PySide6-Essentials
  only). It would also need a local HTTP server for the project's and the PDK's
  symbols, and Chromium inside the container.
- **Use xschem's SVG export: taken.** The issue's objection to it ("no child
  schematics") is met by the tree: the netlist names the schematic of every
  subcircuit, and each one is exported on its own.

The SVG preview and the tree are built together as one change. Click-through
on symbols is not built (see "Not in this plan").

## Findings

1. `xschem -q -x --svg --plotfile out.svg tb.sch` exits 0 and writes an
   **empty picture**: the stylesheet and one background rectangle. Without a
   window, xschem never zooms to fit. It exports its default 1000×700 view at
   the origin, and a testbench's objects sit at negative coordinates.
   `--command "xschem zoom_full"` does not help, and neither does
   `xschem print svg <out>` without size arguments.
2. `xschem -q -x --command "xschem print svg <out> 0 0" tb.sch` (size `0 0`
   means automatic) writes the whole schematic: 127 paths and 67 texts for the
   gain bench. It took 0.06 s for the source follower's own schematic, and
   0.13 s (88 KB) for the top of a real testbench with eight sub-schematics.
   An explicit size draws the same elements on a larger canvas, which finding 5
   needs.
3. `--tcl "set dark_colorscheme 0"` gives xschem's light colours (white
   background, dark text); without it the scheme is dark (black background).
   This was verified with the example's `xschemrc`, which sources the IHP PDK's.
   `--tcl` runs after the xschemrc files, so it also overrides an rc that sets
   `dark_colorscheme` itself.
4. The SVG is flat: `<path>`, `<circle>` and `<text>` elements with one CSS
   class per xschem layer, on a 1000×700 canvas with size `0 0`. It has no `viewBox`, no
   `<g>` groups and no ids, so instances cannot be picked from it.
5. QtSvg reads the colour classes, the rotated labels and the PDK symbols, but
   the export needs two corrections:
   - Every line is 0.24 wide whatever the canvas, so wires reach only 11 to 13%
     of their colour's contrast. Buses carry their width inline (0.96), and
     dash lengths are in canvas units. Before Qt 6.10 such an element also
     needs its colour inline, or QtSvg does not draw it.
   - QtSvg cuts font sizes to whole pixels. At 1000×700, labels came out 1 to
     43% too small, and on a large sheet all of them reached size 0, which Qt
     draws oversized with a warning for each.

   QtSvg and QtSvgWidgets ship in the PySide6-Essentials wheel
   (`libQt6Svg.so.6` and `QtSvgWidgets.abi3.so` are in its file list), so
   there is no new dependency. On an MSYS2 PySide6 6.6.1 build, however,
   `import PySide6.QtSvg` fails with "DLL load failed" while QtWidgets works.
   The import must therefore be optional at runtime.
6. Symbols resolve as they do in netlisting when xschem runs with
   `cwd=PROJECT_ROOT`, because the project's `xschemrc` is read from the cwd.
   The child schematic, with IHP PDK symbols, rendered completely. Run from
   another cwd, the DUT's symbol is missing: the SVG still draws everything
   else, and the SPICE netlist carries
   `*  x1 -  source_follower  IS MISSING !!!!`.
7. A SPICE netlist names the schematic of every netlisted subcircuit with
   `** sch_path: <absolute .sch>`. The line appears first for the testbench and
   right before each `.subckt`. Instance lines give the hierarchy
   (`x1 vdd inn inp outp outn net2 GND source_follower`). PDK devices are `X`
   instances as well (`XM1 outp vbias vss vss sg13_lv_nmos w=100u ...`), but
   their cell is defined in the model library, not in the netlist. So only
   cells that the netlist defines with a `sch_path` are children. xschem also
   writes the `sch_path` and `.subckt` of a cell whose instance it leaves out,
   e.g. the schematic with `spice_ignore=true` beside its extracted twin, so
   some of these cells have no caller. Netlisting
   the real testbench took 1.28 s (374 lines, 9 schematics).
8. Spectre netlists write `// sch_path:` and `subckt` without the dot, and they
   drop a missing instance without any marker. The tree therefore always comes
   from a SPICE-mode netlist, whatever engine the testbench uses.
9. Given a path that does not exist, xschem silently exports its default empty
   sheet. The `.sch` must be checked first, as `run_xschem` already does
   (`engines/xschem.py:129-131`).
10. Neither the export nor netlisting with `-o` wrote any file into the example
    project. Both put the schematic on the *Open recent* list in `~/.xschem`,
    which holds 10 entries. Setting `USER_CONF_DIR` through `--tcl` avoids that;
    the user's `colors` file must be copied along.
11. Code:
    - `run_xschem` (`engines/xschem.py:110-306`) owns the only Popen /
      stdin-close / poll / timeout / kill loop (159-209, plus the kill in
      `finally`, 300-306). It polls the simulation's abort flag (187-189).
    - Its output scan reads only the direct entries of `FAST_TMP` and
      `PROJECT_ROOT` (215-237), so it never sees files in a subfolder of
      `FAST_TMP`. Nothing deletes `FAST_TMP`.
    - The main window addresses its tabs by widget, never by index. The one
      exception is `tests/test_gui_qt_smoke.py:169-172`, which lists the tab
      titles.
    - `editor_tab.current_document()` (751-764) returns the datasheet as the
      editor shows it, unsaved testbenches included. The Reports tab already
      takes its names from it.

## Design

### xschem (`chipify/engines/xschem.py`)

- Extract the process loop of `run_xschem` into
  `_run_xschem_process(cmd, log_path, timeout_sec, should_stop, stop_message) -> (rc, timed_out)`. It
  starts xschem with `cwd=PROJECT_ROOT`, closes stdin at once, polls, kills
  xschem on stop or timeout, and kills it again in `finally`. `run_xschem`
  passes `is_aborted` and keeps its behaviour and messages exactly; its tests
  stay unchanged.
- `export_svg(sch, out_svg, *, dark, timeout_sec=XSCHEM_DEFAULT_TIMEOUT_SEC, should_stop=None)`:
  1. Check `sch.is_file()`.
  2. Run
     `xschem -q -x --tcl "set dark_colorscheme 1|0; <private conf>" --command "xschem print svg {<out_svg>} 40000 28000" <sch>`.
     The braces keep a path with spaces literal for Tcl.
  3. Require that `out_svg` (deleted first) was written and holds at least one
     drawing element; otherwise raise RuntimeError.

  Never use `--svg --plotfile` (finding 1); a comment in the code says why.
- `_private_conf_tcl(folder)` gives both preview commands their own
  `USER_CONF_DIR` (finding 10).
- `hierarchy_netlist(sch, out_dir, *, timeout_sec, should_stop) -> str` runs
  `xschem -n --spice -q -x --tcl <private conf> -o <out_dir> <sch>` into a private folder that is
  emptied first, and returns the netlist text. Unlike `run_xschem`, it does not
  raise on missing symbols; the caller reports them.
- `schematic_tree(netlist) -> SchematicNode | None` is a pure function:
  - It joins `+` continuation lines.
  - It maps each `** sch_path:` to the next `.subckt`; the one before any
    `.subckt` belongs to the testbench.
  - It takes an instance's cell as the last token before the first
    `name=value`.
  - It builds the tree from the cells that have a `sch_path` (finding 7), with
    a guard against cycles.
  - Cells with a `sch_path` but no caller follow under the root with
    `simulated=False`, so every `sch_path` is in the tree.

  A node is `SchematicNode(instance, cell, sch, path, children, simulated)`, and the root's
  instance is the testbench name. A node's instance path (`x1.x3`) is the
  SPICE hierarchy name that users write in vector names, and the tab shows it.
- `missing_by_schematic(netlist)` applies `missing_symbols` to the part of each
  schematic, so the warning names the schematic too.

### Service (`chipify/uikit/services/schematic_preview.py`, no Qt)

- `testbench_schematics(document) -> list[BenchSchematic]` reads the
  document's `tests:` through `yaml_editor_service.get_tests_dict`. Each entry
  has the testbench name, and either its `.sch` path (through `safe_tb_path`)
  or a note saying why it has none: `source: netlist`, a path outside the
  testbench folder, or a missing file.
- `hierarchy(sch, *, refresh=False, should_stop=None) -> Hierarchy` returns the
  tree plus the missing symbols. It netlists into
  `FAST_TMP/schematic_preview/` and caches the result in memory per testbench,
  keyed by the stat signature (mtime_ns, size) of every schematic in the last
  tree and the symbol beside it. Editing any of them re-netlists, and *Refresh*
  always does. *Refresh* also covers `xschemrc` and library edits, which the key
  cannot see. `changed(sch)` compares the signature without running xschem.
- `render_svg(sch, *, dark, should_stop=None) -> bytes` exports into the same
  folder and returns the bytes, after `screen_lines` has set the line widths
  (wires 1.5 px, buses 3 px, dashes 5 px, at every zoom). It keeps no cache: an export costs 0.06 to
  0.13 s, and a cache keyed on `.sch` files would miss edited `.sym` files,
  which also change the picture.
- The service never polls the simulation's abort flag. *Stop Simulation* must
  not blank the preview, and the preview must not depend on a run's flag.

### Worker (`chipify/gui_qt/services/schematic_loader.py`)

The worker follows the overlay loader's pattern (`overlay_loader.py:37-58`,
`140-200`), on its own single-thread pool (`SingleThreadPool` in
`gui_qt/services/worker_pool.py`, shared code with the overlay loader) so that a 1.3 s netlist
never holds up waveform loads. A generation counter drops stale results.
Cancelling sets the event that `should_stop` reads, which kills xschem. The
pool shuts down on `aboutToQuit`, like the overlay pool.

### Tab (`chipify/gui_qt/tabs/schematic_tab.py`)

- **Layout.** The left column holds a testbench combo, the hierarchy tree
  (`instance · cell`, top level expanded), *Refresh* and *Open in xschem*.
  The right side is a `QGraphicsView` showing a `QGraphicsSvgItem` over a
  `QSvgRenderer` built from the bytes. The view zooms with the wheel under the
  mouse, pans by dragging, and has *Fit*; it fits every new schematic until
  the user zooms. A status line shows the instance path and the `.sch` path.
- **Messages instead of a picture.** The view shows a message when xschem is
  not on `PATH`, when QtSvg cannot be imported (finding 5), when the testbench
  is an imported netlist, when the `.sch` is missing, and when xschem fails or
  times out (with the log tail). Missing symbols are shown as a warning above
  the picture, which still renders. The warning says what a run does: ngspice
  stops with an error, VACASK's direct netlist drops the instance silently.
- **Colours follow the theme.** The light theme uses xschem's light scheme;
  night and dark use the dark scheme (night's `#000000` equals xschem's
  background). `theme.is_light` decides, for `theme.plot_theme` as well.
- **Loads only when shown.** Every load starts xschem. Unlike the plot tabs,
  the tab therefore never draws in a window that has not been shown:
  `helpers.hidden_in_shown_window` would let it draw while the main window is
  still being built, that is, at startup. The tab rereads the testbench list
  on every show. On a datasheet or theme change it reloads if it is visible,
  and otherwise marks itself stale. Tests call its reload method directly.
- **Edits show up by themselves.** On show and when the window becomes active
  again, the tab runs `changed` on the worker (stats are slow on a mounted
  project) and redraws only if a file changed. A reload of the same testbench
  keeps the selected schematic and the zoom, and falls back to the top level if
  that schematic is gone.
- ***Open in xschem*** calls
  `QProcess.startDetached("xschem", [sch], PROJECT_ROOT)` for the selected
  schematic or sub-schematic, so symbols resolve as they do in the preview and
  in a run. It is disabled when xschem is not found. The issue named "no edit"
  as the web viewer's drawback; this button is the edit path.
- QtSvg is imported inside the tab, guarded; nothing else in the GUI imports
  it.

### Main window (`chipify/gui_qt/main_window.py`)

- `SchematicTab` becomes the second tab, after Datasheet Editor (`_build_ui`,
  115-129), because it belongs to the datasheet, not to the results.
- `_on_datasheet_changed` (529-538) and `set_active_datasheet` (540-547) tell
  the tab that the datasheet changed. `_apply_appearance_now` (362-380) tells
  it that the theme changed.

### Docs

- `CHANGELOG.md`: an entry under [Unreleased] Added.
- `README.md`: a Features line. The Prerequisites note (64-66) says that only
  QtCore/QtGui/QtWidgets are used; add QtSvg/QtSvgWidgets, which are still in
  Essentials. Make the same change to the comment in `setup.py:37-45`.
- `context.md`: a constraints section covering `print svg` (never `--svg`),
  the project root as cwd, the preview's own folder under `FAST_TMP`, the tree
  built from the SPICE netlist's `sch_path`, no abort-flag polling, loading
  only when shown, and QtSvg as optional. Also add the tab to the `gui_qt/`
  listing.
- The change adds no datasheet key, CLI flag or plugin API, so it needs no
  editor field and no `PLUGINS.md` change.

## Not in this plan

- **Click-through on symbols.** The SVG has no instance groups or ids
  (finding 4), so this would need instance geometry from the `.sch` plus
  symbol resolution: about 2 to 3 more days. The tree already navigates.
- **Annotating the picture** with a run's parameter values or operating point.
- **A schematic page in the PDF report, a dashboard cell, an SVG export
  button.** The preview is not a plot, so the rule that every plot gets
  exports and a dashboard cell does not apply.
- **Showing imported netlists** (`source: netlist`) as text.
- **Missing-symbol detection in spectre netlists for runs.** `run_xschem`
  stays as it is.

## Tests

- `tests/test_xschem.py`:
  - `schematic_tree` on netlists shaped like the probed ones: the testbench's
    `sch_path`, a nested subcircuit, PDK `X` leaves excluded, continuation
    lines, parameters, one cell under two instances, a missing symbol, and a
    netlist with no `sch_path` at all.
  - The `export_svg` command line through the existing fake Popen: `print svg`
    with the explicit canvas, never `--svg`; the private conf folder; the colour scheme; the cwd.
  - A missing `.sch` is rejected before any Popen, an SVG without drawing
    elements is rejected, and timeout and stop both kill xschem.
  - `run_xschem` is unchanged after the extraction (the existing tests).
- `tests/test_schematic_preview.py`: the testbench list, including `source:
  netlist` and a path outside the testbench folder; the tree cache
  re-netlists when a child `.sch` changes and on refresh; the service never
  reads the abort flag.
- Offscreen GUI:
  - The tab exists after Datasheet Editor (update `test_plot_tabs_present`)
    and lists an unsaved testbench.
  - It shows its message for an imported netlist, for no xschem (no process is
    started) and for no QtSvg (import monkeypatched).
  - With the service stubbed: a fixture SVG is shown and fitted, a tree click
    asks for the child, a theme switch asks for the other scheme, and a hidden
    tab does not start xschem.
  - Tests that need QtSvg use `pytest.importorskip("PySide6.QtSvgWidgets")`.
    They run in CI, which installs the pip wheels, and skip wherever QtSvg is
    missing. One draws a wire, a bus and a dashed line in the real view and
    measures them in pixels.

## Verification

- The full suite offscreen, the CI mypy set, and the Linux CI check (pip
  PySide6-Essentials, so the QtSvg tests run there).
- In IIC-OSIC-TOOLS, with real xschem, on copies of the source-follower
  example:
  - both colour schemes, the child schematic and the VACASK bench;
  - a copy with the DUT symbol removed (warning plus picture);
  - a multi-level testbench, for the timing;
  - the examples' verifier for the netlisting path, because `run_xschem`
    changes.
- Offscreen screenshots of the tab in the night and light themes, taken in the
  container (where QtSvg works) and looked at.
- A mutation check: each of these must fail a test: `--svg --plotfile` instead
  of `print svg`, PDK leaves in the tree, no `.sch` check, and abort-flag
  polling in the preview.
