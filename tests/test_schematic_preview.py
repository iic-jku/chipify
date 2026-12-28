# Copyright (c) 2026 Santiago Hofwimmer
"""The Schematic tab's service: testbench list, tree cache, pictures.

xschem itself is stubbed here; tests/test_xschem.py covers the commands, and
the real xschem is exercised in IIC-OSIC-TOOLS.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from chipify import settings
from chipify.uikit.services import schematic_preview as svc


@pytest.fixture(autouse=True)
def _project(tmp_path, monkeypatch):
    tb = tmp_path / "tb"
    (tb / "sub").mkdir(parents=True)
    monkeypatch.setattr(settings, "TB_DIR", tb)
    monkeypatch.setattr(settings, "FAST_TMP", tmp_path / "fast")
    svc.clear_cache()
    yield tb
    svc.clear_cache()


def test_testbench_schematics_says_why_one_has_none(_project) -> None:
    (_project / "tb_a.sch").write_text("v {}\n", encoding="utf-8")
    (_project / "sub" / "tb_b.sch").write_text("v {}\n", encoding="utf-8")
    doc = {"tests": {
        "tb_a": {"gain": {"min": 1}},
        "sub/tb_b": None,
        "tb_net": {"source": "netlist"},
        "tb_gone": {},
        "../escape": {},
    }}
    got = {b.name: b for b in svc.testbench_schematics(doc)}
    assert list(got) == ["tb_a", "sub/tb_b", "tb_net", "tb_gone", "../escape"]
    assert got["tb_a"].sch == _project / "tb_a.sch"
    assert got["sub/tb_b"].sch == _project / "sub" / "tb_b.sch"
    assert got["tb_net"].sch is None and "imported netlist" in got["tb_net"].note
    assert got["tb_gone"].sch is None and "not found" in got["tb_gone"].note
    assert got["../escape"].sch is None and "escapes" in got["../escape"].note
    assert svc.testbench_schematics({}) == []


def _netlist(top: Path, child: Path) -> str:
    return (f"** sch_path: {top}\nx1 a b amp\n"
            f"** sch_path: {child}\n.subckt amp a b\n.ends\n.end\n")


def test_hierarchy_is_cached_until_a_schematic_changes(_project, monkeypatch) -> None:
    top, child = _project / "tb_a.sch", _project / "amp.sch"
    for p in (top, child):
        p.write_text("v {}\n", encoding="utf-8")
    calls: list[Path] = []

    def _netlist_of(sch, out_dir, **_kw):
        calls.append(Path(out_dir))
        return _netlist(top, child) + "*  x9 -  foo  IS MISSING !!!!\n"
    monkeypatch.setattr(svc._xs, "hierarchy_netlist", _netlist_of)

    hier = svc.hierarchy(top)
    assert [c.sch for c in hier.root.children] == [child]
    assert hier.missing == ("x9 (foo) in amp.sch",)
    assert calls[0].parent == svc.preview_dir()     # never FAST_TMP itself
    assert svc.hierarchy(top) is hier and len(calls) == 1

    st = child.stat()
    os.utime(child, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    svc.hierarchy(top)
    assert len(calls) == 2                          # a child schematic changed
    svc.hierarchy(top, refresh=True)
    assert len(calls) == 3                          # Refresh: xschemrc, libraries


def _touch(path: Path) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


def test_changed_sees_edits_of_the_trees_files(_project, monkeypatch) -> None:
    top, child = _project / "tb_a.sch", _project / "amp.sch"
    for p in (top, child):
        p.write_text("v {}\n", encoding="utf-8")
    monkeypatch.setattr(svc._xs, "hierarchy_netlist", lambda *a, **k: _netlist(top, child))
    assert not svc.changed(top)                     # nothing loaded yet
    svc.hierarchy(top)
    assert not svc.changed(top)
    _touch(child)
    assert svc.changed(top)
    svc.hierarchy(top)
    assert not svc.changed(top)
    child.with_suffix(".sym").write_text("v {}\n", encoding="utf-8")
    assert svc.changed(top)                         # its symbol is drawn too

    def _fail(*_a, **_k):
        raise RuntimeError("no netlist")
    monkeypatch.setattr(svc._xs, "hierarchy_netlist", _fail)
    with pytest.raises(RuntimeError):
        svc.hierarchy(top)
    assert not svc.changed(top)                     # not retried by itself


def test_screen_lines_sets_wires_buses_and_dashes() -> None:
    svg = ('<svg><style type="text/css">.l1{\n  fill: #0df;\n  stroke: #0df;\n  stroke-width: 0.24;\n}\n</style>'
           '<path class="l1" d="M0 0L9 0"/>'
           '<path class="l1" style="stroke-width:0.96; fill:none;" d="M0 1L9 1"/>'
           '<path class="l1" stroke-dasharray="187.31,187.31" d="M0 2L9 2"/></svg>')
    fixed = "vector-effect: non-scaling-stroke;"
    assert svc.screen_lines(svg) == (
        f'<svg><style type="text/css">.l1{{\n  fill: #0df;\n  stroke: #0df;\n  stroke-width: 1.5; {fixed}\n}}\n</style>'
        f'<path class="l1" d="M0 0L9 0"/>'
        f'<path class="l1" style="stroke: #0df; stroke-width: 3; {fixed} fill:none;" d="M0 1L9 1"/>'
        f'<path class="l1" style="stroke: #0df; stroke-width: 1.5; {fixed}" '
        f'stroke-dasharray="5,5" d="M0 2L9 2"/></svg>')


def test_hierarchy_without_sch_path_is_the_testbench_alone(_project, monkeypatch) -> None:
    top = _project / "tb_a.sch"
    top.write_text("v {}\n", encoding="utf-8")
    monkeypatch.setattr(svc._xs, "hierarchy_netlist", lambda *a, **k: "R1 a b 1\n")
    hier = svc.hierarchy(top)
    assert (hier.root.sch, hier.root.children) == (top, [])


def test_render_svg_exports_per_colour_scheme(_project, monkeypatch) -> None:
    top = _project / "tb_a.sch"
    seen: list[tuple[Path, bool]] = []

    def _export(sch, out, *, dark, should_stop=None):
        seen.append((Path(out), dark))
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"<svg dark=%d/>" % dark)
        return (0.0, 0.0, 10.0, 7.0)
    monkeypatch.setattr(svc._xs, "export_svg", _export)
    area = (0.0, 0.0, 10.0, 7.0)
    assert svc.render_svg(top, dark=True) == svc.Picture(b"<svg dark=1/>", area)
    assert svc.render_svg(top, dark=False) == svc.Picture(b"<svg dark=0/>", area)
    assert seen[0][0] != seen[1][0]
    assert all(p.parent == svc.preview_dir() for p, _ in seen)
