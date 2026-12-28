# Copyright (c) 2026 Santiago Hofwimmer
"""
schematic_preview.py – What the GUI's Schematic tab shows, without Qt.

The tab shows each testbench of the datasheet as xschem draws it
(:func:`chipify.engines.xschem.export_svg`) and the schematics below it as a
tree read from a SPICE netlist (:func:`chipify.engines.xschem.schematic_tree`).
Both run xschem, so the tab calls these functions on a worker thread.

Nothing here belongs to a run: files go to ``FAST_TMP/schematic_preview/``
(``run_xschem`` reads only the direct entries of ``FAST_TMP``), and xschem is
stopped by the caller's own *should_stop*, never by the simulation's abort
flag: *Stop Simulation* must not blank the preview, and a run's flag must not
break it.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chipify import settings
from chipify.engines import xschem as _xs
from chipify.engines.xschem import Area, NetlistNets, NetShape, SchematicNode
from chipify.uikit.services import net_probe
from chipify.uikit.services.yaml_editor_service import get_tests_dict

PREVIEW_DIR_NAME = "schematic_preview"

#: Line widths on screen, in pixels at every zoom (:func:`screen_lines`).
WIRE_PX = 1.5
BUS_PX = 3
DASH_PX = "5,5"

_RE_LAYER_RULE = re.compile(r"\.(l\d+)\s*\{([^}]*)\}")
_RE_DRAWN = re.compile(r'<\w+ class="(l\d+)"[^>]*>')
_RE_STYLE = re.compile(r'\s*style="([^"]*)"')
_RE_STROKE_WIDTH = re.compile(r"stroke-width:\s*[\d.eE+-]+;?")
_RE_DASHES = re.compile(r'stroke-dasharray="[^"]*"')


@dataclass(frozen=True)
class BenchSchematic:
    """A testbench of the datasheet and the schematic the tab can show.

    *sch* is None when there is nothing to show; *note* then says why.
    """

    name: str
    sch: Path | None
    note: str = ""


@dataclass(frozen=True)
class Hierarchy:
    """A testbench's tree of schematics and the instances xschem left out,
    as :func:`chipify.engines.xschem.missing_by_schematic` names them."""

    root: SchematicNode
    missing: tuple[str, ...] = ()
    #: The nets of the simulated netlist, None when unknown.
    nets: NetlistNets | None = None
    #: The analyses with node voltages that the ngspice and the VACASK control
    #: blocks run (:func:`chipify.uikit.services.net_probe.bench_analyses`).
    ngspice_analyses: tuple[str, ...] = ()
    vacask_analyses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Picture:
    """A schematic's SVG and the area it shows (None: nets cannot be placed)."""

    svg: bytes
    area: Area | None = None


def preview_dir() -> Path:
    return Path(settings.FAST_TMP) / PREVIEW_DIR_NAME


def xschem_available() -> bool:
    return shutil.which("xschem") is not None


def testbench_schematics(document: dict[str, Any]) -> list[BenchSchematic]:
    """The datasheet's testbenches, in order, with their schematics.

    *document* is the datasheet as the editor shows it, so a testbench added
    but not saved yet is listed too.
    """
    _, tests = get_tests_dict(document if isinstance(document, dict) else {})
    out: list[BenchSchematic] = []
    for raw_name, data in tests.items():
        name = str(raw_name)
        cfg = data if isinstance(data, dict) else {}
        source = str(cfg.get("source") or "xschem").strip().lower()
        if source == "netlist":
            out.append(BenchSchematic(name, None, (
                f"'{name}' is an imported netlist (source: netlist): "
                f"there is no schematic to show.")))
            continue
        try:
            sch = _xs.safe_tb_path(name)
        except ValueError as exc:
            out.append(BenchSchematic(name, None, str(exc)))
            continue
        if not sch.is_file():
            out.append(BenchSchematic(name, None, f"Schematic {sch} not found."))
            continue
        out.append(BenchSchematic(name, sch))
    return out


def _tag(path: Path) -> str:
    return hashlib.md5(str(path).encode("utf-8")).hexdigest()[:12]


def _signature(paths: list[Path]) -> tuple[tuple[str, int, int], ...]:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), -1, -1))
    return tuple(sig)


def tree_schematics(node: SchematicNode) -> list[Path]:
    """Every schematic in *node*'s tree, each once, root first."""
    seen: dict[str, Path] = {}
    stack = [node]
    while stack:
        n = stack.pop()
        seen.setdefault(str(n.sch), n.sch)
        stack.extend(reversed(n.children))
    return list(seen.values())


def _watched(root: SchematicNode) -> list[Path]:
    """The files that change the preview: each schematic and the symbol beside
    it (which may not exist), as its parent draws it."""
    return [p for sch in tree_schematics(root) for p in (sch, sch.with_suffix(".sym"))]


_tree_cache: dict[str, tuple[tuple[tuple[str, int, int], ...], Hierarchy]] = {}
#: The nets of a testbench's sheets, by instance path and pictured area. Dropped
#: with the testbench's tree: an edit anywhere can rename them.
_nets_cache: dict[str, dict[tuple[str, Area], list[NetShape]]] = {}
_tree_lock = threading.Lock()


def hierarchy(
    sch: Path,
    *,
    refresh: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> Hierarchy:
    """*sch*'s tree of schematics, from a SPICE netlist xschem writes.

    Cached under the stat signature of every schematic in the tree and the
    symbol beside it, so editing any of them netlists again. Edits the signature
    cannot see (the ``xschemrc``, a library) need *refresh*, the Refresh button.
    """
    key = str(sch)
    with _tree_lock:
        cached = _tree_cache.get(key)
    if cached is not None and not refresh:
        sig, hier = cached
        if _signature(_watched(hier.root)) == sig:
            return hier
    with _tree_lock:        # dropped, so changed() does not retry a failure
        _tree_cache.pop(key, None)
        _nets_cache.pop(key, None)
    text = _xs.hierarchy_netlist(sch, preview_dir() / f"net_{_tag(sch)}",
                                 should_stop=should_stop)
    root = _xs.schematic_tree(text) or SchematicNode(sch.stem, sch.stem, sch)
    # The netlist holds the ngspice control block, but not VACASK's.
    sch_text = sch.read_text(encoding="utf-8", errors="replace") if sch.is_file() else ""
    hier = Hierarchy(root, tuple(_xs.missing_by_schematic(text)), NetlistNets(text),
                     net_probe.ngspice_analyses(text), net_probe.vacask_analyses(sch_text))
    with _tree_lock:
        _tree_cache[key] = (_signature(_watched(root)), hier)
    return hier


def net_shapes(
    bench: Path,
    node: SchematicNode,
    area: Area,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> list[NetShape]:
    """The nets on *node*'s sheet below the testbench *bench*, placed on the
    picture that shows *area*. Cached until the tree is netlisted again."""
    key = (node.path, area)
    with _tree_lock:
        cached = _nets_cache.get(str(bench), {}).get(key)
    if cached is not None:
        return cached
    shapes = _xs.sheet_nets(bench, node.path, node.sch, area,
                            preview_dir() / f"net_{_tag(bench)}", should_stop=should_stop)
    with _tree_lock:
        _nets_cache.setdefault(str(bench), {})[key] = shapes
    return shapes


def changed(sch: Path) -> bool:
    """True when a file of *sch*'s cached tree was edited since it was read;
    False without a cached tree (none yet, or the last netlist failed).

    For a worker thread: a stat takes 4 to 8 ms on a Docker-mounted project.
    """
    with _tree_lock:
        cached = _tree_cache.get(str(sch))
    return cached is not None and _signature(_watched(cached[1].root)) != cached[0]


def screen_lines(svg: str) -> str:
    """*svg* as xschem exports it, with lines a screen shows.

    Headless xschem writes every line 0.24 wide whatever the canvas, nearly
    invisible on 1000 pixels and gone on ``SVG_CANVAS``. Fixed pixel widths keep
    lines visible at fit size and apart when zoomed in. Buses, whose width
    xschem writes inline, and dashes, which are in canvas units, change too.

    Those two get the whole pen of their layer inline: before Qt 6.10, one
    stroke property on an element hides the stylesheet's others, and a bus or a
    dashed line without its colour is not drawn at all.
    """
    style, end, body = svg.partition("</style>")
    if not end:
        return svg
    pens = {layer: "; ".join(d.strip() for d in rule.split(";")
                             if d.strip().startswith("stroke") and "stroke-width" not in d)
            for layer, rule in _RE_LAYER_RULE.findall(style)}

    def pen_inline(m: re.Match[str]) -> str:
        tag, layer = m.group(0), m.group(1)
        bus = _RE_STROKE_WIDTH.search(tag) is not None
        if not bus and "stroke-dasharray" not in tag:
            return tag
        inline = _RE_STYLE.search(tag)
        rest = _RE_STROKE_WIDTH.sub("", inline.group(1)).strip() if inline else ""
        tag = _RE_DASHES.sub(f'stroke-dasharray="{DASH_PX}"', _RE_STYLE.sub("", tag))
        pen = f"{pens.get(layer, '')}; {_width(BUS_PX if bus else WIRE_PX)} {rest}"
        return tag.replace(f'class="{layer}"', f'class="{layer}" style="{pen.strip()}"', 1)

    return (_RE_STROKE_WIDTH.sub(_width(WIRE_PX), style) + end
            + _RE_DRAWN.sub(pen_inline, body))


def _width(px: float) -> str:
    return f"stroke-width: {px}; vector-effect: non-scaling-stroke;"


def render_svg(
    sch: Path,
    *,
    dark: bool,
    should_stop: Callable[[], bool] | None = None,
) -> Picture:
    """*sch* as xschem draws it, with :func:`screen_lines`.

    Not cached: an export takes about 0.06 to 0.13 s, and a cache keyed on the
    ``.sch`` would miss an edited ``.sym``, which changes the picture too.
    """
    out = preview_dir() / f"{_tag(sch)}_{'dark' if dark else 'light'}.svg"
    area = _xs.export_svg(sch, out, dark=dark, should_stop=should_stop)
    svg = screen_lines(out.read_text(encoding="utf-8", errors="replace"))
    return Picture(svg.encode("utf-8"), area)


def clear_cache() -> None:
    with _tree_lock:
        _tree_cache.clear()
        _nets_cache.clear()
