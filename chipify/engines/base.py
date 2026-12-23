# Copyright (c) 2026 Santiago Hofwimmer
"""
base.py – Abstract simulator-engine contract for Chipify.

An *engine* wraps one external circuit simulator (ngspice, VACASK, …). The
sweep orchestrator (:mod:`chipify.simulator`) never talks to a simulator
binary directly — it only calls the methods below, so adding support for a
new simulator means implementing this one class (see PLUGINS.md, section
"Simulator engine plugin", and :mod:`chipify.engines` for registration).

Contract
--------
``name``
    Registry key. This is the value users write in a datasheet's per-test
    ``engine:`` field and in the ``simulator_engine`` setting.
``netlist_ext``
    Extension of the netlist templates this engine produces/consumes
    (``.spice`` for ngspice, ``.sim`` for VACASK). Drives template
    persistence and ``--templates-dir`` re-run file naming.
``generate_test_template(test)``
    Produce the Jinja2-ready netlist template for one testbench (typically
    by driving xschem, see :func:`chipify.engines.xschem.run_xschem`). Runs
    once per testbench in the main process, before the sweep starts.
``run(netlist, timeout_sec, test, analysis_tab_paths)``
    Execute one rendered netlist. Runs inside a worker process; must be
    self-contained (no GUI, no shared state) and return
    ``(output_line, error_message)`` — exactly one of the two is set.
``stage_extra_files()``
    Optional hook: mirror engine-specific support files (e.g. OSDI compact
    models) into FAST_TMP before the sweep.
``resolve_netlist_paths(netlist, test)``
    Provided helper: rewrite relative ``.include``/``.lib``/``include`` paths
    in a freshly-read deck to absolute, anchored on the testbench's own
    directory (see :mod:`chipify.engines.netlist_paths`).
``run_log_tail(n_lines)``
    Optional: tail of the most recent ``run()``'s simulator log, used to
    attach a diagnostic to analysis-capture failures.
``capture_error(kind)``
    Optional: why the most recent ``run()`` wrote no tab file for analysis
    *kind* (for example a declared signal missing from the output). Takes
    precedence over the log tail in the capture-failure note.
"""
from __future__ import annotations

import os
import shutil
import signal
from abc import ABC, abstractmethod

#: Windows, where ngspice ships as a GUI program plus a console build.
_WINDOWS = os.name == "nt"


def console_ngspice() -> str | None:
    """The console ngspice program, or None when only a GUI build is installed.

    On Windows ``ngspice.exe`` is a GUI program that opens a window for every
    invocation, even ``--version``; the distribution ships the console build
    ``ngspice_con.exe`` next to it. Elsewhere ``ngspice`` is the console one.
    """
    if not _WINDOWS:
        return "ngspice"
    return "ngspice_con" if shutil.which("ngspice_con") else None


def extract_error_line(log_text: str, *, fallback: bool = True) -> str:
    """Pull the most relevant single line from a simulator log (best-effort).

    Prefers the first line mentioning an error / missing vector; otherwise the
    last non-empty line, or '' when *fallback* is False. Whitespace-collapsed
    and length-capped so it fits in a one-line result-row note / CSV cell.
    """
    lines = [ln.strip() for ln in log_text.splitlines() if ln.strip()]
    if not lines:
        return ""
    markers = ("error", "not available", "fatal", "can't", "cannot", "no such")
    pick = next((ln for ln in lines if any(m in ln.lower() for m in markers)), "")
    if not pick:
        if not fallback:
            return ""
        pick = lines[-1]
    return " ".join(pick.split())[:200]


def describe_exit_code(code: int | None) -> str:
    """How a process ended, for an error message: exit code or killing signal.

    A process killed by a signal has a negative return code. SIGKILL is what
    the Linux out-of-memory killer sends, so it is named as the likely cause:
    an OOM-killed simulation used to read as its last progress line.
    """
    if code is None:
        return "exited"
    if code >= 0:
        return f"exited with code {code}"
    try:
        name = signal.Signals(-code).name
    except ValueError:
        return f"was killed by signal {-code}"
    if name == "SIGKILL":
        return "was killed by SIGKILL (out of memory?)"
    return f"was killed by {name}"


class BaseSimulator(ABC):
    """Abstract simulator engine interface for extensible backend support."""

    #: Registry key — the ``engine:`` value in datasheets and the
    #: ``simulator_engine`` setting. Must be unique, lowercase, non-empty.
    name: str = "base"

    #: Extension of the netlist templates this engine works with.
    netlist_ext: str = ".spice"

    #: Chipify engine-plugin API version (see plugin_loader versioning).
    api_version: str = "1"

    @abstractmethod
    def generate_test_template(self, test) -> str:
        """Return a rendered-ready Jinja2 netlist template string for *test*."""
        raise NotImplementedError

    @abstractmethod
    def run(self, netlist: str, timeout_sec: float = 10, test=None,
            analysis_tab_paths: dict | None = None):
        """Execute one netlist and return (output_line, error_message).

        netlist             – the fully rendered netlist text.
        timeout_sec         – wall-clock limit for the simulator process.
        test                – the Test object for the current testbench (optional;
                              used by VacaskSimulator to evaluate measure
                              expressions and to know which analyses to extract).
        analysis_tab_paths  – ``{Analysis.kind: tab_path}`` mapping where the
                              engine should write per-analysis waveform data.
                              ngspice ignores this (paths are baked into the
                              rendered netlist via Jinja2); VacaskSimulator
                              uses it to dump signals from the .raw file.
        """
        raise NotImplementedError

    def resolve_netlist_paths(self, netlist: str, test=None) -> str:
        """Absolutize relative include paths in a freshly-read deck.

        Call this from ``generate_test_template`` on the raw netlist text,
        before adding any engine-managed lines. Chipify never simulates a
        netlist where it was authored — the deck is re-written into the scratch
        dir — so an unrewritten relative path resolves against that scratch dir
        and fails. Paths are resolved against the testbench's own directory;
        bare filenames are left alone (they come from the ``work/`` staging).

        Raises ``NetlistPathError`` naming every path that does not exist next
        to the testbench; the orchestrator records that on
        ``test.template_error`` so only this testbench fails. Override to a
        no-op if your simulator has its own include-search mechanism.
        """
        # Imported lazily: chipify.engines must stay importable without pulling
        # in settings, which creates the project folders at import time.
        from chipify.engines.netlist_paths import (
            absolutize_netlist_includes,
            testbench_dir,
        )
        return absolutize_netlist_includes(
            netlist, testbench_dir(test),
            label=str(getattr(test, "tb_path", "") or ""),
        )

    def complete_deck(self, deck: str, signals: list[str]) -> str:
        """Optional hook: make the rendered *deck* record *signals*.

        *signals* are the testbench's names of every captured signal. Called on
        the deck of each case right before ``run()`` (and for a netlist export),
        because only the rendered deck shows which commands are live: a
        testbench may keep a second control block inside ``{% if False %}``.
        """
        return deck

    def stage_extra_files(self) -> None:
        """Optional hook: stage engine-specific files into FAST_TMP before a
        sweep (called once per engine by ``stage_files_to_ram``)."""

    def run_log_tail(self, n_lines: int = 25) -> str:
        """Tail of the most recent ``run()``'s simulator log ('' if unknown).

        Used by the orchestrator to attach the engine's own error output to
        analysis-capture failure notes on the result row.
        """
        return ""

    def capture_error(self, kind: str) -> str:
        """Why the most recent ``run()`` wrote no tab for analysis *kind*.

        '' when the engine knows no specific reason; the orchestrator then
        records a generic note plus the line it finds in ``run_log_tail``.
        """
        return ""

    @staticmethod
    def extract_error(log_text: str) -> str:
        """Most relevant single line of *log_text* (override for engines with
        distinctive log formats)."""
        return extract_error_line(log_text)
