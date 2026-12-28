# Copyright (c) 2026 Santiago Hofwimmer
"""
schema.py – TypedDicts and validation helpers for the Chipify datasheet YAML.

TypedDicts define the expected structure of a parsed datasheet.yaml so that
editors and mypy can provide type-checked access to the data.

``validate_datasheet(data)`` is the single entry-point: it converts a raw
``yaml.safe_load()`` dict into validated Python objects, raising ``SchemaError``
with a precise error path on any structural or semantic problem.

Note: The heavy model classes (Stimuli, Test, Value) still live in util.py.
schema.py imports from util to build those objects; util.py must NOT import
from schema.py to avoid circular imports.
"""
from __future__ import annotations

import ast
import logging
import math
from typing import Any

import numpy as np

log = logging.getLogger("chipify.schema")


# ── Exceptions ────────────────────────────────────────────────────────────────

class SchemaError(ValueError):
    """Raised when a datasheet.yaml violates the expected schema."""


def _supported_engines() -> tuple[str, ...]:
    """Valid per-testbench ``engine:`` values, from the engine registry.

    ``chipify.engines`` is import-light (no simulator modules are loaded just
    to list names), so datasheet validation stays cheap while still accepting
    drop-in engine plugins. Falls back to the built-in pair if the registry
    can't load for any reason.
    """
    try:
        from chipify.engines import engine_names
        return engine_names()
    except Exception:
        return ("ngspice", "vacask")


# ── Allowed range DSL functions ───────────────────────────────────────────────

_ALLOWED_CALLS: dict[str, Any] = {
    "range": range,
    "linspace": np.linspace,
    "logspace": np.logspace,
}


def _parse_range_dsl(value: str) -> list[int] | list[float]:
    """
    Parse a YAML parameter value that encodes a sequence via a safe DSL.

    Allowed forms
    -------------
    - ``range(N)``                 → list(range(N)), integers
    - ``range(start, stop)``       → list(range(start, stop)), integers
    - ``range(start, stop, step)`` → list(range(start, stop, step)), integers
    - ``linspace(start, stop, N)`` → list of N evenly spaced floats
    - ``logspace(start, stop, N)`` → list of N log-spaced floats

    Any other expression is rejected with ValueError (no eval() is used).

    Parameters
    ----------
    value:
        The raw string from the YAML file, e.g. ``"range(10)"`` or
        ``"linspace(0, 1, 5)"``.

    Returns
    -------
    list[int] | list[float]
        Evaluated sequence as a Python list. ``range`` stays integer, as its
        arguments are: as floats, ``seed: range(200)`` rendered
        ``.option SEED = 3.0`` and stored ``seed = 3.0`` in the results.

    Raises
    ------
    ValueError
        If the expression is not one of the allowed forms, uses unsupported
        node types, or contains non-numeric arguments.
    """
    try:
        tree = ast.parse(value.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Syntax error in range DSL {value!r}: {exc}") from exc

    body = tree.body
    if not isinstance(body, ast.Call):
        raise ValueError(
            f"Range DSL {value!r}: top-level must be a function call "
            f"(range, linspace, logspace)."
        )

    # Resolve function name
    func_node = body.func
    if not isinstance(func_node, ast.Name):
        raise ValueError(
            f"Range DSL {value!r}: function must be a plain name, not an attribute."
        )
    func_name = func_node.id
    if func_name not in _ALLOWED_CALLS:
        raise ValueError(
            f"Range DSL {value!r}: function {func_name!r} is not allowed. "
            f"Use one of: {sorted(_ALLOWED_CALLS)!r}"
        )

    # No keyword args (starred args are rejected by the constant-only
    # argument check below).
    if body.keywords:
        raise ValueError(f"Range DSL {value!r}: keyword arguments are not supported.")

    # Extract numeric arguments — only constants allowed
    args: list[float | int] = []
    for i, arg in enumerate(body.args):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
            args.append(arg.value)
        elif isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub):
            # Allow negation of constants: range(-5, 5)
            inner = arg.operand
            if isinstance(inner, ast.Constant) and isinstance(inner.value, (int, float)):
                args.append(-inner.value)
            else:
                raise ValueError(
                    f"Range DSL {value!r}: argument {i} is not a numeric constant."
                )
        else:
            raise ValueError(
                f"Range DSL {value!r}: argument {i} is not a numeric constant."
            )

    # Call the allowed function
    fn = _ALLOWED_CALLS[func_name]
    if func_name == "range":
        # int() used to truncate silently: range(2.5) swept 0 and 1.
        fractional = [a for a in args if not float(a).is_integer()]
        if fractional:
            raise ValueError(
                f"Range DSL {value!r}: range() takes whole numbers, got "
                f"{fractional}; use linspace() for fractional steps."
            )
        try:
            return list(fn(*[int(a) for a in args]))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Range DSL {value!r}: failed to evaluate range({args!r}): {exc}"
            ) from exc
    try:
        # linspace / logspace return numpy arrays.
        return [float(x) for x in fn(*args).tolist()]
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Range DSL {value!r}: failed to evaluate {func_name}({args!r}): {exc}"
        ) from exc


def _parse_scalar_value(raw: Any) -> float | None:
    """Convert a YAML scalar (str/int/float/None) to float or None.

    Raises SchemaError for values that are present but not numeric, so a typo
    like ``min: abc`` fails loudly instead of silently dropping the bound.
    """
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise SchemaError(f"expected a number, got {raw!r}") from exc


# ── Sweep parameters ──────────────────────────────────────────────────────────

#: A parameter's role. Conditions (temperature, supply, corner, seed) are what
#: one design has to survive; design parameters (a device's W or L) choose the
#: design, so yield is taken per combination of their values (a design point)
#: instead of pooled over every run.
ROLE_CONDITION = "condition"
ROLE_DESIGN = "design"
PARAM_ROLES = (ROLE_CONDITION, ROLE_DESIGN)

#: Keys the mapping form of a parameter may carry.
_PARAM_KEYS = ("role", "values", "from", "to", "step", "points", "scale")
#: ``scale:`` of the ``from/to/points`` form.
PARAM_SCALES = ("lin", "log")
#: Upper bound on one parameter's values in the ``from/to`` forms. Checked
#: before any value is built, so a mistyped step (1e-12 instead of 1e-6) fails
#: at once instead of building a list of a trillion floats.
MAX_PARAM_VALUES = 1_000_000


def _param_number(name: str, key: str, raw: Any) -> int | float:
    """A ``from``/``to``/``step``/``points`` value as a finite number.

    Strings are accepted because PyYAML (YAML 1.1) reads ``1e-6``, which has
    no dot, as the string '1e-6'. Whole-number text stays an int.
    """
    if isinstance(raw, bool) or raw is None:
        raise SchemaError(f"Parameter {name!r}: {key} must be a number, got {raw!r}")
    value: int | float
    if isinstance(raw, (int, float)):
        value = raw
    else:
        text = str(raw).strip()
        try:
            value = int(text)
        except ValueError:
            try:
                value = float(text)
            except ValueError:
                raise SchemaError(
                    f"Parameter {name!r}: {key} must be a number, got {raw!r}") from None
    if not math.isfinite(value):
        raise SchemaError(f"Parameter {name!r}: {key} must be finite, got {raw!r}")
    return value


def _round_sig(value: float) -> float:
    """*value* at 12 significant digits: a 0.1 step lands on 0.3, not 0.30000000000000004."""
    return float(f"{value:.12g}")


def _step_values(name: str, start: int | float, stop: int | float,
                 step: int | float) -> list[int] | list[float]:
    """``from``, ``from + step``, … up to and including ``to``.

    Inclusive, unlike ``range``: a sweep written "from 1 to 5 step 1" means 1
    to 5. A step that misses ``to`` by rounding error (0.36 / 0.18) still
    reaches it. Whole-number bounds and step stay ints, as ``range`` does.
    """
    if step == 0:
        raise SchemaError(f"Parameter {name!r}: step must not be 0.")
    span = stop - start
    if span != 0 and (span > 0) != (step > 0):
        raise SchemaError(
            f"Parameter {name!r}: a step of {step} never gets from {start} to {stop}.")
    count = span / step
    if count >= MAX_PARAM_VALUES:
        raise SchemaError(
            f"Parameter {name!r}: from {start} to {stop} in steps of {step} gives "
            f"{math.floor(count) + 1:.4g} values (at most {MAX_PARAM_VALUES}).")
    n = math.floor(count + 1e-9 * max(1.0, abs(count))) + 1
    if all(isinstance(x, int) for x in (start, stop, step)):
        return [int(start) + i * int(step) for i in range(n)]
    return [_round_sig(start + i * step) for i in range(n)]


def _points_values(name: str, start: int | float, stop: int | float,
                   raw_points: Any, scale: str) -> list[float]:
    """*points* values from ``from`` to ``to``, evenly spaced or geometric.

    ``scale: log`` takes the bounds as values (1e3 to 1e6), not as exponents
    the way the ``logspace`` DSL does.
    """
    points = _param_number(name, "points", raw_points)
    if float(points) != int(points) or points < 1:
        raise SchemaError(
            f"Parameter {name!r}: points must be a whole number of at least 1, "
            f"got {raw_points!r}")
    n = int(points)
    if n > MAX_PARAM_VALUES:
        raise SchemaError(
            f"Parameter {name!r}: {n} points (at most {MAX_PARAM_VALUES}).")
    if scale == "log":
        if start <= 0 or stop <= 0:
            raise SchemaError(
                f"Parameter {name!r}: a logarithmic sweep needs from and to above 0, "
                f"got {start} and {stop}.")
        values = np.geomspace(float(start), float(stop), n)
    else:
        values = np.linspace(float(start), float(stop), n)
    return [_round_sig(float(v)) for v in values.tolist()]


def _expand_values(name: str, value: Any) -> list[Any]:
    """A list, a range-DSL string or a scalar as the list of values to sweep.

    Scalars (numbers and non-DSL strings) become one-element lists so that
    every parameter is a sweepable sequence — ``generate_cases`` builds the
    case grid with ``itertools.product``, which would otherwise crash on a
    bare number or silently sweep a bare string character by character.
    """
    if isinstance(value, str):
        # Only attempt DSL parsing for strings that look like function calls
        stripped = value.strip()
        if stripped and stripped[0].isalpha() and "(" in stripped:
            try:
                return list(_parse_range_dsl(stripped))
            except ValueError as exc:
                raise SchemaError(f"Parameter {name!r}: {exc}") from exc
        return [value]
    if isinstance(value, list):
        return value
    return [value]


def _expand_mapping(name: str, spec: dict[Any, Any]) -> tuple[list[Any], str]:
    """The mapping form: a ``role`` plus ``values`` or a ``from/to`` range."""
    unknown = [str(k) for k in spec if k not in _PARAM_KEYS]
    if unknown:
        raise SchemaError(
            f"Parameter {name!r}: unknown key(s) {unknown}; "
            f"use {', '.join(_PARAM_KEYS)}.")
    raw_role = spec.get("role")
    role = ROLE_CONDITION if raw_role is None else str(raw_role).strip().lower()
    if role not in PARAM_ROLES:
        raise SchemaError(
            f"Parameter {name!r}: role must be one of {list(PARAM_ROLES)}, got {raw_role!r}")

    forms = [k for k in ("values", "step", "points") if k in spec]
    if len(forms) != 1:
        found = f"got {' and '.join(forms)}" if forms else "got none"
        raise SchemaError(
            f"Parameter {name!r}: give exactly one of 'values', 'from/to/step' "
            f"or 'from/to/points' ({found}).")
    if forms == ["values"]:
        extra = [k for k in ("from", "to", "scale") if k in spec]
        if extra:
            raise SchemaError(
                f"Parameter {name!r}: {extra} cannot be combined with 'values'.")
        return _expand_values(name, spec["values"]), role

    missing = [k for k in ("from", "to") if k not in spec]
    if missing:
        raise SchemaError(
            f"Parameter {name!r}: the range needs {' and '.join(map(repr, missing))}.")
    start = _param_number(name, "from", spec["from"])
    stop = _param_number(name, "to", spec["to"])
    if forms == ["step"]:
        if "scale" in spec:
            raise SchemaError(
                f"Parameter {name!r}: 'scale' belongs to the from/to/points form.")
        return _step_values(name, start, stop,
                            _param_number(name, "step", spec["step"])), role
    scale = str(spec.get("scale") or "lin").strip().lower()
    if scale not in PARAM_SCALES:
        raise SchemaError(
            f"Parameter {name!r}: scale must be one of {list(PARAM_SCALES)}, "
            f"got {spec.get('scale')!r}")
    return _points_values(name, start, stop, spec["points"], scale), role


def expand_parameter(name: str, raw: Any) -> tuple[list[Any], str]:
    """One ``parameters:`` entry as ``(values to sweep, role)``.

    The only expansion of a parameter: the datasheet loader and the editor's
    value preview both call it, so the preview always shows what a run sweeps.
    Accepts a list, a scalar, a range-DSL string, or the mapping form::

        vdd:  {from: 1.62, to: 1.98, step: 0.18}               # inclusive
        fin:  {from: 1.0e3, to: 1.0e6, points: 4, scale: log}  # lin | log
        W_M1: {role: design, values: [1.0e-6, 2.0e-6]}         # any plain form

    Raises SchemaError naming the parameter on any malformed entry.
    """
    if isinstance(raw, dict):
        return _expand_mapping(name, raw)
    return _expand_values(name, raw), ROLE_CONDITION


def _validate_parameter_block(
    params_raw: dict[str, Any],
) -> tuple[dict[str, list[Any]], list[str]]:
    """The ``parameters:`` block as (name -> values, design parameter names)."""
    values: dict[str, list[Any]] = {}
    design: list[str] = []
    for key, raw in params_raw.items():
        if not isinstance(key, str):
            raise SchemaError(f"Parameter key must be a string, got {key!r}")
        values[key], role = expand_parameter(key, raw)
        if role == ROLE_DESIGN:
            design.append(key)
    return values, design


def validate_parameters(params_raw: dict[str, Any]) -> dict[str, Any]:
    """
    Validate and normalise the ``parameters:`` block.

    Every entry is expanded by :func:`expand_parameter` into the list of values
    it sweeps (DSL strings and ``from/to`` ranges expanded, scalars wrapped).

    Returns a dict mapping parameter names to lists of values.
    Raises SchemaError on malformed entries.
    """
    return _validate_parameter_block(params_raw)[0]


def _validate_description(data: dict[str, Any]) -> str:
    """The datasheet's optional one-line ``description:``.

    Shown on the report cover and on the batch report's summary page, so it is
    collapsed to a single line: a YAML block scalar would otherwise carry its
    line breaks into a table cell.
    """
    raw = data.get("description")
    if raw is None:
        return ""
    if isinstance(raw, (dict, list)):
        raise SchemaError(f"description: expected text, got {type(raw).__name__}")
    return " ".join(str(raw).split())


def _validate_equations(data: dict[str, Any], key: str) -> list[dict[str, str]]:
    """Validate a top-level equations block into ``[{"name", "expr"}]`` form.

    Accepts the natural YAML mapping (``name: expr``) as well as the legacy
    settings.json list-of-dicts shape. Names must be Python identifiers —
    they become DataFrame column names / plot signal names.
    """
    raw = data.get(key)
    if raw is None:
        return []
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif isinstance(raw, list):
        pairs = []
        for i, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise SchemaError(f"{key}[{i}]: expected a mapping, got {entry!r}")
            pairs.append((entry.get("name", ""), entry.get("expr", "")))
    else:
        raise SchemaError(
            f"{key}: expected a mapping of name → expression, got {type(raw).__name__}"
        )

    out: list[dict[str, str]] = []
    for name, expr in pairs:
        name_s = str(name).strip()
        expr_s = str(expr).strip() if expr is not None else ""
        if not name_s.isidentifier():
            raise SchemaError(
                f"{key}.{name_s or '<empty>'}: equation name must be a valid "
                f"identifier (it becomes a result column)."
            )
        if not expr_s:
            raise SchemaError(f"{key}.{name_s}: expression must not be empty.")
        out.append({"name": name_s, "expr": expr_s})
    return out


def _validate_buses(data: dict[str, Any]) -> "Any":
    """The top-level ``buses:`` block as ``{name: BusSettings}``."""
    from chipify.buses import parse_settings
    raw = data.get("buses")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SchemaError(f"buses: expected a mapping of bus names to settings, "
                          f"got {type(raw).__name__}.")
    try:
        return {str(name): parse_settings(entry, f"buses.{name}")
                for name, entry in raw.items()}
    except ValueError as exc:
        raise SchemaError(str(exc)) from None


def _validate_reports(data: dict[str, Any]) -> "Any":
    """Validate the top-level ``reports:`` block into a ``ReportsConfig``.

    Absent or empty yields an empty config, so datasheets that declare nothing
    are unaffected. Every error names the offending path, because a typo in a
    plot spec would otherwise only surface as a missing file much later.
    """
    from chipify.reports import (COMMON_KEYS, LATEX_FORMAT, PLOT_TYPES,
                                 PlotSpec, ReportsConfig)

    raw = data.get("reports")
    if raw is None:
        return ReportsConfig()
    if not isinstance(raw, dict):
        raise SchemaError(
            f"reports: expected a mapping, got {type(raw).__name__}."
        )

    def _formats(value: Any, path: str) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            raise SchemaError(f"{path}: expected a list of formats, "
                              f"got {type(value).__name__}.")
        known = _known_formats()
        out: list[str] = []
        for fmt in value:
            name = str(fmt).strip().lower().lstrip(".")
            if name not in known:
                raise SchemaError(
                    f"{path}: unknown format {name!r}. Available: "
                    f"{', '.join(sorted(known))}."
                )
            if name not in out:
                out.append(name)
        return out

    per_page = raw.get("plots_per_page")
    if per_page is None:
        per_page = 1
    # bool is an int subclass: `plots_per_page: true` must not read as 1.
    if isinstance(per_page, bool) or per_page not in (1, 2):
        raise SchemaError(
            f"reports.plots_per_page: expected 1 or 2, got {per_page!r}."
        )

    cfg = ReportsConfig(
        formats=_formats(raw.get("formats"), "reports.formats"),
        pdf=bool(raw.get("pdf", False)),
        markdown=bool(raw.get("markdown", False)),
        plots_per_page=int(per_page),
    )

    # Only an absent/null key defaults to "no plots": `plots: {}` is a typo for
    # a list and must be reported, not silently read as an empty one.
    plots_raw = raw.get("plots")
    if plots_raw is None:
        plots_raw = []
    if not isinstance(plots_raw, list):
        raise SchemaError(
            f"reports.plots: expected a list, got {type(plots_raw).__name__}."
        )

    for i, entry in enumerate(plots_raw):
        path = f"reports.plots[{i}]"
        if not isinstance(entry, dict):
            raise SchemaError(f"{path}: expected a mapping, got {entry!r}.")

        ptype = str(entry.get("type", "")).strip()
        if not ptype:
            raise SchemaError(f"{path}: missing required key 'type'.")
        if ptype not in PLOT_TYPES:
            raise SchemaError(
                f"{path}.type: unknown plot type {ptype!r}. Available: "
                f"{', '.join(sorted(PLOT_TYPES))}."
            )
        spec_type = PLOT_TYPES[ptype]

        allowed = set(COMMON_KEYS) | set(spec_type.required) | set(spec_type.optional)
        for key in entry:
            if key not in allowed:
                raise SchemaError(
                    f"{path}: unknown key {key!r} for plot type {ptype!r}. "
                    f"Allowed: {', '.join(sorted(allowed))}."
                )
        for key in spec_type.required:
            if not str(entry.get(key, "")).strip():
                raise SchemaError(
                    f"{path}: plot type {ptype!r} requires {key!r}."
                )

        # Validate the run selection against the same vocabulary the GUI uses,
        # so a typo is caught at load time rather than silently plotting all runs.
        if "runs" in entry:
            from chipify.uikit.services.transient_loader import parse_run_mode
            try:
                parse_run_mode(entry["runs"])
            except ValueError as exc:
                raise SchemaError(f"{path}.runs: {exc}") from None

        # A spectrum's window, against the vocabulary the plotter itself uses.
        if "window" in entry:
            from chipify.spectrum import check_window
            try:
                check_window(entry["window"])
            except ValueError as exc:
                raise SchemaError(f"{path}.window: {exc}") from None

        if "layout" in entry:
            from chipify.buses import LAYOUTS
            if entry["layout"] not in LAYOUTS:
                raise SchemaError(f"{path}.layout: unknown layout {entry['layout']!r}. "
                                  f"Available: {', '.join(LAYOUTS)}.")

        formats = _formats(entry.get("formats"), f"{path}.formats")
        if LATEX_FORMAT in formats and not spec_type.supports_latex:
            # Not fatal: report_service warns and still writes the other
            # formats. Failing the whole datasheet load over it would be
            # disproportionate for a presentational request.
            log.warning("%s: LaTeX export is not available for plot type %r; "
                        "it will be skipped.", path, ptype)

        options = {k: v for k, v in entry.items() if k not in COMMON_KEYS}
        cfg.plots.append(PlotSpec(
            type=ptype,
            name=str(entry.get("name", "")).strip(),
            formats=formats,
            options=options,
        ))

    return cfg


def _known_formats() -> set[str]:
    """Image extensions from the exporter registry, plus ``latex``."""
    from chipify.reports import LATEX_FORMAT
    try:
        from chipify.plugin_loader import get_exporter_plugins
        exts = {e.extension.lstrip(".").lower() for e in get_exporter_plugins()}
    except Exception:  # noqa: BLE001 — a broken user plugin must not block loading
        exts = {"png", "svg"}
    return exts | {LATEX_FORMAT}


def validate_datasheet(data: dict[str, Any]) -> "Any":  # returns util.Stimuli
    """
    Build and return a validated ``util.Stimuli`` object from a raw YAML dict.

    This is the authoritative entry-point for loading a datasheet.yaml.
    It replaces the ad-hoc parsing in ``Stimuli._load_from_yaml``.

    Raises
    ------
    SchemaError
        On structural violations (wrong types, missing required keys, bad
        range-DSL expressions).
    """
    from chipify.util import Stimuli, Test, Value  # local import to avoid circular dep

    if not isinstance(data, dict):
        raise SchemaError(f"Datasheet root must be a mapping, got {type(data).__name__}.")

    stim = Stimuli()
    stim.description = _validate_description(data)

    # ── Parameters ────────────────────────────────────────────────────────────
    params_raw = _mapping_block(data, ("parameters", "params", "sweep"),
                                "a mapping of parameter names to values")
    stim.params, stim.design_params = _validate_parameter_block(params_raw)

    # ── Custom equations (scalar + waveform) ──────────────────────────────────
    stim.equations = _validate_equations(data, "equations")
    stim.transient_equations = _validate_equations(data, "transient_equations")

    # ── Buses in the waveform plots ───────────────────────────────────────────
    stim.buses = _validate_buses(data)

    # ── Auto-generated plots / reports ────────────────────────────────────────
    stim.reports = _validate_reports(data)

    # ── Tests / Testbenches ───────────────────────────────────────────────────
    tests_raw = _mapping_block(data, ("tests", "testbenches", "measurements"),
                               "a mapping of testbenches")

    from chipify.analyses import SCHEMA_KEY_TO_CLASS, Analysis

    for tb_path, measurements in tests_raw.items():
        # An empty entry (`tb_x:` with nothing under it) is a testbench still
        # being written; run_sim refuses to dispatch one that declares nothing.
        if measurements is None:
            measurements = {}
        if not isinstance(measurements, dict):
            raise SchemaError(
                f"tests.{tb_path}: expected a mapping of measurements and "
                f"settings, got {type(measurements).__name__}"
            )

        analyses: list[Analysis] = []
        measure: dict[str, str] = {}
        engine: str | None = None
        netlist_source: str = "xschem"
        value_lst: list[Value] = []

        for val_name, bounds in measurements.items():
            if val_name in SCHEMA_KEY_TO_CLASS:
                if bounds is not None and not isinstance(bounds, list):
                    raise SchemaError(
                        f"tests.{tb_path}.{val_name}: expected a list of signals, "
                        f"got {type(bounds).__name__}"
                    )
                if bounds:
                    cls = SCHEMA_KEY_TO_CLASS[val_name]
                    names, sources = _signal_entries(f"tests.{tb_path}.{val_name}", bounds)
                    analyses.append(cls(signals=names, sources=sources))
                continue

            if val_name == "measure":
                if bounds is not None and not isinstance(bounds, dict):
                    raise SchemaError(
                        f"tests.{tb_path}.measure: expected a mapping of names "
                        f"to expressions, got {type(bounds).__name__}"
                    )
                measure = {k: str(v) for k, v in (bounds or {}).items()}
                continue

            if val_name == "engine":
                if bounds is not None:
                    eng = str(bounds).strip().lower()
                    supported = _supported_engines()
                    if eng and eng not in supported:
                        raise SchemaError(
                            f"tests.{tb_path}.engine: unknown engine {eng!r}; "
                            f"use one of {sorted(supported)}"
                        )
                    engine = eng or None
                continue

            if val_name == "source":
                if bounds is not None:
                    src = str(bounds).strip().lower()
                    allowed = {"xschem", "netlist"}
                    if src and src not in allowed:
                        raise SchemaError(
                            f"tests.{tb_path}.source: unknown source {src!r}; "
                            f"use one of {sorted(allowed)}"
                        )
                    netlist_source = src or "xschem"
                continue

            # Measurement boundary spec. Anything but a mapping used to mean "no
            # limits": `gain: [9, 11]` was a measurement that always passed.
            if bounds is None:
                bounds = {}
            if not isinstance(bounds, dict):
                raise SchemaError(
                    f"tests.{tb_path}.{val_name}: expected a mapping such as "
                    f"{{min: ..., max: ...}}, got {type(bounds).__name__}"
                )
            try:
                vmin = _parse_scalar_value(bounds.get("min", bounds.get("vmin")))
                vmax = _parse_scalar_value(bounds.get("max", bounds.get("vmax")))
                vtyp = _parse_scalar_value(bounds.get("typ", bounds.get("vtyp")))
            except SchemaError as exc:
                raise SchemaError(
                    f"tests.{tb_path}.{val_name}: {exc}"
                ) from exc
            unit_raw = bounds.get("unit", bounds.get("units"))
            unit = str(unit_raw).strip() or None if unit_raw is not None else None
            # The key is the testbench's name for the result; an alias is the
            # name chipify gives it everywhere else.
            alias = _alias(bounds.get("alias"), f"tests.{tb_path}.{val_name}")
            value_lst.append(
                Value(name=alias or str(val_name), vmin=vmin, vmax=vmax, vtyp=vtyp,
                      unit=unit, source=str(val_name))
            )

        t = Test(tb_path, value_lst)
        t.analyses = analyses
        t.measure = measure
        t.engine = engine
        t.netlist_source = netlist_source
        stim.addTest(t)

    _check_result_columns(stim)
    return stim


def _alias(raw: Any, path: str) -> str | None:
    """An optional ``alias:`` as stripped text; None when absent or blank."""
    if raw is None:
        return None
    if isinstance(raw, (dict, list, bool)):
        raise SchemaError(f"{path}.alias: expected a name, got {type(raw).__name__}")
    return str(raw).strip() or None


def _signal_entries(path: str, entries: list[Any]) -> tuple[list[str], list[str]]:
    """A ``*_signals`` list as (chipify's names, the testbench's names).

    An entry is the testbench's signal (``v(out)``), or a mapping
    ``{signal: v(in), alias: vin}`` when chipify should call it something
    else: the alias then names the CSV column, the plot legend and the
    transient-equation variable.
    """
    names: list[str] = []
    sources: list[str] = []
    aliased: dict[str, bool] = {}
    for i, entry in enumerate(entries):
        if isinstance(entry, dict):
            unknown = [str(k) for k in entry if k not in ("signal", "alias")]
            if unknown:
                raise SchemaError(f"{path}[{i}]: unknown key(s) {unknown}; use signal and alias.")
            source = str(entry.get("signal") or "").strip()
            if not source:
                raise SchemaError(f"{path}[{i}]: 'signal' is missing.")
            name = _alias(entry.get("alias"), f"{path}[{i}]") or source
        else:
            source = name = str(entry)
        # Two plain entries for the same signal were always accepted (they
        # share one column); a clash an alias creates is a naming mistake.
        is_alias = name != source
        if name in aliased and (is_alias or aliased[name]):
            raise SchemaError(f"{path}: two signals are named {name!r}; give one another alias.")
        aliased[name] = aliased.get(name, False) or is_alias
        names.append(name)
        sources.append(source)
    return names, sources


def _mapping_block(data: dict[str, Any], keys: tuple[str, ...],
                   expected: str) -> dict[str, Any]:
    """The first of *keys* present in *data*, which must be a mapping.

    An empty block (``tests:`` with nothing under it) reads as an empty
    mapping. Any other type used to be skipped without a word, so a list where
    the testbench mapping belongs became a plan with no testbenches at all.
    """
    for key in keys:
        if key not in data:
            continue
        block = data[key]
        if block is None:
            return {}
        if not isinstance(block, dict):
            raise SchemaError(f"{key}: expected {expected}, got {type(block).__name__}")
        return block
    return {}


def _check_result_columns(stim: Any) -> None:
    """Reject datasheet names that would share one column of the results.

    Results are stored by name alone, one ``sample[name]`` per run. Two
    testbenches declaring the same measurement shared a column: the later one
    overwrote the earlier value while its error scope still pointed at the
    first testbench. A measurement named like an input parameter, or a name
    equal to one of chipify's own columns, overwrote that column the same way.
    """
    from chipify.data_loader import RESERVED_COLUMNS, TB_PASS_SUFFIX, tb_error_col

    for test in stim.tests:
        # An alias may name a result like another result of the same testbench
        # (``gain: {alias: x}`` next to ``x:``): one column for two values.
        sources: dict[str, str] = {}
        for val in test.value_lst:
            if val.name in sources:
                raise SchemaError(
                    f"tests.{test.tb_path}.{val.source}: {sources[val.name]!r} of this "
                    f"testbench is already stored as {val.name!r}; give one of them "
                    f"another alias."
                )
            sources[val.name] = val.source

    owners: dict[str, str] = {}
    for test in stim.tests:
        # A measure: entry may compute a value of the same testbench; one named
        # like a value's testbench name defines that value, not a column.
        keys = {v.name: v.source for v in test.value_lst}
        names = dict.fromkeys([v.name for v in test.value_lst]
                              + [m for m in test.measure if m not in keys.values()])
        for name in names:
            owner = owners.setdefault(name, test.tb_path)
            if owner != test.tb_path:
                raise SchemaError(
                    f"tests.{test.tb_path}.{keys.get(name, name)}: testbench {owner!r} already "
                    f"declares {name!r}. Results are stored by name, so each "
                    f"testbench needs its own: give one of them an alias, for "
                    f"example 'alias: {name}_{test.tb_path}'."
                )

    generated = {col: "a column chipify writes itself" for col in RESERVED_COLUMNS}
    for test in stim.tests:
        generated[tb_error_col(test.tb_path)] = (
            f"the error column of testbench {test.tb_path!r}")
        generated[test.tb_path + TB_PASS_SUFFIX] = (
            f"the verdict column of testbench {test.tb_path!r}")
        for val in test.value_lst:
            generated[f"{val.name}_pass"] = f"the verdict column of {val.name!r}"

    for name, tb_path in owners.items():
        if name in stim.params:
            raise SchemaError(
                f"tests.{tb_path}.{name}: same name as the input parameter {name!r}."
            )
        if name in generated:
            raise SchemaError(f"tests.{tb_path}.{name}: same name as {generated[name]}.")
    for name in stim.params:
        if name in generated:
            raise SchemaError(f"parameters.{name}: same name as {generated[name]}.")
