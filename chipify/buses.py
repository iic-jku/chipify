# Copyright (c) 2026 Santiago Hofwimmer
"""
buses.py – Buses among the captured signals, and their values.

xschem writes the bus ``out[3..0]`` as the nets ``out3`` … ``out0``, so a run
records its bits as unrelated signals. This module finds them again by name,
reads the datasheet's ``buses:`` settings, decides whether a bus is shown as a
value or as waveforms, and decodes it.

Two rules come from real waveforms:

- **Bits that switch between the same two time points are one change.** An edge
  time interpolated per bit differs by some picoseconds between bits, which
  gave a run of a 4-bit converter 14 values that never existed.
- **Levels alone do not make a bus digital.** The outputs of a comparator bank
  sit at the supplies nearly all the time, but ``00FF`` says little about them;
  they are recognised because they fill up from bit 0 (:class:`BusStats`).

Headless and free of matplotlib and Qt: the overlay loader calls it on a worker
thread, the TeX export without a figure.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import numpy.typing as npt

from chipify.analyses import net_of

Array = npt.NDArray[Any]

#: ``format:`` values and their menu labels. ``auto`` picks ``hex`` or
#: ``analog`` from the waveforms; a single signal is analog unless it is
#: ``logic``.
FORMAT_LABELS: dict[str, str] = {
    "auto": "Automatic", "hex": "Hex", "unsigned": "Unsigned",
    "signed": "Signed", "binary": "Binary", "analog": "Analog",
    "bits": "One lane per bit", "logic": "Logic, one row per bit",
}

#: The formats that show a bus as one value.
VALUE_FORMATS = ("hex", "unsigned", "signed", "binary")

LAYOUTS = ("overlay", "stacked")

#: A bus that never gets above this many volts is all zeros.
MIN_LEVEL = 0.2

#: The automatic format's limits: how much of the time a digital bus may spend
#: between its levels (and how near counts as at a level), and what makes a
#: comparator bank.
MAX_BETWEEN = 0.10
LEVEL_BAND = 0.15
BANK_FILLED = 0.95
BANK_MIN_BITS = 4
BANK_MIN_STATES = 3


# ── Names ────────────────────────────────────────────────────────────────────

_RE_BIT = re.compile(r"^(?P<base>.*?[^\d\[<])(?:\[(?P<sq>\d+)\]|<(?P<an>\d+)>|(?P<no>\d+))$")

#: xschem's name of an unnamed net, on any level: ``net12``, ``x1.net12``.
_RE_AUTO_NET = re.compile(r"(?:^|[.:])#?net$", re.IGNORECASE)


@dataclass(frozen=True)
class Bus:
    """Signals whose names differ only in consecutive numbers."""

    #: The name without the number, as in the datasheet's ``buses:``.
    base: str
    #: The signals, lowest number first.
    bits: tuple[str, ...]
    low: int

    @property
    def name(self) -> str:
        return f"{self.base}[{self.low + len(self.bits) - 1}:{self.low}]"


def _split(signal: str) -> tuple[tuple[str, str, bool], int] | None:
    """``((base, way of writing), number)`` of a possible bus bit."""
    net = net_of(signal)
    text = (net or signal).strip().strip("\"'")
    if net is None and "(" in text:
        return None                              # a current, vm(out1), …
    m = _RE_BIT.match(text)
    if m is None or _RE_AUTO_NET.search(m["base"]):
        return None
    form = next(k for k in ("sq", "an", "no") if m[k] is not None)
    return (m["base"], form, net is not None), int(m[form])


def find_buses(signals: Iterable[str]) -> list[Bus]:
    """The buses among *signals*, in the order of their first bit.

    A group with a missing number is no bus: its value would be wrong.
    """
    groups: dict[tuple[str, str, bool], dict[int, str]] = {}
    for sig in dict.fromkeys(signals):
        hit = _split(sig)
        if hit is not None:
            groups.setdefault(hit[0], {}).setdefault(hit[1], sig)
    out: list[Bus] = []
    taken: set[str] = set()
    for (base, _form, _v), bits in groups.items():
        low, high = min(bits), max(bits)
        if len(bits) < 2 or high - low + 1 != len(bits):
            continue
        bus = Bus(base, tuple(bits[i] for i in range(low, high + 1)), low)
        if bus.name not in taken:                # out3… and v(out3)… both
            taken.add(bus.name)
            out.append(bus)
    return out


def with_buses(signals: Sequence[str]) -> list[tuple[str, Bus | None]]:
    """*signals* with every bus once, in place of its first bit: what a signal
    list offers as ``(name, bus or None)``."""
    first = {bus.bits[0]: bus for bus in find_buses(signals)}
    owner = {sig: bus for bus in first.values() for sig in bus.bits}
    out: list[tuple[str, Bus | None]] = []
    seen: set[str] = set()
    for sig in dict.fromkeys(signals):
        bus = owner.get(sig)
        if bus is None:
            out.append((sig, None))
        elif bus.name not in seen:
            seen.add(bus.name)
            out.append((bus.name, bus))
    return out


def expand(names: Iterable[str], available: Sequence[str]) -> list[str]:
    """*names* with each bus of *available* replaced by its bits."""
    by_name = {bus.name: bus for bus in find_buses(available)}
    out: list[str] = []
    for name in names:
        bus = None if name in available else by_name.get(name)
        out.extend(bus.bits if bus else (name,))
    return list(dict.fromkeys(out))


def collapse(names: Sequence[str], available: Sequence[str]) -> list[str]:
    """*names* with the bits of a bus replaced by it where all are there."""
    wanted = set(names)
    whole = {sig: bus.name for bus in find_buses(available)
             if wanted.issuperset(bus.bits) for sig in bus.bits}
    return list(dict.fromkeys(whole.get(n, n) for n in names))


# ── Settings ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class BusSettings:
    """One entry of the datasheet's ``buses:`` block."""

    format: str = "auto"
    #: Volts or an expression of the parameters; empty for the automatic one.
    threshold: str = ""
    #: True when the lowest number is the most significant bit.
    reverse: bool = False

    def as_yaml(self) -> dict[str, Any]:
        """Only what differs from the default; empty when nothing does."""
        out: dict[str, Any] = {}
        if self.format != "auto":
            out["format"] = self.format
        if self.threshold:
            try:
                out["threshold"] = float(self.threshold)
            except ValueError:
                out["threshold"] = self.threshold
        if self.reverse:
            out["reverse"] = True
        return out


def parse_settings(raw: Any, path: str) -> BusSettings:
    """*raw*, one ``buses:`` entry, checked. Raises ValueError naming *path*."""
    if raw is None:
        return BusSettings()
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a mapping such as {{format: hex}}, "
                         f"got {type(raw).__name__}.")
    unknown = [str(k) for k in raw if k not in ("format", "threshold", "reverse")]
    if unknown:
        raise ValueError(f"{path}: unknown key(s) {unknown}; "
                         "use format, threshold and reverse.")
    fmt = str(raw.get("format") or "auto").strip().lower()
    if fmt not in FORMAT_LABELS:
        raise ValueError(f"{path}.format: unknown format {fmt!r}. Available: "
                         f"{', '.join(FORMAT_LABELS)}.")
    threshold = raw.get("threshold")
    if isinstance(threshold, (bool, dict, list)):
        raise ValueError(f"{path}.threshold: expected a voltage or an expression "
                         f"such as VDD/2, got {threshold!r}.")
    reverse = raw.get("reverse", False)
    if not isinstance(reverse, bool):
        raise ValueError(f"{path}.reverse: expected true or false, got {reverse!r}.")
    return BusSettings(fmt, "" if threshold is None else str(threshold).strip(), reverse)


@dataclass(frozen=True)
class SignalGroup:
    """What one selected name of a stacked plot stands for, as plain values."""

    #: As in the signal list: a signal, or a bus such as ``out[3:0]``.
    name: str
    #: The signals, least significant bit first.
    bits: tuple[str, ...]
    is_bus: bool = False
    format: str = "auto"
    #: ``(run id, volts)`` when the datasheet sets a threshold.
    thresholds: tuple[tuple[str, float], ...] = ()


def make_groups(names: Iterable[str], available: Sequence[str],
                settings: Mapping[str, BusSettings],
                thresholds: Mapping[str, Mapping[str, float]] | None = None,
                ) -> tuple[SignalGroup, ...]:
    """The groups of the selected *names*. *thresholds* holds the evaluated
    ones as ``{key in settings: {run id: volts}}``."""
    by_name = {bus.name: bus for bus in find_buses(available)}
    out: list[SignalGroup] = []
    for name in dict.fromkeys(names):
        bus = None if name in available else by_name.get(name)
        key = bus.base if bus else name
        own = settings.get(key, BusSettings())
        bits = bus.bits if bus else (name,)
        out.append(SignalGroup(
            name, tuple(reversed(bits)) if own.reverse else bits, bus is not None,
            own.format, tuple((thresholds or {}).get(key, {}).items())))
    return tuple(out)


def settings_key(name: str, available: Sequence[str]) -> str:
    """The ``buses:`` key of an entry of the signal list."""
    return next((b.base for b in find_buses(available)
                 if b.name == name and name not in available), name)


# ── Values ───────────────────────────────────────────────────────────────────

def auto_threshold(levels: Array) -> float:
    """Half of the highest level, so it follows a swept supply."""
    high = float(np.nanmax(levels)) if np.isfinite(levels).any() else 0.0
    return high / 2 if high >= MIN_LEVEL else float("inf")


@dataclass
class Decoded:
    """A bus over one sweep: ``values[i]`` holds from ``edges[i]`` to
    ``edges[i + 1]``."""

    edges: Array
    values: list[int]

    def at(self, x: float) -> int | None:
        lo = np.minimum(self.edges[:-1], self.edges[1:])
        hi = np.maximum(self.edges[:-1], self.edges[1:])
        hit = np.flatnonzero((lo <= x) & (x <= hi))
        return self.values[int(hit[-1])] if hit.size else None


def _finite(x: Array, levels: Array) -> tuple[Array, Array]:
    ok = np.isfinite(x) & np.isfinite(levels).all(axis=0)
    return (x, levels) if ok.all() else (x[ok], levels[:, ok])


def decode(x: Array, levels: Array, threshold: float) -> Decoded | None:
    """The value over *x* of the bits in the rows of *levels*, least significant
    first. None without a sample."""
    x, levels = _finite(np.asarray(x, dtype=float), np.asarray(levels, dtype=float))
    if x.size == 0:
        return None
    on = levels > threshold
    changed = on[:, 1:] != on[:, :-1]
    at = np.flatnonzero(changed.any(axis=0))
    # The change is over when the last of the bits has crossed the threshold.
    rise = levels[:, at + 1] - levels[:, at]
    part = np.where(changed[:, at], (threshold - levels[:, at])
                    / np.where(rise == 0, 1.0, rise), 0.0) if at.size else np.zeros((1, 0))
    edges = x[at] + part.max(axis=0) * (x[at + 1] - x[at])
    edges = np.concatenate([x[:1], edges, x[-1:]])
    rows = on[:, np.concatenate([[0], at + 1])]
    values = [sum(1 << i for i in np.flatnonzero(col).tolist()) for col in rows.T]
    # Repeated time points give values that last no time.
    out_e: list[float] = [float(edges[0])]
    out_v: list[int] = []
    for i, value in enumerate(values):
        if edges[i + 1] == edges[i] and len(values) > 1:
            continue
        if out_v and out_v[-1] == value:
            out_e[-1] = float(edges[i + 1])
        else:
            out_v.append(value)
            out_e.append(float(edges[i + 1]))
    if not out_v:
        out_v, out_e = [values[-1]], [float(edges[0]), float(edges[-1])]
    return Decoded(np.asarray(out_e), out_v)


@dataclass
class BusStats:
    """What the automatic format needs, summed over the runs."""

    bits: int
    time: float = 0.0
    between: float = 0.0
    filled: float = 0.0
    states: set[bytes] = field(default_factory=set)

    def add(self, x: Array, levels: Array, threshold: float) -> None:
        x, levels = _finite(np.asarray(x, dtype=float), np.asarray(levels, dtype=float))
        if x.size < 2:
            return
        step = np.abs(np.diff(x))

        def _share(flags: Array) -> float:
            # Weighted by time: a simulator puts most of its points on edges.
            return float((step * (flags[:-1] + flags[1:])).sum() / 2)

        on = levels > threshold
        high = 2 * threshold if np.isfinite(threshold) else 0.0
        between = ((levels > LEVEL_BAND * high) & (levels < (1 - LEVEL_BAND) * high)
                   if high else np.zeros_like(on))
        self.time += float(step.sum())
        self.between += _share(between.mean(axis=0))
        self.filled += _share((on[:-1] >= on[1:]).all(axis=0).astype(float))
        if len(self.states) < BANK_MIN_STATES:
            at = np.flatnonzero((on[:, 1:] != on[:, :-1]).any(axis=0))
            self.states.update(c.tobytes() for c in on[:, np.append(at, -1)].T)

    def format(self) -> str:
        """``hex`` or ``analog``."""
        if self.time <= 0:
            return "hex"
        bank = (self.bits >= BANK_MIN_BITS and len(self.states) >= BANK_MIN_STATES
                and self.filled >= BANK_FILLED * self.time)
        return "analog" if bank or self.between > MAX_BETWEEN * self.time else "hex"


def signed_value(value: int, bits: int) -> int:
    """*value* read as two's complement."""
    return value - (1 << bits) if value >> (bits - 1) & 1 else value


def format_value(value: int, bits: int, fmt: str, prefix: bool = False) -> str:
    """*value* as text; *prefix* marks hex and binary (``0xA``) where nothing
    else says what they are."""
    if fmt == "hex":
        return ("0x" if prefix else "") + f"{value:0{-(-bits // 4)}X}"
    if fmt == "binary":
        return ("0b" if prefix else "") + f"{value:0{bits}b}"
    return str(signed_value(value, bits) if fmt == "signed" else value)


# ── Value texts ──────────────────────────────────────────────────────────────

#: Most value texts drawn at a time: each costs about 0.4 ms of every redraw.
MAX_TEXTS = 400


@dataclass
class ValueText:
    """The text of one value box, in data coordinates."""

    pane: str
    x0: float
    x1: float
    y: float
    text: str


def fitting_texts(texts: Sequence[ValueText], view: tuple[float, float],
                  width: float, char: float) -> list[tuple[float, float, str]]:
    """``(x, y, text)`` of the *texts* whose visible part has room for them,
    widest first, at most :data:`MAX_TEXTS`.

    *view* is the visible x range, *width* its size on the page and *char* that
    of a character, in the same unit.
    """
    lo, hi = min(view), max(view)
    if hi <= lo or not texts:
        return []
    x0 = np.clip([min(t.x0, t.x1) for t in texts], lo, hi)
    x1 = np.clip([max(t.x0, t.x1) for t in texts], lo, hi)
    room = (x1 - x0) * width / (hi - lo)
    need = np.array([(len(t.text) + 0.6) * char for t in texts])
    order = np.argsort(-room, kind="stable")
    order = order[(room >= need)[order]][:MAX_TEXTS]
    return [(float(x0[i] + x1[i]) / 2, texts[i].y, texts[i].text) for i in order]
