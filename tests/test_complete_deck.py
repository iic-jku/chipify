# Copyright (c) 2026 Santiago Hofwimmer
"""complete_deck: the simulated deck records what the datasheet captures.

One ``save`` in a testbench drops every other vector, so a captured net the
deck does not save cost the run its whole waveform capture. The expected
commands are the ones ngspice 47 and VACASK accepted in the container.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from chipify.analyses import (
    ACAnalysis,
    TransientAnalysis,
    _lookup_signal,
    net_of,
    ngspice_vector,
)
from chipify.engines.base import BaseSimulator
from chipify.engines.ngspice import NgspiceSimulator
from chipify.engines.vacask import VacaskSimulator
from chipify.uikit.services import netlist_export


def _deck(control: str, cards: str = "", signals=("v(outp)", "v(x1.tail)")) -> str:
    capture = TransientAnalysis(list(signals)).ngspice_inject()
    return f"* tb\n{cards}.control\n{control}\ntran 1n 1u\n{capture}\n.endc\n.end\n"


def _added(deck: str, signals) -> str | None:
    """The line complete_deck puts right after the first .control, or None."""
    out = NgspiceSimulator().complete_deck(deck, list(signals))
    if out == deck:
        return None
    lines = out.splitlines()
    line = lines.pop(lines.index(".control") + 1)
    assert "\n".join(lines) + "\n" == deck
    return line


SIGS = ("v(outp)", "v(x1.tail)")


@pytest.mark.parametrize("control, cards, expected", [
    ("", "", None),                                         # records everything
    ("save all", "", None),
    ("save all @m.xm1.n0[gm]", "", None),
    ("save v(outp)", "", "save v(x1.tail)"),
    ("save outp X1.TAIL", "", None),
    ("save v(OUTP) v(x1.tail)", "", None),
    ("set x=1; save v(outp)", "", "save v(x1.tail)"),
    ("", ".save i(v1)\n", "save v(outp) v(x1.tail)"),        # savecurrent
    ("", ".save i(v1)\n+ v(outp)\n+ all\n", None),
    ("* save v(outp)", "", None),                            # a comment
])
def test_ngspice_adds_only_what_the_deck_does_not_save(control, cards, expected) -> None:
    assert _added(_deck(control, cards), SIGS) == expected


def test_ngspice_leaves_other_forms_alone() -> None:
    sigs = ("vout", "i(v1)", "v(a,b)")
    assert _added(_deck("save v(a)", signals=sigs), sigs) is None


def test_ngspice_quotes_names_it_cannot_parse() -> None:
    sigs = ("v(d[3])", "v(q<1>)", "v(out)")
    assert [ngspice_vector(s) for s in sigs] == ['"d[3]"', '"q<1>"', "v(out)"]
    assert _added(_deck("save v(out)", signals=sigs), sigs) == 'save "d[3]" "q<1>"'
    assert TransientAnalysis(list(sigs)).ngspice_inject().endswith('"d[3]" "q<1>" v(out)')
    assert 'mag("d[3]")' in ACAnalysis(["v(d[3])"]).ngspice_inject()


def test_an_older_deck_gets_no_net_it_did_not_capture() -> None:
    old = _deck("save i(v1)", signals=("v(outp)",))
    assert _added(old, SIGS) == "save v(outp)"


@pytest.mark.parametrize("save, expected", [
    ("", None),
    ("save all", None),
    ("save default v(x1:out)", None),
    ("save full", None),
    ("save v(outp)", "save v('x1:Tail')"),
    ("save v(outp) v('x1:tail')", None),    # adding the other case would fail
    ("save i(v1) // v(outp)", "save v('outp') v('x1:Tail')"),
])
def test_vacask_adds_only_beside_specific_saves(save, expected) -> None:
    deck = f"load \"r.osdi\"\ncontrol\n{save}\nanalysis tran1 tran stop=1u\nendc\n"
    out = VacaskSimulator().complete_deck(deck, ["v(outp)", "v(x1.Tail)", "gain"])
    assert out == (deck if expected is None else
                   deck.replace("control\n", f"control\n{expected}\n", 1))


def test_a_plugin_engine_keeps_its_deck() -> None:
    assert BaseSimulator.complete_deck(None, "deck", ["v(a)"]) == "deck"  # type: ignore[arg-type]


@pytest.mark.parametrize("signal, key", [
    ("v(in)", "in"), ("v(x1.tail)", "x1:tail"), ("v(x1:tail)", "x1:tail"),
    ("v(OUT[1])", "out[1]"), ("v(out)", "v(out)"), ("in", "in"),
])
def test_raw_lookup_accepts_ngspice_spelling(signal, key) -> None:
    vec = np.arange(3.0)
    assert _lookup_signal({key: vec}, signal) is vec


def test_raw_lookup_still_misses_an_unknown_net() -> None:
    assert _lookup_signal({"in": np.arange(3.0)}, "v(x1.in)") is None


def test_net_of() -> None:
    assert [net_of(s) for s in ("v(a)", "V( X1.b )", 'v("d[3]")', "a", "i(v1)", "v(a,b)")] == [
        "a", "X1.b", "d[3]", None, None, None]


def test_the_worker_and_the_export_complete_the_rendered_deck() -> None:
    """Rendered, not the template: a disabled control block must not count."""
    from chipify import simulator
    template = ("{% if False %}\n.control\nsave v(other)\n.endc\n{% endif %}\n"
                + _deck("save v(outp)"))
    an = TransientAnalysis(list(SIGS))
    test = SimpleNamespace(tb_path="tb", template_str=template, analyses=[an],
                           engine="ngspice", value_lst=[], measure={}, template_error=None)
    seen: list[str] = []

    class Engine(NgspiceSimulator):
        def run(self, netlist, timeout_sec=10, test=None, analysis_tab_paths=None):
            seen.append(netlist)
            return None, "stop here"

    simulator._simulate_single_case({}, [test], lambda _t: Engine(), "000001",
                                    {"transient": "somewhere"})
    exported = netlist_export.render_netlist_for_row(test, {}, "000001")
    for deck in (seen[0], exported):
        assert ".control\nsave v(x1.tail)\nsave v(outp)" in deck
        assert "v(other)" not in deck
