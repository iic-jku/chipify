# Copyright (c) 2026 Santiago Hofwimmer
"""Buses: found by name, decoded, and the format that suits their waveforms."""
from __future__ import annotations

import numpy as np
import pytest

from chipify import buses as b


# ── Names ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("signals, name, base", [
    (["v(out3)", "v(out2)", "v(out1)", "v(out0)"], "out[3:0]", "out"),
    (["out0", "out1"], "out[1:0]", "out"),
    (["v(d[4])", "v(d[5])"], "d[5:4]", "d"),
    (["d<0>", "d<1>", "d<2>"], "d[2:0]", "d"),
    (["v(x1.b1)", "v(x1.b0)"], "x1.b[1:0]", "x1.b"),
    (['v("d[1]")', 'v("d[0]")'], "d[1:0]", "d"),
])
def test_a_bus_is_found_in_every_way_of_writing_it(signals, name, base):
    bus, = b.find_buses(signals)
    assert (bus.name, bus.base) == (name, base)
    assert len(bus.bits) == len(signals) and set(bus.bits) == set(signals)
    assert bus.bits[0] == min(signals)                      # lowest number first


@pytest.mark.parametrize("signals", [
    ["v(out0)"],                                            # one bit
    ["v(out0)", "v(out2)"],                                 # bit 1 missing
    ["v(net1)", "v(net2)"], ["v(x1.net1)", "v(x1.net2)"],   # xschem's own names
    ["v(#net1)", "v(#net2)"],
    ["i(r0)", "i(r1)"],                                     # currents
    ["v(a0)", "v(b1)"], ["v(d[0])", "v(d1)"],
])
def test_these_are_no_bus(signals):
    assert b.find_buses(signals) == []
    assert b.with_buses(signals) == [(s, None) for s in signals]


def test_a_list_shows_a_bus_once_and_resolves_it():
    have = ["vin", "v(out1)", "v(out0)", "gain"]
    names = [n for n, _bus in b.with_buses(have)]
    assert names == ["vin", "out[1:0]", "gain"]
    assert b.expand(names, have) == ["vin", "v(out0)", "v(out1)", "gain"]
    assert b.expand(["out[1:0]", "v(out1)"], have) == ["v(out0)", "v(out1)"]
    assert b.collapse(["v(out1)", "vin", "v(out0)"], have) == ["out[1:0]", "vin"]
    assert b.collapse(["v(out1)", "vin"], have) == ["v(out1)", "vin"]
    assert b.settings_key("out[1:0]", have) == "out" and b.settings_key("vin", have) == "vin"


def test_a_signal_named_like_a_bus_stays_a_signal():
    have = ["out[1:0]", "v(out1)", "v(out0)"]
    assert b.expand(["out[1:0]"], have) == ["out[1:0]"]
    assert b.make_groups(["out[1:0]"], have, {})[0].is_bus is False


# ── Settings ──────────────────────────────────────────────────────────────────

def test_settings_round_trip_and_keep_only_what_changed():
    raw = {"format": "Signed", "threshold": 0.9, "reverse": True}
    own = b.parse_settings(raw, "buses.out")
    assert own == b.BusSettings("signed", "0.9", True)
    assert own.as_yaml() == {"format": "signed", "threshold": 0.9, "reverse": True}
    assert b.BusSettings(threshold="VDD/2").as_yaml() == {"threshold": "VDD/2"}
    assert b.parse_settings(None, "x").as_yaml() == {}


@pytest.mark.parametrize("raw, part", [
    ("hex", "buses.out: expected a mapping"), ({"fmt": "hex"}, "unknown key"),
    ({"format": "octal"}, "buses.out.format: unknown format 'octal'"),
    ({"threshold": [1]}, "buses.out.threshold"), ({"reverse": "yes"}, "buses.out.reverse"),
])
def test_wrong_settings_name_their_place(raw, part):
    with pytest.raises(ValueError, match="buses.out") as exc:
        b.parse_settings(raw, "buses.out")
    assert part in str(exc.value)


def test_schema_reads_the_block_and_reports_a_mistake():
    from chipify.schema import SchemaError, validate_datasheet
    sheet = {"parameters": {"temp": [27]}, "tests": {"tb": {"gain": {"min": 1}}}}
    assert validate_datasheet(sheet).buses == {}
    stim = validate_datasheet({**sheet, "buses": {"out": {"format": "binary"}}})
    assert stim.buses["out"].format == "binary"
    for bad in ({"out": {"format": "octal"}}, ["out"]):
        with pytest.raises(SchemaError, match="buses"):
            validate_datasheet({**sheet, "buses": bad})


# ── Decoding ──────────────────────────────────────────────────────────────────

def _counter(bits: int = 3, step: int = 20, high: float = 1.5):
    """A counter's levels: 0, 1, 2 … each for *step* samples, instant edges."""
    codes = np.repeat(np.arange(2 ** bits), step)
    return (np.arange(codes.size, dtype=float),
            np.array([(codes >> k & 1) * high for k in range(bits)]))


def test_a_counter_counts_without_values_in_between():
    x, levels = _counter()
    dec = b.decode(x, levels, b.auto_threshold(levels))
    assert dec.values == list(range(8))
    assert dec.edges[0] == 0 and dec.edges[-1] == x[-1]
    np.testing.assert_allclose(dec.edges[1:-1], np.arange(1, 8) * 20 - 0.5)
    assert [dec.at(5.0), dec.at(25.0), dec.at(x[-1])] == [0, 1, 7] and dec.at(-1.0) is None


def test_bits_that_switch_between_the_same_points_are_one_change():
    # Bit 0 falls slowly from 1.0, bit 1 rises from 0: they cross 0.5 at
    # different times inside one step.
    x = np.array([0.0, 1.0, 2.0, 3.0])
    levels = np.array([[1.0, 1.0, 0.4, 0.0], [0.0, 0.0, 0.9, 1.0]])
    dec = b.decode(x, levels, 0.5)
    assert dec.values == [1, 2]
    assert dec.edges[1] == pytest.approx(1 + 0.5 / 0.6)     # the last one across


def test_repeated_points_backward_sweeps_and_gaps():
    x = np.array([0.0, 1.0, 1.0, 1.0, 2.0])
    dec = b.decode(x, np.array([[0, 0, 1, 0, 0.0]]), 0.5)
    assert dec.values == [0]                                # the 1 lasts no time
    back = b.decode(np.array([2.0, 1.0, 0.0]), np.array([[0.0, 0.0, 1.0]]), 0.5)
    assert back.values == [0, 1] and back.edges[0] > back.edges[-1]
    assert back.at(1.9) == 0 and back.at(0.1) == 1
    nan = b.decode(np.array([0.0, 1.0, 2.0]), np.array([[1.0, np.nan, 1.0]]), 0.5)
    assert nan.values == [1]
    assert b.decode(np.array([]), np.zeros((2, 0)), 0.5) is None


def test_constant_buses_and_swept_supplies():
    x = np.arange(5.0)
    low, high = np.full((2, 5), 1e-3), np.full((2, 5), 0.8)
    assert b.decode(x, low, b.auto_threshold(low)).values == [0]      # noise is no 1
    assert b.decode(x, high, b.auto_threshold(high)).values == [3]
    for vdd in (0.8, 1.2, 3.3):
        x, levels = _counter(high=vdd)
        assert b.auto_threshold(levels) == pytest.approx(vdd / 2)
        assert b.decode(x, levels, b.auto_threshold(levels)).values == list(range(8))


def test_wide_buses_do_not_overflow():
    levels = np.ones((70, 3))
    assert b.decode(np.arange(3.0), levels, 0.5).values == [2 ** 70 - 1]


def test_groups_follow_the_bit_order():
    have = ["o0", "o1"]
    x, levels = np.arange(2.0), {"o0": [1.0, 1.0], "o1": [0.0, 0.0]}
    for reverse, value in ((False, 1), (True, 2)):
        g, = b.make_groups(["o[1:0]"], have, {"o": b.BusSettings(reverse=reverse)})
        assert b.decode(x, np.array([levels[s] for s in g.bits]), 0.5).values == [value]


# ── The automatic format ──────────────────────────────────────────────────────

def _format(x, levels) -> str:
    stats = b.BusStats(len(levels))
    stats.add(x, levels, b.auto_threshold(levels))
    return stats.format()


def _bank(bits: int):
    x = np.linspace(0, 1, 2000)
    return x, np.array([(x > (k + 1) / (bits + 1)) * 1.5 for k in range(bits)])


def test_automatic_format():
    assert _format(*_counter(4)) == "hex"
    assert _format(*_bank(8)) == "analog"                   # fills up from bit 0
    assert _format(*_bank(3)) == "hex"                      # too small to tell
    x = np.linspace(0, 1, 2000)
    assert _format(x, np.array([np.sin(9 * x + k) for k in range(4)])) == "analog"
    # One switch from all zeros to all ones is also "filled", but no bank.
    assert _format(x, np.array([(x > 0.5) * 1.5] * 8)) == "hex"


def test_the_automatic_format_weighs_time_not_points():
    # A simulator puts most of its points on the edge: 900 of 1000 here.
    x = np.concatenate([np.linspace(0, 1, 50), np.linspace(1, 1.001, 900),
                        np.linspace(1.001, 2, 50)])
    y = np.interp(x, [1, 1.001], [0, 1.5])
    assert _format(x, np.array([y, y])) == "hex"


# ── Texts ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fmt, text, marked", [
    ("hex", "0A", "0x0A"), ("binary", "01010", "0b01010"),
    ("unsigned", "10", "10"), ("signed", "10", "10")])
def test_formats(fmt, text, marked):
    assert b.format_value(10, 5, fmt) == text
    assert b.format_value(10, 5, fmt, prefix=True) == marked


def test_signed_is_twos_complement():
    assert [b.format_value(v, 4, "signed") for v in (0, 7, 8, 15)] == ["0", "7", "-8", "-1"]


def test_texts_only_where_they_fit(monkeypatch):
    texts = [b.ValueText("d", 0, 1, 0.5, "A"), b.ValueText("d", 1, 10, 0.5, "B"),
             b.ValueText("d", 10, 20, 0.5, "C")]
    assert [t for _x, _y, t in b.fitting_texts(texts, (0, 20), 100, 6)] == ["C", "B"]
    # Zoomed in, the narrow box has room, and its text sits in the visible part.
    assert b.fitting_texts(texts, (0.5, 1.0), 100, 6) == [(0.75, 0.5, "A")]
    assert b.fitting_texts(texts, (30, 40), 100, 6) == []
    monkeypatch.setattr(b, "MAX_TEXTS", 1)
    assert [t for _x, _y, t in b.fitting_texts(texts, (0, 20), 100, 6)] == ["C"]
