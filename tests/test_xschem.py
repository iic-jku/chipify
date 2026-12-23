# Copyright (c) 2026 Santiago Hofwimmer
"""run_xschem: a netlist with missing symbols is rejected before simulation.

xschem 3.4.8RC exits with rc=10 for clean schematics as well as broken ones,
so the exit code says nothing; the netlist's own ``IS MISSING`` comment is the
signal. The netlists below are what xschem actually wrote in the container.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

from chipify import settings
from chipify.engines import xschem as xschem_mod

_MISSING = (
    "** sch_path: /tmp/b18/tb.sch\n"
    "**.subckt tb\n"
    "*  x1 -  source_follower  IS MISSING !!!!\n"
    "R1 net1 net2 1k\n"
    "**.ends\n"
    ".end\n"
)
_CLEAN = "** sch_path: /tmp/b18/tb.sch\nR1 net1 net2 1k\n.end\n"


def test_missing_symbols_names_instance_and_symbol() -> None:
    assert xschem_mod.missing_symbols(_MISSING) == ["x1 (source_follower)"]
    assert xschem_mod.missing_symbols(_CLEAN) == []


def _fake_xschem(netlist: str, calls: "list | None" = None):
    class _Process:
        """Writes *netlist* where xschem would, then exits with rc=10."""

        def __init__(self, cmd, **_kw) -> None:
            if calls is not None:
                calls.append(cmd)
            out_dir = Path(cmd[cmd.index("-o") + 1])
            (out_dir / f"{Path(cmd[-1]).stem}.spice").write_text(
                netlist, encoding="utf-8")
            self.stdin = io.StringIO()
            self.pid = 4242
            self.returncode = 10

        def poll(self):
            return self.returncode

    return _Process


@pytest.mark.parametrize("netlist, ok", [(_CLEAN, True), (_MISSING, False)])
def test_run_xschem_rejects_a_netlist_with_missing_symbols(
    tmp_path, monkeypatch, netlist, ok,
) -> None:
    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _fake_xschem(netlist))
    (tmp_path / "tb.sch").write_text("v {xschem version=3.4.5}\n", encoding="utf-8")

    if ok:
        xschem_mod.run_xschem(tmp_path / "tb.sch")      # rc=10 alone is fine
        assert (tmp_path / "tb.spice").exists()
    else:
        with pytest.raises(RuntimeError, match=r"x1 \(source_follower\)"):
            xschem_mod.run_xschem(tmp_path / "tb.sch")


def test_run_xschem_names_a_missing_schematic(tmp_path, monkeypatch) -> None:
    """xschem reported a missing .sch only as 'wrote no netlist'."""
    def _must_not_start(*_a, **_k):
        raise AssertionError("xschem must not run for a missing schematic")

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _must_not_start)
    with pytest.raises(RuntimeError, match=r"tb_gone\.sch does not exist"):
        xschem_mod.run_xschem(tmp_path / "tb_gone.sch")


# ── Schematic preview: SVG export, preview netlist, hierarchy tree ───────────

#: Shaped like the netlists xschem 3.4.8RC wrote in the container: the
#: testbench's sch_path first, one before every .subckt from a schematic, PDK
#: devices as X instances of model-library cells, a continuation line.
_HIER = """** sch_path: /p/tb/tb_amp.sch
**.subckt tb_amp
x1 vdd inn inp outp outn net2 GND source_follower
Vdd vdd 0 1.8
xbuf out
+ in vdd GND buffer W=1u
**.ends

* expanding   symbol:  sch/source_follower.sym # of pins=7
** sym_path: /p/sch/source_follower.sym
** sch_path: /p/sch/source_follower.sch
.subckt source_follower vdd inn inp outp outn vbias vss
XM1 outp vbias vss vss sg13_lv_nmos w=100u l=2u ng=20 m=1
x7 a b inv
x8 c d inv
.ends

** sch_path: /p/sch/inv.sch
.subckt inv a y
XM1 y a 0 0 sg13_lv_nmos w=1u l=0.13u
.ends

** sch_path: /p/sch/buffer.sch
.subckt buffer o i v g W=1u
x1 o i inv
.ends
.end
"""


def _shape(node):
    return (node.instance, node.cell, node.sch.as_posix(), node.path,
            [_shape(c) for c in node.children])


def test_schematic_tree_follows_sch_path_cells_only() -> None:
    root = xschem_mod.schematic_tree(_HIER)
    assert _shape(root) == (
        "tb_amp", "tb_amp", "/p/tb/tb_amp.sch", "", [
            ("x1", "source_follower", "/p/sch/source_follower.sch", "x1", [
                ("x7", "inv", "/p/sch/inv.sch", "x1.x7", []),
                ("x8", "inv", "/p/sch/inv.sch", "x1.x8", []),
            ]),
            ("xbuf", "buffer", "/p/sch/buffer.sch", "xbuf", [
                ("x1", "inv", "/p/sch/inv.sch", "xbuf.x1", []),
            ]),
        ])


#: A bench that simulates an extracted twin: the schematic cell has
#: spice_ignore=true, yet xschem writes its .subckt and everything below it.
_PEX = """** sch_path: /p/tb/tb_ota.sch
x1 out in ota_pex
x2 out buf
** sch_path: /p/sch/ota.sch
.subckt ota out in
x3 out in inv
.ends
** sch_path: /p/sch/inv.sch
.subckt inv a y
.ends
** sch_path: /p/sch/buf.sch
.subckt buf a
.ends
.include ota_pex.spice
.end
"""


def test_schematic_tree_keeps_schematics_the_netlist_does_not_use() -> None:
    root = xschem_mod.schematic_tree(_PEX)
    assert [(n.cell, n.path, n.simulated) for n in root.children] == [
        ("buf", "x2", True), ("ota", "", False)]
    inv, = root.children[1].children
    assert (inv.instance, inv.path, inv.simulated) == ("x3", "", False)
    # Every sch_path of the netlist, each once.
    found = [root, *root.children, inv]
    assert sorted(n.sch.name for n in found) == [
        "buf.sch", "inv.sch", "ota.sch", "tb_ota.sch"]
    assert all(n.simulated for n in xschem_mod.schematic_tree(_HIER).children)


def test_schematic_tree_sees_through_a_code_blocks_subcircuit() -> None:
    root = xschem_mod.schematic_tree(
        "** sch_path: /p/tb.sch\nx1 a wrap\n.subckt wrap a\nx2 a inv\n.ends\n"
        "** sch_path: /p/inv.sch\n.subckt inv a\n.ends\n")
    assert [(n.cell, n.path, n.simulated) for n in root.children] == [
        ("inv", "x1.x2", True)]


def test_missing_symbols_name_their_schematic() -> None:
    text = ("** sch_path: /p/tb.sch\n*  x9 -  foo  IS MISSING !!!!\nx1 a inv\n"
            "** sch_path: /p/inv.sch\n.subckt inv a\n"
            "*  C1 -  cap_cmim  IS MISSING !!!!\n.ends\n")
    assert xschem_mod.missing_by_schematic(text) == [
        "x9 (foo) in tb.sch", "C1 (cap_cmim) in inv.sch"]


def test_schematic_tree_without_hierarchy() -> None:
    assert xschem_mod.schematic_tree("R1 a b 1k\n.end\n") is None
    root = xschem_mod.schematic_tree(_MISSING)        # the DUT symbol is missing
    assert (root.instance, root.children) == ("tb", [])


def test_schematic_tree_of_a_top_level_subckt_netlist() -> None:
    """xschem's top_subckt writes the testbench as a .subckt of its own; and a
    code-block subcircuit after it must not inherit a schematic."""
    text = ("** sch_path: /p/tb.sch\n.subckt tb a b\nx1 a b inv\nx2 a b diode_m\n"
            ".ends\n** sch_path: /p/inv.sch\n.subckt inv a y\n.ends\n"
            ".subckt diode_m a k\nD1 a k dmod\n.ends\n")
    root = xschem_mod.schematic_tree(text)
    assert [(c.instance, c.sch.as_posix()) for c in root.children] == [("x1", "/p/inv.sch")]


_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">'
        '<style type="text/css">.l0{fill: #000000;}</style>'
        '<rect class="l0" x="0" y="0" width="1000" height="700"/>{body}</svg>')
_DRAWN = _SVG.replace("{body}", '<path class="l4" d="M1 1L9 9"/>')
_EMPTY = _SVG.replace("{body}", "")


def _fake_export(svg: str, calls: list):
    class _Process:
        """Writes *svg* and its area where ``chipify_svg {svg} {area} w h m``
        names them, rc 0."""

        def __init__(self, cmd, **kw) -> None:
            calls.append((cmd, kw))
            command = cmd[cmd.index("--command") + 1]
            _script, target, area = re.findall(r"\{(.*?)\}", command)
            Path(target).write_text(svg, encoding="utf-8")
            Path(area).write_text("-10.0 -20.5 90 1e2\n", encoding="utf-8")
            self.stdin = io.StringIO()
            self.pid = 4243
            self.returncode = 0

        def poll(self):
            return self.returncode

    return _Process


@pytest.mark.parametrize("dark", [True, False])
def test_export_svg_command(tmp_path, monkeypatch, dark) -> None:
    calls: list = []
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _fake_export(_DRAWN, calls))
    sch = tmp_path / "tb.sch"
    sch.write_text("v {xschem version=3.4.8RC}\n", encoding="utf-8")
    out = tmp_path / "prev" / "tb.svg"
    assert xschem_mod.export_svg(sch, out, dark=dark) == (-10, -20.5, 90, 100)
    (cmd, kw), = calls
    # --svg --plotfile exports the empty default view headless; never use it.
    assert "--svg" not in cmd and "--plotfile" not in cmd
    assert cmd[:3] == ["xschem", "-q", "-x"] and cmd[-1] == str(sch)
    assert cmd[cmd.index("--command") + 1] == (
        f"source {{{(out.parent / 'print_svg.tcl').as_posix()}}}; "
        f"chipify_svg {{{out.as_posix()}}} {{{out.with_suffix('.area').as_posix()}}} "
        f"40000 28000 0.015")                                   # not 0 0: tiny fonts
    tcl = cmd[cmd.index("--tcl") + 1]
    assert tcl.startswith(f"set dark_colorscheme {1 if dark else 0}; ")
    # The user's Open recent list is not the preview's to fill.
    assert tcl.endswith(f"set USER_CONF_DIR {{{(tmp_path / 'prev' / 'xschem_conf').as_posix()}}}")
    assert Path(kw["cwd"]) == tmp_path
    assert out.read_text(encoding="utf-8") == _DRAWN


def test_export_svg_rejects_an_empty_picture_and_a_missing_schematic(
    tmp_path, monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _fake_export(_EMPTY, []))
    sch = tmp_path / "tb.sch"
    sch.write_text("v {}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="empty picture"):
        xschem_mod.export_svg(sch, tmp_path / "tb.svg")

    def _must_not_start(*_a, **_k):
        raise AssertionError("xschem must not run for a missing schematic")
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _must_not_start)
    with pytest.raises(RuntimeError, match=r"gone\.sch does not exist"):
        xschem_mod.export_svg(tmp_path / "gone.sch", tmp_path / "gone.svg")


class _Hanging:
    """An xschem that never exits; records its kills."""

    killed = 0

    def __init__(self, cmd, **_kw) -> None:
        self.stdin = io.StringIO()
        self.pid = 4244
        self.returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        type(self).killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def test_export_svg_timeout_and_stop_kill_xschem(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _Hanging)
    sch = tmp_path / "tb.sch"
    sch.write_text("v {}\n", encoding="utf-8")
    _Hanging.killed = 0
    with pytest.raises(RuntimeError, match="timed out"):
        xschem_mod.export_svg(sch, tmp_path / "a.svg", timeout_sec=0)
    assert _Hanging.killed == 1
    with pytest.raises(InterruptedError):
        xschem_mod.export_svg(sch, tmp_path / "b.svg", should_stop=lambda: True)
    assert _Hanging.killed == 2


def test_preview_ignores_the_simulation_abort_flag(tmp_path, monkeypatch) -> None:
    """Stop Simulation must not stop the preview, nor a stale flag break it."""
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod, "is_aborted", lambda: True)
    monkeypatch.setattr(xschem_mod.subprocess, "Popen", _Hanging)
    sch = tmp_path / "tb.sch"
    sch.write_text("v {}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="timed out"):      # ran to its timeout
        xschem_mod.export_svg(sch, tmp_path / "a.svg", timeout_sec=0)


def test_hierarchy_netlist_keeps_missing_symbols(tmp_path, monkeypatch) -> None:
    """Unlike run_xschem it returns the netlist; the caller reports the gap."""
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(xschem_mod.subprocess, "Popen",
                        _fake_xschem(_MISSING, calls := []))
    sch = tmp_path / "tb.sch"
    sch.write_text("v {}\n", encoding="utf-8")
    out = tmp_path / "net"
    out.mkdir()
    (out / "stale.spice").write_text("old", encoding="utf-8")
    assert xschem_mod.hierarchy_netlist(sch, out) == _MISSING
    assert not (out / "stale.spice").exists()
    tcl = calls[0][calls[0].index("--tcl") + 1]
    assert tcl.endswith(f"set USER_CONF_DIR {{{(tmp_path / 'xschem_conf').as_posix()}}}")


def test_preview_rejects_a_folder_tcl_cannot_quote(tmp_path) -> None:
    sch = tmp_path / "tb.sch"
    sch.write_text("v {}\n", encoding="utf-8")
    for call in (lambda d: xschem_mod.export_svg(sch, d / "a.svg"),
                 lambda d: xschem_mod.hierarchy_netlist(sch, d / "net")):
        with pytest.raises(ValueError, match="braces"):
            call(tmp_path / "a}b")


# ── Nets of a sheet ──────────────────────────────────────────────────────────

def _fake_nets(lines: list[str], calls: list, rc: int = 0):
    class _Process:
        """Writes *lines* to the file ``chipify_nets {file} {path}`` names."""

        def __init__(self, cmd, **kw) -> None:
            command = cmd[cmd.index("--command") + 1]
            calls.append(command)
            out = re.findall(r"\{(.*?)\}", command)[1]
            if lines:
                Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.stdin = io.StringIO()
            self.pid = 4244
            self.returncode = rc

        def poll(self):
            return self.returncode

    return _Process


@pytest.fixture()
def _sheet(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    (tmp_path / "tb.sch").write_text("v {}\n", encoding="utf-8")
    amp = tmp_path / "amp.sch"
    # A property that looks like a wire, then the first real one.
    amp.write_text("v {}\nG {}\nT {\nN 9 9 9 9 {no}\n} 0 0 0 0 1 1 {}\n"
                   "N 10 20 30 20 {lab=a}\nN 30 20 30 40 {lab=a}\n", encoding="utf-8")

    def _run(lines, calls=None, path="x1.x12", area=(0, 0, 100, 70)):
        monkeypatch.setattr(xschem_mod.subprocess, "Popen",
                            _fake_nets(lines, calls if calls is not None else []))
        return xschem_mod.sheet_nets(tmp_path / "tb.sch", path, amp, area, tmp_path / "net")
    return _run


def test_sheet_nets_places_wires_pins_and_labels(_sheet) -> None:
    calls: list = []
    shapes = _sheet([
        "SHEET\t/p/amp.sch",
        "W\tx1.a\t",                          # wire 0: xschem returns no position
        "W\tx1.D[1],x1.D[0]\t10 0 10 70",
        "P\tx1.__UNCONNECTED_PIN__0\t5 5",
        "P\tGND\t50.5 7",
        "L\tGND\tInstance: 50 5 60 9",
        "END"], calls)
    s = 400                                     # 40000 / 100
    assert shapes == [
        xschem_mod.NetShape("wire", ("x1.a",), 10 * s, 20 * s, 30 * s, 20 * s),
        xschem_mod.NetShape("wire", ("x1.D[1]", "x1.D[0]"), 10 * s, 0, 10 * s, 70 * s),
        xschem_mod.NetShape("pin", ("GND",), 50.5 * s, 7 * s, 50.5 * s, 7 * s),
        xschem_mod.NetShape("label", ("GND",), 50 * s, 5 * s, 60 * s, 9 * s)]
    assert calls[0].endswith("{{x1} {x12}}")
    # A script for xschem lives in procs: xschem's own share the globals.
    code = re.sub(r"(?ms)^proc .*?^\}$", "", xschem_mod._NETS_TCL + xschem_mod._SVG_TCL)
    assert code.strip() == ""


def test_sheet_nets_uses_the_scale_that_fits_both_sides(_sheet) -> None:
    lines = ["SHEET\tamp.sch", "W\ta\t0 0 0 0", "W\tb\t-10 -10 10 90", "END"]
    wire = _sheet(lines, area=(-10, -10, 10, 90))[1]
    assert (wire.x2, wire.y2) == (20 * 280, 28000)


@pytest.mark.parametrize("lines, message", [
    (["ERROR\tcannot open instance x12"], "cannot open instance x12"),
    (["SHEET\t/p/amp.sch", "W\ta\t0 0 1 1"], "could not list"),       # cut short
    ([], "could not list"),
    (["SHEET\t/p/other.sch", "END"], "opened other.sch instead of amp.sch"),
])
def test_sheet_nets_reports_a_failed_descent(_sheet, lines, message) -> None:
    with pytest.raises(RuntimeError, match=message):
        _sheet(lines)


def test_netlist_nets_follows_instances() -> None:
    nets = xschem_mod.NetlistNets(
        "x1 VDD outp net1 amp\nR1 outp GND 1k m=1\n* R9 ghost 0 1\n"
        ".control\nplot nowhere\n.endc\n"
        ".subckt amp vdd out\nM1 out tail\n+ vdd vdd nmos w=1\nx7 tail D[3] inv\n.ends\n"
        ".subckt inv a y\nR1 a mid 1\n.ends\n")
    for net in ("outp", "OUTP", "vdd", "net1", "x1.tail", "X1.d[3]", "x1.x7.mid"):
        assert nets.has(net), net
    for net in ("ghost", "nowhere", "tail", "x1.mid", "x2.tail", "x1.x7.x8.a"):
        assert not nets.has(net), net
