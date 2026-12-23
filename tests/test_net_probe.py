# Copyright (c) 2026 Santiago Hofwimmer
"""Net picking without Qt: hit test, analyses, datasheet entries, CSV columns."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from chipify import overlay_data
from chipify.engines.xschem import NetShape, SchematicNode
from chipify.uikit.services import net_probe as np_
from chipify.uikit.services import schematic_preview as svc

_WIRE_A = NetShape("wire", ("a",), 0, 0, 100, 0)
_WIRE_B = NetShape("wire", ("B", "c"), 0, 10, 100, 10)
_PIN = NetShape("pin", ("x1.d",), 50, 5, 50, 5)
_BIG = NetShape("label", ("big",), 200, 0, 300, 100)
_SMALL = NetShape("label", ("small",), 260, 60, 240, 40)
_ALL = [_BIG, _WIRE_A, _WIRE_B, _PIN, _SMALL]


@pytest.mark.parametrize("x, y, tolerance, hit", [
    (20, 3, 6, _WIRE_A), (20, 7, 6, _WIRE_B), (50, 4, 6, _PIN),     # the nearest
    (103, 0, 6, _WIRE_A), (107, 0, 6, None), (20, 3, 2, None),
    (250, 50, 6, _SMALL), (210, 50, 6, _BIG), (400, 50, 6, None),   # labels: the box
])
def test_net_at(x, y, tolerance, hit) -> None:
    assert np_.net_at(_ALL, x, y, tolerance) is hit


def test_a_wire_wins_over_the_label_around_it() -> None:
    wire = NetShape("wire", ("w",), 200, 50, 300, 50)
    assert np_.net_at([_BIG, wire], 250, 52, 6) is wire


def test_shapes_of_a_net_ignores_case_and_labels() -> None:
    assert np_.shapes_of(_ALL, ["b", "X1.D", "big"]) == [_WIRE_B, _PIN]


_NG = """R1 a 0 1
.control
save all
tran 1n 1u
.endc
{% if False %}
.control
ac dec 10 1 1G
.endc
{% endif %}
"""


def test_ngspice_analyses() -> None:
    assert np_.ngspice_analyses(_NG) == ("transient",)
    assert np_.ngspice_analyses("dc x 0 1 nosource\n.ac dec 10 1 1G\n") == ("ac",)
    assert np_.ngspice_analyses(".control\nop; DC V1 0 1 0.1\n.endc") == ("dc",)
    assert np_.ngspice_analyses(".control\nop\nnoise v(o) v1 dec 1 1 1k\n.endc") == ()


def test_vacask_analyses() -> None:
    assert np_.vacask_analyses("analysis op1 op\n") == ()
    assert np_.vacask_analyses(
        '  sweep vin instance="v" parameter="dc" from=0 to=1 step=0.1\n'
        "    analysis dc1 op\n  analysis t tran stop=1u\n") == ("transient", "dc")
    assert np_.vacask_analyses(
        "{% if False %}\nanalysis t tran stop=1\n{% endif %}\nanalysis ac1 ac from=1\n") == ("ac",)


def test_bench_analyses_follow_the_engine() -> None:
    doc = {"tests": {"n": {}, "v": {"engine": "vacask"}, "s": {"ac_signals": ["v(a)"]}}}

    def _of(tb, default="ngspice", vacask=("dc",)):
        return np_.bench_analyses(doc, tb, default, ("transient",), vacask)
    assert _of("n") == ("transient",)
    assert _of("n", "vacask") == _of("v") == ("dc",)
    assert _of("v", vacask=()) == ("transient",)            # converted by ng2vc
    assert _of("s") == ("transient", "ac")                  # captured already


@pytest.mark.parametrize("entry", [
    "v(x1.tail)", "V( X1.Tail )", "x1.tail", "x1:tail", "v('x1:Tail')", '"x1.tail"',
])
def test_captured_recognises_every_spelling(entry) -> None:
    doc = {"tests": {"tb": {"dc_signals": ["i(v1)", entry]}}}
    assert np_.captured(doc, "tb", "x1.Tail") == {"dc": entry}
    aliased = {"tests": {"tb": {"dc_signals": [{"signal": entry, "alias": "vt"}]}}}
    assert np_.captured(aliased, "tb", "x1.Tail") == {"dc": "vt"}
    assert np_.captured(doc, "tb", "tail") == np_.captured(doc, "tb", "v1") == {}
    assert np_.captured(doc, "other", "x1.tail") == {}


def test_captured_bus_bit() -> None:
    doc = {"tests": {"tb": {"transient_signals": ['"d[3]"']}}}
    assert np_.captured(doc, "tb", "d[3]") == {"transient": '"d[3]"'}


def test_set_signal_adds_once_and_removes_every_spelling() -> None:
    doc = {"tests": {"tb": None, "tb2": {"transient_signals": [
        "v(a)", {"signal": "x1.Tail", "alias": "t"}, "v(x1.tail)"], "gain": {"min": 1}}}}
    assert np_.set_signal(doc, "tb", "ac", "x1.Tail", True)
    assert doc["tests"]["tb"] == {"ac_signals": ["v(x1.Tail)"]}
    assert not np_.set_signal(doc, "tb", "ac", "x1.tail", True)
    assert np_.set_signal(doc, "tb", "ac", "x1.tail", False)
    assert doc["tests"]["tb"] == {}

    assert np_.set_signal(doc, "tb2", "transient", "x1.tail", False)
    assert doc["tests"]["tb2"] == {"transient_signals": ["v(a)"], "gain": {"min": 1}}
    before = copy.deepcopy(doc)
    assert not np_.set_signal(doc, "tb2", "transient", "b", False)
    assert not np_.set_signal(doc, "nope", "transient", "b", True)
    assert doc == before


# ── The run's CSV files ──────────────────────────────────────────────────────

def _csv(folder: Path, name: str, header: str) -> None:
    n = header.count(",") + 1
    (folder / name).write_text(
        f"{header}\n{','.join(['0'] * n)}\n{','.join(['1'] * n)}\n", encoding="utf-8")


def test_only_the_testbench_shown_is_read(tmp_path) -> None:
    """Two testbenches can both record v(out)."""
    _csv(tmp_path, "run_000001__a.csv", "time,v(out)")
    _csv(tmp_path, "run_000001__sub__a.csv", "time,v(out)")
    _csv(tmp_path, "run_000002__a.csv", "time,v(out)")

    def _names(tb):
        data = overlay_data.load_overlay("transient", str(tmp_path), ["000001"], ["v(out)"],
                                         testbench=tb)
        return [Path(f).name for _, f in data.files]
    assert _names("a") == ["run_000001__a.csv"]
    assert _names("sub/a") == ["run_000001__sub__a.csv"]
    assert len(_names("")) == 2


def test_recorded_columns_and_name(tmp_path) -> None:
    _csv(tmp_path, "run_000030__tb.csv", "time,vin,v(x1.Tail)")
    ids = [f"{i:06d}" for i in range(31)]                   # the first runs failed
    columns = np_.recorded_columns(str(tmp_path), ids, "tb", "transient")
    assert columns == ("vin", "v(x1.Tail)")
    assert np_.recorded_name(columns, "in", "vin") == "vin"                 # an alias
    assert np_.recorded_name(columns, "x1.tail", None) == "v(x1.Tail)"      # no entry now
    assert np_.recorded_name(columns, "out", "v(out)") is None
    assert np_.recorded_columns(str(tmp_path), ids, "other", "transient") == ()
    assert np_.recorded_columns("", ids, "tb", "transient") == ()

    _csv(tmp_path, "run_000001__ac.csv", "frequency,v(o)_mag,v(o)_phase")
    assert np_.recorded_columns(str(tmp_path), ids, "ac", "ac") == ("v(o)",)


# ── The preview service's part ───────────────────────────────────────────────

def test_nets_are_cached_until_the_tree_is_read_again(tmp_path, monkeypatch) -> None:
    svc.clear_cache()
    top = tmp_path / "tb.sch"
    top.write_text("analysis t tran stop=1\n", encoding="utf-8")
    monkeypatch.setattr(svc._xs, "hierarchy_netlist", lambda *_a, **_k: _NG)
    calls: list = []
    monkeypatch.setattr(svc._xs, "sheet_nets",
                        lambda *a, **_k: calls.append(a[1:4]) or [_WIRE_A])
    hier = svc.hierarchy(top)
    assert hier.nets is not None and hier.nets.has("a") and not hier.nets.has("b")
    assert (hier.ngspice_analyses, hier.vacask_analyses) == (("transient",), ("transient",))

    node, area = SchematicNode("x1", "amp", Path("/p/amp.sch"), "x1"), (0.0, 0.0, 1.0, 1.0)
    for _ in range(2):
        assert svc.net_shapes(top, node, area) == [_WIRE_A]
    assert calls == [("x1", Path("/p/amp.sch"), area)]
    svc.hierarchy(top, refresh=True)
    svc.net_shapes(top, node, area)
    assert len(calls) == 2
    svc.clear_cache()
