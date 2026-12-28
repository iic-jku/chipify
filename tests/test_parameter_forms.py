# Copyright (c) 2026 Santiago Hofwimmer
"""The mapping form of a sweep parameter: role, inclusive step, points.

``parameters:`` entries may be a mapping with a ``role`` (condition or design
parameter) and ``values``, ``from/to/step`` or ``from/to/points``. The editor
writes this form so that nobody has to type ``range(…)`` or ``linspace(…)``;
the old forms stay valid.
"""
from __future__ import annotations

import textwrap

import pytest

from chipify.schema import (
    MAX_PARAM_VALUES,
    ROLE_CONDITION,
    ROLE_DESIGN,
    SchemaError,
    expand_parameter,
    validate_datasheet,
    validate_parameters,
)


def _values(raw):
    return expand_parameter("p", raw)[0]


# ── from / to / step ──────────────────────────────────────────────────────────

def test_step_includes_the_end_value():
    assert _values({"from": 1, "to": 5, "step": 1}) == [1, 2, 3, 4, 5]


def test_whole_number_steps_stay_ints():
    """As range() does: a seed must render as 3, not 3.0."""
    values = _values({"from": 0, "to": 9, "step": 3})
    assert values == [0, 3, 6, 9]
    assert all(type(v) is int for v in values)


def test_float_steps_land_on_the_decimal_values():
    assert _values({"from": 0, "to": 1, "step": 0.1}) == [
        0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
    assert _values({"from": 1.62, "to": 1.98, "step": 0.18}) == [1.62, 1.8, 1.98]


def test_a_step_that_misses_the_end_stops_before_it():
    assert _values({"from": 0, "to": 10, "step": 4}) == [0, 4, 8]


def test_a_negative_step_sweeps_down():
    assert _values({"from": 5, "to": 1, "step": -2}) == [5, 3, 1]


def test_from_equal_to_is_one_value():
    assert _values({"from": 27, "to": 27, "step": 5}) == [27]


def test_yaml_1_1_exponent_strings_are_numbers():
    """PyYAML reads 1e-6 (no dot) as a string."""
    assert _values({"from": "1e-6", "to": "3e-6", "step": "1e-6"}) == [1e-06, 2e-06, 3e-06]


# ── from / to / points ────────────────────────────────────────────────────────

def test_points_are_evenly_spaced():
    assert _values({"from": 0, "to": 1, "points": 5}) == [0.0, 0.25, 0.5, 0.75, 1.0]
    assert _values({"from": 0.6, "to": 0.9, "points": 4, "scale": "lin"}) == [
        0.6, 0.7, 0.8, 0.9]


def test_log_points_take_values_not_exponents():
    assert _values({"from": 1e3, "to": 1e6, "points": 4, "scale": "log"}) == [
        1000.0, 10000.0, 100000.0, 1000000.0]


def test_one_point_is_the_start():
    assert _values({"from": 2, "to": 9, "points": 1}) == [2.0]


# ── values ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ({"values": [1, 2]}, [1, 2]),
    ({"values": "range(3)"}, [0, 1, 2]),
    ({"values": "tt"}, ["tt"]),
    ({"values": 1.8}, [1.8]),
])
def test_values_take_every_plain_form(raw, expected):
    assert _values(raw) == expected


def test_the_plain_forms_are_unchanged():
    assert validate_parameters({
        "temp": [27, 85], "seed": "range(2)", "vdd": 1.8, "corner": "tt",
    }) == {"temp": [27, 85], "seed": [0, 1], "vdd": [1.8], "corner": ["tt"]}


# ── role ──────────────────────────────────────────────────────────────────────

def test_role_defaults_to_condition():
    assert expand_parameter("p", [1, 2])[1] == ROLE_CONDITION
    assert expand_parameter("p", {"values": [1, 2]})[1] == ROLE_CONDITION
    assert expand_parameter("p", {"role": "Design", "values": [1]})[1] == ROLE_DESIGN


def test_design_params_are_listed_in_datasheet_order(tmp_path):
    from chipify.util import Stimuli

    text = textwrap.dedent("""
        parameters:
          L: {role: design, values: [1, 2]}
          temp: [27]
          W: {role: design, from: 1, to: 3, step: 1}
          vdd: {role: condition, values: [1.8]}
        tests:
          tb:
            gain: {min: 1}
        """)
    import yaml
    assert validate_datasheet(yaml.safe_load(text)).design_params == ["L", "W"]
    # Stimuli copies the validated attributes one by one: it must copy this one.
    path = tmp_path / "d.yaml"
    path.write_text(text, encoding="utf-8")
    stim = Stimuli(path)
    assert stim.design_params == ["L", "W"]
    assert stim.params["W"] == [1, 2, 3]


# ── errors ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, message", [
    ({"from": 0, "to": 1, "step": 0}, "step must not be 0"),
    ({"from": 0, "to": 1, "step": -1}, "never gets from 0 to 1"),
    ({"from": 0, "to": 1}, "exactly one of"),
    ({"values": [1], "step": 1}, "exactly one of"),
    ({"from": 0, "to": 1, "step": 1, "points": 2}, "exactly one of"),
    ({"values": [1], "from": 0}, "cannot be combined"),
    ({"from": 0, "to": 1, "step": 1, "scale": "log"}, "'scale' belongs to"),
    ({"to": 1, "step": 1}, "needs 'from'"),
    ({"from": 0, "to": 1, "stepp": 1}, "unknown key(s) ['stepp']"),
    ({"role": "corner", "values": [1]}, "role must be one of"),
    ({"from": "abc", "to": 1, "step": 1}, "from must be a number"),
    ({"from": True, "to": 1, "step": 1}, "from must be a number"),
    ({"from": 0, "to": 1, "points": 0}, "at least 1"),
    ({"from": 0, "to": 1, "points": 2.5}, "whole number"),
    ({"from": 0, "to": 1, "points": 3, "scale": "log"}, "above 0"),
    ({"from": 0, "to": 1, "points": 3, "scale": "dec"}, "scale must be one of"),
    ({"from": 0, "to": 1, "step": 1e-12}, f"at most {MAX_PARAM_VALUES}"),
    ({"from": 0, "to": 1, "points": MAX_PARAM_VALUES + 1}, f"at most {MAX_PARAM_VALUES}"),
])
def test_malformed_mappings_name_the_parameter(raw, message):
    with pytest.raises(SchemaError) as exc:
        expand_parameter("W_M1", raw)
    assert "Parameter 'W_M1'" in str(exc.value)
    assert message in str(exc.value)


def test_a_malformed_mapping_fails_the_datasheet():
    with pytest.raises(SchemaError, match="parameter|Parameter 'vdd'"):
        validate_datasheet({"parameters": {"vdd": {"from": 1, "to": 2}},
                            "tests": {"tb": {"gain": {}}}})
