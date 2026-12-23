# Copyright (c) 2026 Santiago Hofwimmer
"""Aliases: chipify's own name for a testbench result.

A measurement keeps the testbench's name as its YAML key and may carry
``alias:``; a captured signal may be ``{signal: v(in), alias: vin}``. The
engines ask the simulator for the testbench's name (``Value.source``,
``Analysis.sources``); everything else, the result columns and the waveform
CSVs included, uses the alias.
"""
from __future__ import annotations

import pandas as pd
import pytest

from chipify import analyses
from chipify.schema import SchemaError, validate_datasheet
from chipify.util import Test as _Test, Value


def _stim(tests: dict, params: dict | None = None):
    return validate_datasheet({"parameters": params or {"temp": [27]}, "tests": tests})


# ── Schema ────────────────────────────────────────────────────────────────────

def test_a_measurement_alias_renames_the_result_but_not_its_source():
    (test,) = _stim({"tb": {"gain": {"min": 40, "alias": "gain_ol"}, "bw": {}}}).tests
    assert [(v.name, v.source) for v in test.value_lst] == [
        ("gain_ol", "gain"), ("bw", "bw")]
    assert test.value_lst[0].vmin == 40.0


def test_a_blank_alias_is_no_alias():
    (test,) = _stim({"tb": {"gain": {"alias": "  "}}}).tests
    assert (test.value_lst[0].name, test.value_lst[0].source) == ("gain", "gain")


def test_an_alias_must_be_a_name():
    with pytest.raises(SchemaError, match=r"tests\.tb\.gain\.alias"):
        _stim({"tb": {"gain": {"alias": ["a", "b"]}}})


def test_a_signal_alias_renames_the_column_but_not_the_capture():
    (test,) = _stim({"tb": {"transient_signals": [
        "v(out)", {"signal": "v(in)", "alias": "vin"}]}}).tests
    (an,) = test.analyses
    assert an.signals == ["v(out)", "vin"]
    assert an.sources == ["v(out)", "v(in)"]


@pytest.mark.parametrize("entry, message", [
    ({"alias": "vin"}, "'signal' is missing"),
    ({"signal": "v(in)", "name": "vin"}, "unknown key(s) ['name']"),
])
def test_a_malformed_signal_entry_is_named(entry, message):
    with pytest.raises(SchemaError) as exc:
        _stim({"tb": {"transient_signals": ["v(out)", entry]}})
    assert "tests.tb.transient_signals[1]" in str(exc.value)
    assert message in str(exc.value)


def test_an_alias_may_not_name_two_signals_alike():
    with pytest.raises(SchemaError, match="two signals are named 'v_out'"):
        _stim({"tb": {"transient_signals": [
            {"signal": "v(out)", "alias": "v_out"}, {"signal": "v(x)", "alias": "v_out"}]}})


def test_a_repeated_plain_signal_is_still_accepted():
    """Always accepted (one column); only a clash an alias causes is an error."""
    (test,) = _stim({"tb": {"transient_signals": ["v(out)", "v(out)"]}}).tests
    assert test.analyses[0].signals == ["v(out)", "v(out)"]


# ── Result names must stay unique ─────────────────────────────────────────────

def test_an_alias_may_not_reuse_a_name_of_its_own_testbench():
    with pytest.raises(SchemaError, match=r"tests\.tb\.gain: 'x' of this testbench"):
        _stim({"tb": {"x": {}, "gain": {"alias": "x"}}})


def test_two_testbenches_with_one_measurement_name_are_told_apart_by_an_alias():
    with pytest.raises(SchemaError) as exc:
        _stim({"tb_a": {"gain": {}}, "tb_b": {"gain": {}}})
    assert "give one of them an alias" in str(exc.value)
    stim = _stim({"tb_a": {"gain": {}}, "tb_b": {"gain": {"alias": "gain_b"}}})
    assert [[v.name for v in t.value_lst] for t in stim.tests] == [["gain"], ["gain_b"]]


def test_an_alias_may_not_collide_across_testbenches():
    with pytest.raises(SchemaError, match=r"tests\.tb_b\.bw: testbench 'tb_a' already declares 'gain'"):
        _stim({"tb_a": {"gain": {}}, "tb_b": {"bw": {"alias": "gain"}}})


def test_an_alias_may_not_name_a_parameter_or_a_chipify_column():
    with pytest.raises(SchemaError, match="input parameter 'temp'"):
        _stim({"tb": {"gain": {"alias": "temp"}}})
    with pytest.raises(SchemaError, match="sim_error"):
        _stim({"tb": {"gain": {"alias": "sim_error"}}})


# ── Capture: testbench names in, chipify names out ────────────────────────────

def test_ngspice_capture_asks_for_the_testbench_names():
    an = analyses.TransientAnalysis(["v(out)", "vin"], sources=["v(out)", "v(in)"])
    assert an.ngspice_inject().endswith("wrdata {{ tran_out_path }} v(out) v(in)")
    ac = analyses.ACAnalysis(["gain_out"], sources=["v(out)"])
    assert "let _ac_mag_v_out = mag(v(out))" in ac.ngspice_inject()


def test_the_waveform_csv_is_written_under_the_aliases(tmp_path):
    tab = tmp_path / "t.tab"
    tab.write_text("0 1 0 2\n1 3 1 4\n", encoding="utf-8")   # ngspice: time sig time sig
    an = analyses.TransientAnalysis(["vout", "vin"], sources=["v(out)", "v(in)"])
    csv = tmp_path / "t.csv"
    an.persist_to_csv(str(tab), str(csv))
    df = pd.read_csv(csv)
    assert list(df.columns) == ["time", "vout", "vin"]
    assert list(df["vin"]) == [2, 4]


def test_the_ac_csv_columns_carry_the_alias(tmp_path):
    tab = tmp_path / "a.tab"
    tab.write_text("1 0.5 1 -10\n10 0.4 10 -20\n", encoding="utf-8")
    an = analyses.ACAnalysis(["vout"], sources=["v(out)"])
    csv = tmp_path / "a.csv"
    an.persist_to_csv(str(tab), str(csv))
    assert list(pd.read_csv(csv).columns) == ["frequency", "vout_mag", "vout_phase"]


def test_the_raw_capture_looks_up_the_testbench_names(tmp_path):
    np = pytest.importorskip("numpy")
    an = analyses.TransientAnalysis(["vin"], sources=["v(in)"])
    out = tmp_path / "t.tab"
    an.write_tab_from_raw({"time": np.array([0.0, 1.0]), "v(in)": np.array([2.0, 3.0])},
                          str(out))
    assert out.read_text(encoding="utf-8").split() == [
        "0.000000e+00", "2.000000e+00", "1.000000e+00", "3.000000e+00"]


def test_the_ngspice_echo_asks_for_the_testbench_name():
    from chipify.engines.ngspice import NgspiceSimulator

    test = _Test("tb", [Value("gain_ol", None, None, None, source="gain"),
                        Value("bw", None, None, None)])
    deck = ".control\nac dec 10 1 1e9\nmeas ac gain max vdb(out)\nquit\n.endc\n.end\n"
    assert "echo MY_DATA:$&gain $&bw" in NgspiceSimulator()._finalize_netlist(deck, test)


def test_the_vacask_lookup_uses_the_testbench_name(monkeypatch):
    from chipify import simulator
    from chipify.engines import vacask as vacask_mod

    monkeypatch.setattr(vacask_mod.Path, "exists", lambda _self: True)
    monkeypatch.setattr(vacask_mod, "_read_raw_file",
                        lambda _f: {"dc": {"outp": [0.9], "__x__": [0.0]}})
    test = _Test("tb_v", [Value("v_plus", None, None, None, source="outp")])
    test.measure, test.analyses = {}, []
    line, err = simulator._vacask_extract_results("x.raw", test, {})
    assert err is None and line.split() == ["MY_DATA:", "0.9"]


def test_a_measure_entry_defines_an_aliased_measurement_on_vacask(monkeypatch):
    """VACASK computes a value from a measure: entry under its testbench name;
    an alias must not stop that, nor turn the entry into a second column."""
    from chipify import simulator
    from chipify.engines import vacask as vacask_mod

    stim = _stim({"tb_v": {
        "measure": {"vc_final": "last(vout)"},
        "vc_final": {"min": 0.9, "alias": "v_final"},
    }})
    (test,) = stim.tests
    monkeypatch.setattr(vacask_mod.Path, "exists", lambda _self: True)
    monkeypatch.setattr(vacask_mod, "_read_raw_file", lambda _f: {
        "transient": {"vout": [0.1, 0.95], "__x__": [0.0, 1.0]}})
    line, err = simulator._vacask_extract_results("x.raw", test, {})
    assert err is None and line.split() == ["MY_DATA:", "0.95"]

    sample = {"v_final": 0.95}
    simulator._eval_scalar_measures(test, sample, {})
    assert sample == {"v_final": 0.95}          # not evaluated again as a column


def test_a_value_without_an_alias_is_its_own_source():
    assert Value("gain", None, None, None).source == "gain"
    with pytest.raises(ValueError):
        analyses.TransientAnalysis(["a", "b"], sources=["a"])
