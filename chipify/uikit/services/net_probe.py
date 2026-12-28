# Copyright (c) 2026 Santiago Hofwimmer
"""
net_probe.py – Nets picked in the Schematic tab, without Qt.

Finds the net under the mouse, says which analyses of a testbench could record
it, and finds the datasheet entries and CSV columns that do. A net is named as
the simulator names it from the testbench (``x1.tail``); a captured signal is
``v(x1.tail)``.
"""
from __future__ import annotations

import csv
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from chipify.analyses import SCHEMA_KEY_TO_CLASS, net_of
from chipify.engines.xschem import NetShape
from chipify.uikit.services.yaml_editor_service import get_tests_dict

#: ``Analysis.kind`` -> datasheet key, for the analyses whose vectors are node
#: voltages. A noise analysis has none.
KIND_KEYS: dict[str, str] = {
    cls.kind: key for key, cls in SCHEMA_KEY_TO_CLASS.items() if cls.kind != "noise"}

_GROUND = frozenset({"0", "gnd"})

#: Testbenches switch code off with ``{% if False %}``.
_RE_DISABLED = re.compile(r"\{%-?\s*if\s+(?:False|false|0)\s*-?%\}.*?\{%-?\s*endif\s*-?%\}", re.DOTALL)
_RE_VACASK_ANALYSIS = re.compile(r"^\s*analysis\s+\S+\s+(\w+)")
_RE_VACASK_SWEEP = re.compile(r"^\s*sweep\s+\w+\s+\w+\s*=")


def is_ground(net: str) -> bool:
    return net.lower() in _GROUND


def signal_name(net: str) -> str:
    """The signal that captures *net*, in the schematic's case: ngspice ignores
    the case, VACASK's ``save`` does not."""
    return f"v({net})"


# ── The net under the mouse ───────────────────────────────────────────────────

def _distance(s: NetShape, x: float, y: float) -> float:
    """From (x, y) to the line from (x1, y1) to (x2, y2); a pin is a point."""
    dx, dy = s.x2 - s.x1, s.y2 - s.y1
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else ((x - s.x1) * dx + (y - s.y1) * dy) / length
    t = min(1.0, max(0.0, t))
    return math.hypot(x - s.x1 - t * dx, y - s.y1 - t * dy)


def net_at(shapes: Iterable[NetShape], x: float, y: float,
           tolerance: float) -> NetShape | None:
    """The nearest wire or pin within *tolerance*, else the label under (x, y)."""
    best: tuple[float, NetShape] | None = None
    label: tuple[float, NetShape] | None = None
    for s in shapes:
        if s.kind == "label":
            x1, x2 = sorted((s.x1, s.x2))
            y1, y2 = sorted((s.y1, s.y2))
            size = (x2 - x1) * (y2 - y1)
            if x1 <= x <= x2 and y1 <= y <= y2 and (label is None or size < label[0]):
                label = (size, s)
            continue
        d = _distance(s, x, y)
        if d <= tolerance and (best is None or d < best[0]):
            best = (d, s)
    hit = best or label
    return hit[1] if hit else None


def shapes_of(shapes: Iterable[NetShape], nets: Iterable[str]) -> list[NetShape]:
    """The wires and pins on any of *nets*; a bus that contains one counts."""
    wanted = {n.lower() for n in nets}
    return [s for s in shapes
            if s.kind != "label" and any(n.lower() in wanted for n in s.nets)]


# ── What a testbench can record ───────────────────────────────────────────────

def _active_lines(text: str) -> list[str]:
    return [line.strip() for line in _RE_DISABLED.sub("", text).splitlines()]


def ngspice_analyses(netlist: str) -> tuple[str, ...]:
    """The kinds of :data:`KIND_KEYS` an ngspice netlist runs, from the commands
    of its control blocks and its ``.tran``/``.dc``/``.ac`` cards."""
    names = {"tran": "transient", "dc": "dc", "ac": "ac"}
    found: set[str] = set()
    control = False
    for line in _active_lines(netlist):
        for command in line.split(";"):
            words = command.lower().split()
            if not words:
                continue
            if words[0] in (".control", ".endc"):
                control = words[0] == ".control"
            elif words[0].startswith("."):
                found.add(names.get(words[0][1:], ""))
            elif control:
                found.add(names.get(words[0], ""))
    return tuple(k for k in KIND_KEYS if k in found)


def vacask_analyses(text: str) -> tuple[str, ...]:
    """The same for the native control blocks in a ``.sch`` file. A DC sweep is
    an operating point inside a ``sweep``."""
    found: set[str] = set()
    sweep = False
    for line in _active_lines(text):
        if _RE_VACASK_SWEEP.match(line):
            sweep = True
        m = _RE_VACASK_ANALYSIS.match(line)
        if m:
            kind = m.group(1).lower()
            if kind == "op" and sweep:
                found.add("dc")
            found.add({"tran": "transient", "ac": "ac"}.get(kind, ""))
            sweep = False
    return tuple(k for k in KIND_KEYS if k in found)


def _bench(document: dict[str, Any], testbench: str) -> dict[str, Any]:
    _, tests = get_tests_dict(document if isinstance(document, dict) else {})
    data = next((v for k, v in tests.items() if str(k) == testbench), None)
    return data if isinstance(data, dict) else {}


def bench_analyses(document: dict[str, Any], testbench: str, default_engine: str,
                   ngspice: tuple[str, ...], vacask: tuple[str, ...]) -> tuple[str, ...]:
    """The kinds *testbench* can record a net in: those its engine's control
    block runs, and those the datasheet captures already.

    A VACASK bench without native analyses is converted from its ngspice ones.
    """
    data = _bench(document, testbench)
    engine = str(data.get("engine") or default_engine).strip().lower()
    runs = (vacask or ngspice) if engine == "vacask" else ngspice
    return tuple(k for k, key in KIND_KEYS.items() if k in runs or data.get(key))


# ── What records a net ────────────────────────────────────────────────────────

def _key(signal: str) -> str | None:
    """The net a signal means, comparable between its spellings: ``v(x1.tail)``,
    ``x1.tail``, ``"d[3]"``, VACASK's ``x1:tail``. None for a current."""
    net = net_of(signal) or signal.strip().strip("\"'")
    if not net or "(" in net:
        return None
    return net.lower().replace(":", ".")


def _entries(data: Mapping[str, Any], key: str) -> list[tuple[str, str]]:
    """``[(testbench signal, chipify's name), …]`` of one ``*_signals`` list."""
    raw = data.get(key)
    out: list[tuple[str, str]] = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict):
            signal = str(entry.get("signal") or "").strip()
            alias = str(entry.get("alias") or "").strip()
        else:
            signal, alias = str(entry).strip(), ""
        if signal:
            out.append((signal, alias or signal))
    return out


def captured(document: dict[str, Any], testbench: str, net: str) -> dict[str, str]:
    """``{kind: chipify's name}`` of the datasheet entries that record *net*."""
    data = _bench(document, testbench)
    wanted = _key(net)
    out: dict[str, str] = {}
    for kind, key in KIND_KEYS.items():
        for signal, name in _entries(data, key):
            if _key(signal) == wanted:
                out.setdefault(kind, name)
    return out


def recorded_columns(adir: str, run_ids: Sequence[str], testbench: str,
                     kind: str) -> tuple[str, ...]:
    """The signals a run's CSV files hold for *testbench*, read from the first
    file there is; empty without one."""
    from chipify import overlay_data

    if not adir:
        return ()
    # By name first: listing a sweep's folder is slow on a mounted project.
    path = next((p for rid in run_ids[:20]
                 if (p := Path(adir) / overlay_data.csv_name(rid, testbench)).is_file()), None)
    if path is None:
        files = overlay_data.matched_files(adir, run_ids, testbench)
        if not files:
            return ()
        path = Path(files[0][1])
    try:
        with path.open(encoding="utf-8", newline="") as fh:
            columns = next(csv.reader(fh), [])[1:]
    except OSError:
        return ()
    if kind == "ac":
        columns = [c[:-4] for c in columns if c.endswith("_mag")]
    return tuple(columns)


def recorded_name(columns: Iterable[str], net: str, name: str | None) -> str | None:
    """Which of a run's :func:`recorded_columns` holds *net*, None when the run
    did not record it.

    The files are the only proof: a loaded run is read with the current
    datasheet, which lists a net that was added after it. *name* is that
    datasheet's name for it, which an alias can make anything; without one the
    column is recognised by the net.
    """
    columns = list(columns)
    if name in columns:
        return name
    return next((c for c in columns if _key(c) == _key(net)), None)


def set_signal(document: dict[str, Any], testbench: str, kind: str, net: str,
               on: bool) -> bool:
    """Add *net* to the signals *testbench* captures in *kind*, or remove every
    entry that records it. Changes *document*; True when it did."""
    test_key, tests = get_tests_dict(document)
    name = next((k for k in tests if str(k) == testbench), None)
    if name is None:
        return False
    if (net_name := captured(document, testbench, net).get(kind)) is not None and on:
        return False
    if not isinstance(tests[name], dict):
        tests[name] = {}
    data, key = tests[name], KIND_KEYS[kind]
    entries = list(data[key]) if isinstance(data.get(key), list) else []
    if on:
        entries.append(signal_name(net))
    elif net_name is None:
        return False
    else:
        entries = [e for e in entries if _key(str(
            e.get("signal") if isinstance(e, dict) else e)) != _key(net)]
    if entries:
        data[key] = entries
    else:
        data.pop(key, None)
    return True
