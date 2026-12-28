# Copyright (c) 2026 Santiago Hofwimmer
"""
yaml_editor_service.py – Pure-logic helpers for the YAML datasheet editor tab.

No tkinter imports.  The editor tab calls these functions to translate between
the raw YAML dict and the form-variable state, and to create new datasheet
files from a starter template.
"""
from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from chipify.schema import (
    ROLE_CONDITION,
    ROLE_DESIGN,
    SchemaError,
    _parse_range_dsl,
    expand_parameter,
)
from chipify.uikit.widgets.yaml_dumper import FlowDict

_RE_BAD_FILENAME = re.compile(r'[\\/:*?"<>|]+')


# ── Display helpers ───────────────────────────────────────────────────────────

def fmt_bound(v: Any) -> str:
    """Format a measurement bound for an entry field: compact for numbers."""
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f"{v:g}"
    return str(v)


# ── Parameter rows (Sweep Parameters tab) ─────────────────────────────────────

#: Types a parameter row offers. ``Expression`` is not among them: it only
#: shows a stored value no other type can, such as a broken range DSL string,
#: so that loading a datasheet never loses what it says.
PARAM_LIST = "List"
PARAM_STEP = "Step"
PARAM_LINEAR = "Linear"
PARAM_LOG = "Logarithmic"
PARAM_EXPRESSION = "Expression"
PARAM_TYPES = (PARAM_LIST, PARAM_STEP, PARAM_LINEAR, PARAM_LOG)


@dataclass
class ParamForm:
    """One sweep parameter as the editor's row shows it: role, type, field texts.

    Only the fields of ``kind`` matter; the others keep whatever the row's
    hidden fields hold, so switching the type and back restores them.
    """
    role: str = ROLE_CONDITION
    kind: str = PARAM_LIST
    values: list[str] = field(default_factory=list)  # List: one text per value
    start: str = ""   # Step / Linear / Logarithmic: from
    stop: str = ""    # … to
    step: str = ""    # Step
    points: str = ""  # Linear / Logarithmic
    text: str = ""    # Expression: the stored value as text


def fmt_field(value: Any) -> str:
    """A YAML scalar as the text of one editor field.

    Floats use ``repr`` (the shortest text that reads back as the same float),
    not ``%g``: a row whose ``to`` is edited must not round its ``from``.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def parse_field_value(text: str) -> Any:
    """One field's text as a YAML value: int, finite float, bool, else text.

    The user never types quotes: ``tt`` is the text 'tt', ``1e-6`` the number.
    """
    text = text.strip()
    try:
        return int(text)
    except ValueError:
        pass
    try:
        number = float(text)
    except ValueError:
        number = math.nan
    if math.isfinite(number):
        return number
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    return text


def _dsl_form(text: str) -> ParamForm:
    """A range-DSL string as the row type that sweeps the same values."""
    try:
        values = _parse_range_dsl(text)
    except ValueError:
        return ParamForm(kind=PARAM_EXPRESSION, text=text)
    call = ast.parse(text, mode="eval").body
    assert isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    args = [ast.literal_eval(a) for a in call.args]
    if call.func.id == "range":
        if not values:
            return ParamForm(kind=PARAM_EXPRESSION, text=text)
        step = values[1] - values[0] if len(values) > 1 else (args[2] if len(args) > 2 else 1)
        return ParamForm(kind=PARAM_STEP, start=fmt_field(values[0]),
                         stop=fmt_field(values[-1]), step=fmt_field(step))
    if call.func.id == "linspace":
        return ParamForm(kind=PARAM_LINEAR, start=fmt_field(args[0]),
                         stop=fmt_field(args[1]), points=fmt_field(args[2]))
    # logspace takes exponents; the row shows the values they stand for.
    return ParamForm(kind=PARAM_LOG, start=fmt_field(10 ** args[0]),
                     stop=fmt_field(10 ** args[1]), points=fmt_field(args[2]))


def _values_form(body: Any) -> ParamForm:
    """A plain parameter value (list, DSL string or scalar) as a row."""
    if isinstance(body, list):
        return ParamForm(values=[fmt_field(x) for x in body])
    if isinstance(body, str):
        stripped = body.strip()
        if stripped and stripped[0].isalpha() and "(" in stripped:
            return _dsl_form(stripped)
        return ParamForm(values=[body])
    if body is None:
        return ParamForm()
    return ParamForm(values=[fmt_field(body)])


def _yaml_text(value: Any) -> str:
    return yaml.safe_dump(value, default_flow_style=True, width=10_000).strip()


def param_form_from_yaml(raw: Any) -> ParamForm:
    """A ``parameters:`` entry as the row that shows it.

    ``range(…)`` becomes Step (to = its last value), ``linspace`` Linear,
    ``logspace(a, b, n)`` Logarithmic from 10^a to 10^b. A value no type can
    show (a broken DSL string or mapping) becomes Expression with its text.
    """
    if not isinstance(raw, dict):
        return _values_form(raw)
    try:
        _, role = expand_parameter("parameter", raw)
    except SchemaError:
        bad_role = str(raw.get("role") or "").strip().lower()
        return ParamForm(role=ROLE_DESIGN if bad_role == ROLE_DESIGN else ROLE_CONDITION,
                         kind=PARAM_EXPRESSION, text=_yaml_text(raw))
    if "step" in raw:
        form = ParamForm(kind=PARAM_STEP, start=fmt_field(raw["from"]),
                         stop=fmt_field(raw["to"]), step=fmt_field(raw["step"]))
    elif "points" in raw:
        log = str(raw.get("scale") or "lin").strip().lower() == "log"
        form = ParamForm(kind=PARAM_LOG if log else PARAM_LINEAR,
                         start=fmt_field(raw["from"]), stop=fmt_field(raw["to"]),
                         points=fmt_field(raw["points"]))
    else:
        form = _values_form(raw.get("values"))
    form.role = role
    return form


def _with_role(value: Any, role: str) -> Any:
    """*value* written for *role*: a design parameter needs the mapping form."""
    if isinstance(value, dict):
        rest = {k: v for k, v in value.items() if k != "role"}
        return FlowDict({"role": ROLE_DESIGN, **rest} if role == ROLE_DESIGN else rest)
    if role == ROLE_DESIGN:
        return FlowDict({"role": ROLE_DESIGN, "values": value})
    return value


def param_form_to_yaml(form: ParamForm) -> Any:
    """The ``parameters:`` value a row's fields stand for.

    A condition with a List writes a plain list, exactly as before roles
    existed; every other combination writes the inline mapping form.
    """
    if form.kind == PARAM_EXPRESSION:
        text = form.text.strip()
        value: Any = text
        if text.startswith(("{", "[")):
            try:
                value = yaml.safe_load(text)
            except yaml.YAMLError:
                value = text
        return _with_role(value, form.role)
    if form.kind == PARAM_LIST:
        values = [parse_field_value(t) for t in form.values if t.strip()]
        return _with_role(values, form.role)
    spec: dict[str, Any] = {
        "from": parse_field_value(form.start),
        "to": parse_field_value(form.stop),
    }
    if form.kind == PARAM_STEP:
        spec["step"] = parse_field_value(form.step)
    else:
        spec["points"] = parse_field_value(form.points)
        if form.kind == PARAM_LOG:
            spec["scale"] = "log"
    return _with_role(spec, form.role)


# ── New-datasheet helpers ─────────────────────────────────────────────────────

def new_datasheet_template() -> str:
    """Return a commented starter datasheet (see examples/datasheet.yaml)."""
    return (
        "# Chipify datasheet — see examples/datasheet.yaml for the full,\n"
        "# documented template.\n"
        "\n"
        "# Each entry becomes a swept dimension. Values may be a list of\n"
        "# discrete values, a range DSL string (range(N), linspace(a, b, N),\n"
        "# logspace(a, b, N)) or a mapping such as {from: 1, to: 5, step: 1}\n"
        "# (end included) or {from: 1.0e3, to: 1.0e6, points: 4, scale: log}.\n"
        "# role: design marks a design parameter (a device's W or L): the\n"
        "# yield is then reported per combination of the design parameters.\n"
        "parameters:\n"
        "  temp: [27]\n"
        "  seed: range(10)\n"
        "\n"
        "# Each key under tests is the name of an Xschem testbench schematic\n"
        "# in your tb/ folder (without the .sch extension).\n"
        "tests:\n"
        "  tb_example:\n"
        "    my_measurement:\n"
        "      min: 0.0\n"
        "      max: 1.0\n"
        "      typ: 0.5\n"
        "      unit: V        # optional, display-only label\n"
        "\n"
        "# Optional: figures and reports written by `chipify-cli --reports`\n"
        "# (or the GUI's Generate Reports button) into out/reports/<timestamp>/.\n"
        "# Plot types: scatter, histogram, transient, dc, bode, corner_yield,\n"
        "# correlation, tornado, fail_breakdown.\n"
        "# reports:\n"
        "#   formats: [png, svg]   # any ExporterPlugin extension, plus 'latex'\n"
        "#   pdf: true\n"
        "#   plots:\n"
        "#     - {type: scatter, x: my_measurement, y: other, formats: [svg]}\n"
        "#     - {type: histogram, param: my_measurement, group: temp}\n"
    )


def create_datasheet(in_dir: str, name: str, source: str | None = None) -> str:
    """Create ``<in_dir>/<name>.yaml`` from the starter template or a copy.

    With *source* (the path of an existing datasheet) the new file is a
    byte-for-byte copy of it, so a variant of a datasheet (fewer seeds for a
    faster run, other corners) keeps its comments, equations, reports block
    and description instead of being rewritten from the blank template. The
    source is read before anything is written, so a missing source raises
    FileNotFoundError and leaves no empty file behind.

    The name is sanitised (path separators and other illegal filename
    characters become underscores; a ``.yaml``/``.yml`` extension is added if
    missing). Raises ValueError for an empty name and FileExistsError if the
    file already exists. Returns the path written.
    """
    base = _RE_BAD_FILENAME.sub("_", (name or "").strip()).strip("._ ")
    if not base:
        raise ValueError("Datasheet name must not be empty.")
    if not base.lower().endswith((".yaml", ".yml")):
        base += ".yaml"

    in_dir = Path(in_dir)
    in_dir.mkdir(parents=True, exist_ok=True)
    path = in_dir / base
    if path.exists():
        raise FileExistsError(f"{base} already exists in {in_dir}.")
    if source is not None:
        path.write_bytes(Path(source).read_bytes())
    else:
        path.write_text(new_datasheet_template(), encoding="utf-8")
    return str(path)


# ── YAML structural helpers ───────────────────────────────────────────────────

def get_params_dict(yaml_data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """
    Extract the parameters sub-dict from a raw YAML data dict.

    Returns ``(key_used, params_dict)`` — both may be empty if no recognised
    parameter key is found.
    """
    if not isinstance(yaml_data, dict):
        return "params", {}
    for key in ("params", "parameters", "sweep"):
        if key in yaml_data:
            val = yaml_data[key]
            if isinstance(val, dict):
                return key, val
    return "params", {}


def get_tests_dict(yaml_data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """
    Extract the tests sub-dict from a raw YAML data dict.

    Normalises the legacy ``values:`` sub-block into flat measurement dicts.
    Returns ``(key_used, tests_dict)``.
    """
    if not isinstance(yaml_data, dict):
        return "tests", {}
    for key in ("tests", "testbenches", "measurements"):
        if key in yaml_data:
            val = yaml_data[key]
            if isinstance(val, dict):
                # Normalise legacy ``values:`` sub-key
                for tb_name, tb_data in val.items():
                    if isinstance(tb_data, dict) and "values" in tb_data:
                        v = tb_data.pop("values")
                        if isinstance(v, dict):
                            tb_data.update(v)
                return key, val
    return "tests", {}


def get_reports_dict(yaml_data: dict[str, Any]) -> dict[str, Any]:
    """The datasheet's raw ``reports:`` mapping ({} when absent)."""
    block = yaml_data.get("reports")
    return block if isinstance(block, dict) else {}


def reports_to_config(yaml_data: dict[str, Any]) -> Any:
    """Validate the ``reports:`` mapping into a :class:`ReportsConfig`.

    Goes through the same ``schema`` validator the datasheet loader uses, so
    the dialog and a CLI run can never disagree about what a block means.
    """
    from chipify.schema import _validate_reports
    return _validate_reports({"reports": get_reports_dict(yaml_data)})


def config_to_reports(config: Any) -> dict[str, Any] | None:
    """Render a :class:`ReportsConfig` back to a YAML-ready mapping.

    ``None`` when the config asks for nothing, which
    ``editor_tab.set_document_key`` treats as "remove the key" — so clearing
    the dialog removes the block rather than leaving an empty husk.
    """
    if not config:
        return None
    block: dict[str, Any] = {}
    if config.formats:
        block["formats"] = list(config.formats)
    if config.pdf:
        block["pdf"] = True
    if config.markdown:
        block["markdown"] = True
    if config.plots_per_page != 1:
        block["plots_per_page"] = config.plots_per_page
    plots: list[dict[str, Any]] = []
    for spec in config.plots:
        entry: dict[str, Any] = {"type": spec.type}
        if spec.name:
            entry["name"] = spec.name
        entry.update(spec.options)
        if spec.formats:
            entry["formats"] = list(spec.formats)
        plots.append(entry)
    if plots:
        block["plots"] = plots
    return block or None


def description_text(yaml_data: dict[str, Any]) -> str:
    """The datasheet's ``description:`` as the one line the editor shows."""
    return " ".join(str(yaml_data.get("description") or "").split())


def set_description(yaml_data: dict[str, Any], text: str) -> dict[str, Any]:
    """Apply the editor's description field to *yaml_data*; returns the dict.

    Leaves the document alone when *text* says what it already says: a block
    scalar shows as one line in the field, and writing that line back would
    mark an unchanged datasheet as edited (and drop its comments on save).
    Empty text removes the key; a new key goes first, above ``params:``.
    """
    text = " ".join(text.split())
    if text == description_text(yaml_data):
        return yaml_data
    if not text:
        yaml_data.pop("description", None)
        return yaml_data
    if "description" in yaml_data:
        yaml_data["description"] = text
        return yaml_data
    return {"description": text, **yaml_data}


def _set_bound(v_data: dict[str, Any], primary: str, alias: str, raw: str) -> None:
    """Update one min/max bound on a measurement spec dict.

    Writes to whichever key the spec already uses (``min`` or the legacy
    ``vmin`` alias); an empty form field removes the bound. All other keys
    on the spec (``typ`` etc.) are left untouched.
    """
    target = alias if (alias in v_data and primary not in v_data) else primary
    if raw and raw.lower() != "none":
        try:
            v_data[target] = float(raw)
        except ValueError:
            v_data[target] = raw
    else:
        v_data.pop(primary, None)
        v_data.pop(alias, None)


def sync_form_to_yaml(
    yaml_data: dict[str, Any],
    param_key: str,
    test_key: str,
    param_vars: list[dict[str, Any]],
    test_vars: list[dict[str, Any]],
    QuotedString: type,
) -> dict[str, Any]:
    """
    Write the form-variable state back into *yaml_data*.

    The tests section is merged, not rebuilt: keys the form does not edit
    (``measure:`` blocks, ``typ:`` values, anything user-defined) are
    preserved. Only the keys the form actually owns — testbench names,
    min/max bounds, and the ``*_signals`` lists — are rewritten.

    Parameters
    ----------
    yaml_data:
        The mutable YAML dict to update in-place.
    param_key, test_key:
        The YAML keys under which parameters / tests live.
    param_vars:
        List of ``{"key": var, "value": var}`` dicts, where ``value.get()``
        returns the parameter's YAML value (a row hands back the value it
        was loaded with until its fields change).
    test_vars:
        List of ``{"tb_name": var, "values": [...], "signal_rows": [...]}``
        dicts, in the same order as the testbench entries of *yaml_data*
        (the editor builds them that way). Each ``values`` entry may carry
        ``orig_name`` so renames can be tracked back to the original spec
        dict, and an ``alias`` var. Each signal row is ``{"kind": var,
        "signal": var, "alias": var}``, ``kind`` returning a ``*_signals`` key.
    QuotedString:
        The QuotedString subclass from yaml_dumper (passed to avoid circular imports).

    Returns
    -------
    dict
        The updated *yaml_data*.
    """
    if not isinstance(yaml_data, dict):
        yaml_data = {}

    # ── Parameters ────────────────────────────────────────────────────────────
    yaml_data[param_key] = {}
    for p_dict in param_vars:
        k = p_dict["key"].get().strip()
        if k:
            yaml_data[param_key][k] = p_dict["value"].get()

    # ── Tests (merge: preserve keys the form does not edit) ───────────────────
    old_tests_raw = yaml_data.get(test_key)
    old_tests: dict[str, Any] = (
        dict(old_tests_raw) if isinstance(old_tests_raw, dict) else {}
    )
    old_tb_keys = list(old_tests.keys())

    yaml_data[test_key] = {}
    for t_idx, t_dict in enumerate(test_vars):
        tb_name = t_dict["tb_name"].get().strip()
        if not tb_name:
            continue

        # Form rows are built in the dict's order, so index alignment maps a
        # (possibly renamed) form entry back to its original content — this
        # is what keeps measure:/typ:/custom keys alive across a save.
        orig_content = (
            old_tests.get(old_tb_keys[t_idx]) if t_idx < len(old_tb_keys) else None
        )
        tb_content: dict[str, Any] = (
            dict(orig_content) if isinstance(orig_content, dict) else {}
        )

        # Captured signals: one form row per signal, each with its analysis
        # (a ``SCHEMA_KEY_TO_CLASS`` key), grouped back into the per-analysis
        # lists in row order. An entry is the testbench's signal, or
        # ``{signal, alias}`` when chipify should call it something else. An
        # analysis without rows loses its key.
        signal_rows = t_dict.get("signal_rows")
        if signal_rows is not None:
            from chipify.analyses import SCHEMA_KEY_TO_CLASS
            grouped: dict[str, list[Any]] = {key: [] for key in SCHEMA_KEY_TO_CLASS}
            for row in signal_rows:
                signal = row["signal"].get().strip()
                kind = row["kind"].get()
                if not signal or kind not in grouped:
                    continue
                alias = row["alias"].get().strip() if "alias" in row else ""
                grouped[kind].append(
                    {"signal": signal, "alias": alias}
                    if alias and alias != signal else signal)
            for yaml_key, entries in grouped.items():
                if entries:
                    tb_content[yaml_key] = entries
                else:
                    tb_content.pop(yaml_key, None)

        # Per-testbench simulator engine. An empty value means "use the global
        # default" — remove the key so the datasheet stays clean.
        engine_var = t_dict.get("engine")
        if engine_var is not None:
            engine = engine_var.get().strip().lower()
            if engine:
                tb_content["engine"] = engine
            else:
                tb_content.pop("engine", None)

        # Per-testbench netlist source ("xschem"|"netlist"). "xschem" is the
        # default — omit the key to keep the datasheet clean.
        source_var = t_dict.get("source")
        if source_var is not None:
            source = source_var.get().strip().lower()
            if source and source != "xschem":
                tb_content["source"] = source
            else:
                tb_content.pop("source", None)

        for v_dict in t_dict["values"]:
            name = v_dict["name"].get().strip()
            orig_name = str(v_dict.get("orig_name", "") or "")
            orig_spec = tb_content.get(orig_name) if orig_name else None
            renamed = bool(orig_name) and name != orig_name
            if (renamed or not name) and orig_name in tb_content:
                del tb_content[orig_name]
            if not name:
                continue
            v_data: dict[str, Any] = (
                dict(orig_spec) if isinstance(orig_spec, dict) else {}
            )
            _set_bound(v_data, "min", "vmin", v_dict["vmin"].get().strip())
            _set_bound(v_data, "max", "vmax", v_dict["vmax"].get().strip())
            if "vtyp" in v_dict:  # older form states may not carry a typ field
                _set_bound(v_data, "typ", "vtyp", v_dict["vtyp"].get().strip())
            if "unit" in v_dict:  # optional engineering unit, quoted for safety
                unit_raw = v_dict["unit"].get().strip()
                if unit_raw:
                    v_data["unit"] = QuotedString(unit_raw)
                else:
                    v_data.pop("unit", None)
                    v_data.pop("units", None)
            if "alias" in v_dict:  # chipify's name for the testbench's result
                alias = v_dict["alias"].get().strip()
                if alias and alias != name:
                    v_data["alias"] = alias
                else:
                    v_data.pop("alias", None)
            tb_content[name] = v_data

        yaml_data[test_key][tb_name] = tb_content

    return yaml_data
