# Copyright (c) 2026 Santiago Hofwimmer
"""
yaml_dumper.py – Custom YAML dumper for the datasheet editor.

``ChipifyDumper`` extends ``yaml.Dumper`` with three representers:

* Lists are serialised in flow-style (inline) so that ``[1, 2, 3]`` is
  written on a single line rather than as a block sequence.
* ``QuotedString`` instances are written with single-quote scalar style so
  that string values like ``'typical'`` survive a YAML round-trip.
* ``FlowDict`` instances (a sweep parameter's mapping form) are written as an
  inline mapping, in insertion order.

The representers are registered on this dumper class only — registering on
the global ``yaml.Dumper``/``SafeDumper`` would silently change the output of
every other ``yaml.dump()`` call in the process (project_config.save, plugins,
third-party code). Pass ``Dumper=ChipifyDumper`` at the call site:

    yaml.dump(data, Dumper=yaml_dumper.ChipifyDumper, ...)
"""
from __future__ import annotations

from typing import Any

import yaml


class QuotedString(str):
    """Marker subclass: YAML-dumps with single-quote style."""


class FlowDict(dict[str, Any]):
    """Marker subclass: YAML-dumps as an inline mapping.

    Used for a sweep parameter's mapping form, so that
    ``W: {role: design, from: 1.0e-06, to: 5.0e-06, step: 1.0e-06}`` stays on
    one line like the list form does. ``ChipifyDumper`` is a ``yaml.Dumper``,
    which would tag an unregistered dict subclass as a Python object.
    """


class ChipifyDumper(yaml.Dumper):
    """yaml.Dumper with chipify's datasheet-editor formatting conventions."""


def represent_list_inline(dumper: yaml.Dumper, data: list[Any]) -> yaml.SequenceNode:
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)


def represent_quoted_str(dumper: yaml.Dumper, data: QuotedString) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="'")


def represent_flow_dict(dumper: yaml.Dumper, data: FlowDict) -> yaml.MappingNode:
    # Passing items() keeps insertion order (role first, then from/to/step):
    # represent_mapping only sorts a mapping it receives as such.
    return dumper.represent_mapping("tag:yaml.org,2002:map", data.items(), flow_style=True)


def register() -> None:
    """Register the custom representers on ChipifyDumper (idempotent)."""
    ChipifyDumper.add_representer(list, represent_list_inline)
    ChipifyDumper.add_representer(QuotedString, represent_quoted_str)
    ChipifyDumper.add_representer(FlowDict, represent_flow_dict)
