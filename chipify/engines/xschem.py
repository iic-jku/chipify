# Copyright (c) 2026 Santiago Hofwimmer
"""
xschem.py – Schematic → netlist generation via Xschem in batch mode.

Shared by every engine whose netlists come from xschem schematics
(:class:`~chipify.engines.ngspice.NgspiceSimulator` uses ``spice`` mode,
:class:`~chipify.engines.vacask.VacaskSimulator` uses ``spectre`` mode or the
ng2vc conversion path). A new engine whose simulator reads one of these two
syntaxes can call :func:`run_xschem` directly from its
``generate_test_template``.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from chipify import settings
from chipify.engines.abort import is_aborted

log = logging.getLogger("chipify.engines.xschem")

XSCHEM_DEFAULT_TIMEOUT_SEC = 60

_XSCHEM_NETLIST_EXTS = (".spice", ".sim", ".spectre", ".scs", ".spc", ".sp", ".cdl", ".cir")

#: The comment xschem writes in a SPICE netlist in place of an instance whose
#: symbol it could not find: ``*  x1 -  source_follower  IS MISSING !!!!``.
_RE_MISSING_SYMBOL = re.compile(r"^\*\s*(\S+)\s+-\s+(\S+)\s+IS MISSING", re.MULTILINE)


def missing_symbols(netlist: str) -> list[str]:
    """Instances xschem left out of *netlist* because their symbol was missing.

    xschem still exits normally and writes the rest of the netlist, so the
    simulation ran without that block and failed later or, worse, not at all.
    ``--spectre`` netlists drop such an instance without any marker.
    """
    return [f"{inst} ({sym})" for inst, sym in _RE_MISSING_SYMBOL.findall(netlist)]


def safe_tb_path(tb_name: str) -> Path:
    """Return the absolute testbench .sch path, raising ValueError on traversal attempts."""
    # os.path.normpath collapses '..' lexically without touching the filesystem;
    # pathlib has no equivalent, so the historical containment check is kept as-is.
    base = os.path.normpath(settings.TB_DIR)
    full = os.path.normpath(os.path.join(settings.TB_DIR, tb_name + ".sch"))
    if not full.startswith(base + os.sep) and full != base:
        raise ValueError(
            f"Testbench path {tb_name!r} escapes TB_DIR ({settings.TB_DIR!r})."
        )
    return Path(full)


def safe_tb_file(name: str) -> Path:
    """Resolve a netlist filename (under TB_DIR) to an existing file.

    Like :func:`safe_tb_path` but uses *name* verbatim (no forced ``.sch``), so a
    testbench with ``source: netlist`` can load its deck at e.g.
    ``tb/<tb_path>.spice`` / ``tb/<tb_path>.sim``. Guards against path traversal
    out of TB_DIR and raises FileNotFoundError if the file is missing.
    """
    base = os.path.normpath(settings.TB_DIR)
    full = os.path.normpath(os.path.join(settings.TB_DIR, name))
    if not full.startswith(base + os.sep) and full != base:
        raise ValueError(
            f"Netlist path {name!r} escapes TB_DIR ({settings.TB_DIR!r})."
        )
    path = Path(full)
    if not path.is_file():
        raise FileNotFoundError(
            f"Imported netlist {name!r} not found at {full} "
            f"(expected under TB_DIR {settings.TB_DIR!r})."
        )
    return path


def _read_log_tail(log_path: Path, n_lines: int = 60) -> str:
    try:
        with open(log_path, "r") as lf:
            return "".join(lf.readlines()[-n_lines:]).strip()
    except OSError:
        return "<log unavailable>"


def _snapshot_dir(path: Path) -> set:
    try:
        return {p.name for p in Path(path).iterdir()}
    except OSError:
        return set()


def _safe_rel(path: Path) -> str:
    """``os.path.relpath`` that never raises.

    On Windows, relpath raises ValueError when *path* and the cwd are on
    different drives (e.g. temp on C:, project on D:); fall back to the
    absolute path rather than turning a log statement into a failure.
    """
    try:
        return os.path.relpath(path)
    except ValueError:
        return str(path)


def _run_xschem_process(
    cmd: list[str],
    log_path: Path,
    timeout_sec: float,
    should_stop: Callable[[], bool],
    stop_message: str,
    poll_s: float = 0.2,
) -> tuple[int | None, bool]:
    """Run one batch xschem command from the project root; ``(rc, timed_out)``.

    The one process loop for every xschem call (netlisting for a run, the
    schematic preview's netlist and SVG export). xschem runs with
    ``cwd=PROJECT_ROOT`` because relative symbol paths, ``XSCHEM_LIBRARY_PATH``
    entries and the project's ``xschemrc`` all resolve against its cwd.
    *should_stop* is polled while it runs: a run passes the simulation's abort
    flag, the preview its own cancel event. A stop kills xschem and raises
    ``InterruptedError(stop_message)``; a timeout kills it and returns
    ``timed_out=True`` after the log file is closed, so the caller can quote it.
    """
    project_root = Path(settings.PROJECT_ROOT)
    log.info("Xschem env: HOME=%s XSCHEM_SHAREDIR=%s PATH=%s cwd=%s",
             os.environ.get("HOME"), os.environ.get("XSCHEM_SHAREDIR"),
             os.environ.get("PATH", "")[:200], project_root)
    process = None
    try:
        with open(log_path, "w") as log_fh:
            process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=project_root,
            )
            # Send EOF immediately so xschem doesn't block on / get confused by
            # an inherited stdin handle (Qt GUI parents often hand the child a
            # closed or non-readable stdin). This is the portable replacement
            # for stdin=DEVNULL, which fails in containers without /dev/null.
            try:
                process.stdin.close()
            except Exception:
                pass
            log.info("Xschem PID=%d cmd=%s", process.pid, ' '.join(cmd))
            start = time.monotonic()
            while process.poll() is None:
                if should_stop():
                    process.kill()
                    raise InterruptedError(stop_message)
                if time.monotonic() - start > timeout_sec:
                    process.kill()
                    try:
                        process.wait(timeout=5)
                    except Exception:
                        pass
                    return process.returncode, True
                time.sleep(poll_s)
        return process.returncode, False
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=5)
            except Exception:
                pass


def run_xschem(
    xschem_file: str | os.PathLike[str],
    netlist_mode: str = "spice",
    timeout_sec: int = XSCHEM_DEFAULT_TIMEOUT_SEC,
) -> None:
    """Generate a netlist from a schematic via Xschem in batch mode.

    netlist_mode:
      - "spice"   : ngspice-compatible netlist (final file: <stem>.spice)
      - "spectre" : Spectre-syntax netlist for VACASK (final file: <stem>.sim)

    Xschem's output extension depends on the build (often <stem>.spice
    regardless of netlist_type, sometimes .spectre or .scs). We snapshot the
    output dir before/after, take whatever new netlist xschem wrote, and
    rename it to the caller's expected name.
    """
    xschem_file = Path(xschem_file)
    fast_tmp = Path(settings.FAST_TMP)
    project_root = Path(settings.PROJECT_ROOT)
    # xschem itself reports a missing schematic only as "wrote no netlist".
    if not xschem_file.is_file():
        raise RuntimeError(f"Testbench schematic {xschem_file} does not exist.")

    mode = (netlist_mode or "spice").strip().lower()
    if mode not in ("spice", "spectre"):
        raise ValueError(f"Unknown netlist_mode: {netlist_mode!r}")
    log.info("run_xschem: %s (mode=%s)", xschem_file, mode)

    stem = xschem_file.stem
    expected_ext = ".sim" if mode == "spectre" else ".spice"
    out_file = fast_tmp / (stem + expected_ext)
    log_path = fast_tmp / (stem + ".xschem.log")

    # `-n` alone doesn't always trigger the netlist write on every xschem
    # build (observed on 3.4.8RC: schematic loads, "Netlist mode: <default>"
    # is printed, then xschem exits rc=0 with no file). The explicit
    # `--spice` / `--spectre` format flag is what reliably both sets
    # netlist_type and triggers the action.
    # `-s` (simulate) is omitted: chipify runs the simulator itself.
    cmd = ['xschem', '-n']
    if mode == "spectre":
        cmd.append('--spectre')
    else:
        cmd.append('--spice')
    # -q (quit after batch) is mandatory — without it xschem stays open and
    # never returns. -x suppresses the X server attach. Path args are
    # stringified so the cmd list stays ``' '.join``-able for logging.
    cmd += ['-q', '-x', '-o', str(fast_tmp), str(xschem_file)]

    start_ts = time.time()

    try:
        returncode, timed_out = _run_xschem_process(
            cmd, log_path, timeout_sec, is_aborted,
            "Aborted during Xschem netlist generation.")

        if timed_out:
            tail = _read_log_tail(log_path)
            log.error(
                "Xschem timed out after %ds. cmd=%s\n--- xschem log tail (%s) ---\n%s\n--- end log tail ---",
                timeout_sec, ' '.join(cmd), log_path, tail,
            )
            raise RuntimeError(
                f"Xschem netlist generation timed out ({mode}, {timeout_sec}s). "
                f"See {log_path}. log_tail={tail}"
            )

        # Find anything xschem wrote: any netlist-extension file in FAST_TMP
        # or PROJECT_ROOT whose mtime is at/after start_ts. mtime-based
        # detection is more reliable than name-diff (catches overwrites of
        # files that already existed in the before-snapshot).
        def _modified_since(path: Path, since: float) -> list[Path]:
            out: list[Path] = []
            try:
                entries = os.scandir(path)
            except OSError:
                return out
            with entries:
                for e in entries:
                    try:
                        if not e.is_file(follow_symlinks=False):
                            continue
                        if e.stat(follow_symlinks=False).st_mtime >= since - 1.0:
                            out.append(Path(e.path))
                    except OSError:
                        continue
            return out

        # Scan both FAST_TMP (where -o points) and PROJECT_ROOT (cwd) just in
        # case xschem wrote relative to cwd despite the -o flag.
        scan_dirs = [fast_tmp, project_root]
        recent_files: list[Path] = []
        for d in scan_dirs:
            recent_files += _modified_since(d, start_ts)

        netlist_files = [p for p in recent_files
                         if p.suffix.lower() in _XSCHEM_NETLIST_EXTS]
        # Only accept a netlist whose stem matches this schematic. The mtime
        # scan's 1s slack can include the *previous* testbench's netlist when
        # testbenches are generated back-to-back; adopting it here (when
        # xschem exits 0 without writing anything) would silently simulate
        # the wrong circuit. Non-matching files are only logged for diagnosis.
        preferred = [p for p in netlist_files if p.stem == stem]
        chosen_path: Path | None = preferred[0] if preferred else None

        log.info("xschem post-run scan: recent_files=%s netlist_files=%s chosen=%s",
                 [_safe_rel(p) for p in recent_files],
                 [_safe_rel(p) for p in netlist_files],
                 _safe_rel(chosen_path) if chosen_path else "<none>")

        if not chosen_path:
            tail = _read_log_tail(log_path)
            after = _snapshot_dir(fast_tmp)
            raise RuntimeError(
                f"Xschem ran (rc={returncode}) but wrote no netlist "
                f"named {stem!r}. "
                f"recent_files={[str(p) for p in recent_files]}. "
                f"FAST_TMP contents: {sorted(after)}. "
                f"See {log_path}. log_tail={tail}"
            )

        produced = chosen_path
        # Normalize whatever xschem wrote to the caller's expected filename.
        if produced != out_file:
            shutil.move(str(produced), str(out_file))
            log.info("Moved xschem output %s -> %s",
                     _safe_rel(produced), out_file)

        missing = missing_symbols(
            out_file.read_text(encoding="utf-8", errors="replace"))
        if missing:
            raise RuntimeError(
                f"Xschem could not find the symbol of {', '.join(missing)} in "
                f"{xschem_file.name}, so the netlist leaves it out. Relative "
                f"symbol paths and XSCHEM_LIBRARY_PATH entries resolve against "
                f"the project root ({project_root})."
            )

        if returncode != 0:
            log.warning(
                "Xschem returned rc=%d but produced %s. Continuing.",
                returncode, out_file,
            )
        log.info("Xschem netlist generated OK (%s).", mode)
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass
        return

    except InterruptedError:
        raise
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Xschem netlist generation failed ({mode}): {exc}") from exc


# ── Schematic preview ─────────────────────────────────────────────────────────
#
# The GUI's Schematic tab shows a testbench as xschem draws it, and its
# sub-schematics through a tree read from the netlist. Nothing here touches a
# run: the preview writes into its own folder and polls its own cancel flag.

#: Drawing elements of xschem's SVG export. An export without any of them is
#: the background rectangle alone (see :func:`export_svg`).
_RE_SVG_DRAWING = re.compile(r"<(?:path|text|circle|polyline|polygon|line|ellipse|image)\b")

#: ``** sch_path: /abs/path/cell.sch``: xschem writes it on the first line for
#: the netlisted schematic and right before every ``.subckt`` it netlists from a
#: schematic of its own.
_RE_SCH_PATH = re.compile(r"^\*\*\s*sch_path:\s*(.+?)\s*$", re.MULTILINE)

#: Size of the exported picture, in xschem's own 10:7. QtSvg cuts font sizes to
#: whole pixels: on the automatic 1000×700 canvas labels came out up to 43 % too
#: small, and at size 0 (drawn oversized instead) on a large sheet.
SVG_CANVAS = (40000, 28000)


def _never() -> bool:
    return False


def _require_schematic(sch: Path) -> None:
    # Given a path that does not exist, xschem silently exports or netlists its
    # default empty sheet instead of failing.
    if not sch.is_file():
        raise RuntimeError(f"Schematic {sch} does not exist.")


def _private_conf_tcl(folder: Path) -> str:
    """Tcl for ``--tcl`` that makes *folder* xschem's ``USER_CONF_DIR``.

    Every xschem call, headless ones too, puts the schematic on top of the
    *Open recent* list in ``~/.xschem`` (10 entries), so each preview would push
    out one of the user's own. ``--tcl`` runs after the xschemrc files, which
    still apply; the user's ``colors`` are read later, hence the copy.
    """
    conf = folder.as_posix()
    if "{" in conf or "}" in conf:
        # Paths are passed to Tcl in braces, which a brace would end.
        raise ValueError(f"Cannot run the schematic preview in {folder}: "
                         f"braces in the path.")
    return (f"file mkdir {{{conf}}}; file delete {{{conf}/colors}}; "
            f"catch {{file copy $USER_CONF_DIR/colors {{{conf}/colors}}}}; "
            f"set USER_CONF_DIR {{{conf}}}")


def export_svg(
    sch: str | os.PathLike[str],
    out_svg: str | os.PathLike[str],
    *,
    dark: bool = True,
    timeout_sec: float = XSCHEM_DEFAULT_TIMEOUT_SEC,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Export *sch* as xschem draws it into *out_svg*, fitted to the picture.

    Never ``--svg --plotfile``: headless (``-x``) xschem has no window to zoom
    to fit, exports its default 1000×700 view at the origin, and a schematic,
    whose objects sit at negative coordinates, comes out as an empty picture
    (xschem 3.4.8RC, rc 0, no message). ``xschem print svg <file> <w> <h>``
    fits the whole schematic into :data:`SVG_CANVAS`. ``dark_colorscheme`` set
    through ``--tcl`` (which runs after the xschemrc) picks xschem's black or
    white background, so the picture can follow chipify's theme.
    """
    sch = Path(sch)
    out_svg = Path(out_svg)
    _require_schematic(sch)
    target = out_svg.as_posix()
    conf_tcl = _private_conf_tcl(out_svg.parent / "xschem_conf")
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    # Removed first, so a file that exists afterwards was written by this call.
    out_svg.unlink(missing_ok=True)
    log_path = out_svg.with_name(out_svg.stem + ".xschem.log")
    cmd = [
        "xschem", "-q", "-x",
        "--tcl", f"set dark_colorscheme {1 if dark else 0}; {conf_tcl}",
        "--command", f"xschem print svg {{{target}}} {SVG_CANVAS[0]} {SVG_CANVAS[1]}",
        str(sch),
    ]
    _, timed_out = _run_xschem_process(
        cmd, log_path, timeout_sec, should_stop or _never,
        "Schematic export cancelled.", poll_s=0.05)
    if timed_out:
        raise RuntimeError(
            f"Xschem SVG export of {sch.name} timed out ({timeout_sec}s). "
            f"log_tail={_read_log_tail(log_path)}")
    if not out_svg.is_file():
        raise RuntimeError(
            f"Xschem wrote no picture of {sch.name}. "
            f"log_tail={_read_log_tail(log_path)}")
    if not _RE_SVG_DRAWING.search(out_svg.read_text(encoding="utf-8", errors="replace")):
        raise RuntimeError(
            f"Xschem exported an empty picture of {sch.name}: the schematic "
            f"has nothing to draw.")
    try:
        log_path.unlink(missing_ok=True)
    except OSError:
        pass


def hierarchy_netlist(
    sch: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
    *,
    timeout_sec: float = XSCHEM_DEFAULT_TIMEOUT_SEC,
    should_stop: Callable[[], bool] | None = None,
) -> str:
    """Netlist *sch* in SPICE mode into the emptied folder *out_dir*; the text.

    For the preview's hierarchy tree, never for a run: the folder is the
    caller's own (``run_xschem`` scans only the direct entries of ``FAST_TMP``),
    and missing symbols are left to the caller to report instead of raising.
    Always SPICE mode, whatever the testbench's engine: spectre netlists write
    ``// sch_path:`` and drop a missing instance without a marker.
    """
    sch = Path(sch)
    out = Path(out_dir)
    _require_schematic(sch)
    conf_tcl = _private_conf_tcl(out.parent / "xschem_conf")
    if out.is_dir():
        shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / (sch.stem + ".xschem.log")
    cmd = ["xschem", "-n", "--spice", "-q", "-x", "--tcl", conf_tcl,
           "-o", str(out), str(sch)]
    _, timed_out = _run_xschem_process(
        cmd, log_path, timeout_sec, should_stop or _never,
        "Schematic netlisting cancelled.", poll_s=0.05)
    if timed_out:
        raise RuntimeError(
            f"Xschem netlisting of {sch.name} timed out ({timeout_sec}s). "
            f"log_tail={_read_log_tail(log_path)}")
    written = sorted(p for p in out.iterdir()
                     if p.is_file() and p.suffix.lower() in _XSCHEM_NETLIST_EXTS)
    chosen = next((p for p in written if p.stem == sch.stem), None) or (
        written[0] if written else None)
    if chosen is None:
        raise RuntimeError(
            f"Xschem wrote no netlist of {sch.name}. "
            f"log_tail={_read_log_tail(log_path)}")
    return chosen.read_text(encoding="utf-8", errors="replace")


def missing_by_schematic(netlist: str) -> list[str]:
    """:func:`missing_symbols` with the schematic that holds each instance:
    ``C1 (cap_cmim) in mult_cell.sch``."""
    head, *rest = _RE_SCH_PATH.split(netlist)
    found = missing_symbols(head)
    for sch, text in zip(rest[::2], rest[1::2]):
        found += [f"{m} in {Path(sch).name}" for m in missing_symbols(text)]
    return found


@dataclass
class SchematicNode:
    """One schematic in a testbench's hierarchy.

    *instance* is the instance name in its parent (the testbench's own name for
    the root), *cell* the subcircuit, *sch* the schematic xschem netlisted it
    from, and *path* the SPICE hierarchy path (``x1.x3``; ``""`` for the root),
    the prefix of vector names inside it. *simulated* is False for a schematic
    xschem netlisted although no instance uses it; it then has no path.
    """

    instance: str
    cell: str
    sch: Path
    path: str = ""
    children: list["SchematicNode"] = field(default_factory=list)
    simulated: bool = True


def _logical_lines(netlist: str) -> list[str]:
    """Netlist lines with ``+`` continuations joined onto their first line."""
    lines: list[str] = []
    for raw in netlist.splitlines():
        stripped = raw.strip()
        if stripped.startswith("+") and lines:
            lines[-1] += " " + stripped[1:].strip()
        else:
            lines.append(stripped)
    return lines


def _instance_cell(tokens: list[str]) -> str | None:
    """The subcircuit an ``x`` instance line calls: the last token before the
    first ``name=value`` parameter, or None for a line too short to call one."""
    positional: list[str] = []
    for tok in tokens[1:]:
        if "=" in tok:
            break
        positional.append(tok)
    return positional[-1] if positional else None


def schematic_tree(netlist: str) -> SchematicNode | None:
    """The hierarchy of schematics in an xschem SPICE netlist.

    A subcircuit is a child only when the netlist defines it after a
    ``** sch_path:`` line, i.e. xschem netlisted it from a schematic. PDK
    devices are ``X`` instances too (``XM1 d g s b sg13_lv_nmos w=...``), but
    their cell lives in the model library and is left out, as are subcircuits
    from code blocks or ``.include`` files (schematics called inside a code
    block's subcircuit move up to its caller).

    xschem also netlists a cell whose instance it leaves out, e.g. the schematic
    under test with ``spice_ignore=true`` beside its extracted twin. Such cells
    follow under the root with ``simulated=False``, so every ``sch_path`` is in
    the tree. None when the netlist names no schematic at all.
    """
    top: Path | None = None
    pending: Path | None = None
    current: str | None = None                 # None = the top level
    bodies: dict[str | None, list[tuple[str, str]]] = {}
    cell_sch: dict[str, Path] = {}
    cell_name: dict[str, str] = {}             # lower case → as written
    for line in _logical_lines(netlist):
        if not line:
            continue
        m = _RE_SCH_PATH.match(line)
        if m:
            pending = Path(m.group(1))
            if top is None:
                top = pending
            continue
        if line.startswith("*"):
            continue
        tokens = line.split()
        head = tokens[0].lower()
        # A sch_path names the .subckt right after it (comments between),
        # never a later one, e.g. a subcircuit from a code block.
        sch_of_line, pending = pending, None
        if head == ".subckt" and len(tokens) > 1:
            current = tokens[1].lower()
            if sch_of_line is not None:
                cell_sch[current] = sch_of_line
                cell_name[current] = tokens[1]
        elif head == ".ends":
            current = None
        elif head.startswith("x"):
            cell = _instance_cell(tokens)
            if cell is not None:
                bodies.setdefault(current, []).append((tokens[0], cell))
    if top is None:
        return None
    root_key: str | None = None
    if not bodies.get(None):
        # A netlist written as a subcircuit of its own (xschem's top_subckt):
        # the top level is the body of the cell drawn in the top schematic.
        root_key = next((k for k, p in cell_sch.items() if p == top), None)

    placed: set[str] = set()

    def children(cell_key: str | None, prefix: str, seen: frozenset[str],
                 simulated: bool) -> list[SchematicNode]:
        nodes: list[SchematicNode] = []
        for inst, cell in bodies.get(cell_key, []):
            key = cell.lower()
            if key in seen:                             # a cycle
                continue
            path = f"{prefix}.{inst}" if prefix else inst
            below = children(key, path, seen | {key}, simulated)
            if key in cell_sch:
                placed.add(key)
                nodes.append(SchematicNode(inst, cell, cell_sch[key],
                                           path if simulated else "", below, simulated))
            else:                                       # a device or a code block
                nodes += below
        return nodes

    start = frozenset({root_key}) if root_key else frozenset()
    root = SchematicNode(top.stem, top.stem, top, "",
                         children(root_key, "", start, True))
    called = {cell.lower() for body in bodies.values() for _, cell in body}
    for key in sorted(cell_sch, key=lambda k: k in called):   # callers first
        if key not in placed and cell_sch[key] != top:
            name = cell_name[key]
            root.children.append(SchematicNode(
                name, name, cell_sch[key], "",
                children(key, "", frozenset({key}), False), False))
    return root
