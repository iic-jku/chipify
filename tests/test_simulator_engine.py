# Copyright (c) 2026 Santiago Hofwimmer
"""Tests for chipify.simulator case-evaluation and raw-file parsing.

Covers:
- _simulate_single_case_with_engine: measure: expressions on the MY_DATA
  path (works for ngspice now, not just VACASK), and the INVALID_OUTPUT
  count-mismatch guard.
- _parse_ascii_raw: indexed ASCII Values sections (the standard SPICE
  layout) and complex AC values.
- _staged_copy_is_stale: re-staging of edited model files.
"""
from __future__ import annotations

import math
import os

import pytest

simulator = pytest.importorskip("chipify.simulator")

# Alias: pytest must not try to collect chipify's Test domain class.
from chipify.util import Test as TbTest, Value  # noqa: E402


class _FakeEngine(simulator.BaseSimulator):
    """Engine stub returning a canned MY_DATA line (no subprocess)."""

    name = "fake"

    def __init__(self, output_line: str) -> None:
        self._output = output_line

    def generate_test_template(self, test) -> str:
        return ""

    def run(self, netlist, timeout_sec=10, test=None, analysis_tab_paths=None):
        return self._output, None


def _make_test(tb: str, value_names: list[str], measure: dict | None = None) -> TbTest:
    t = TbTest(tb, [Value(n, None, None, None) for n in value_names])
    t.template_str = "fake netlist"
    t.measure = measure or {}
    return t


# ── measure: expressions on the MY_DATA path ─────────────────────────────────

def test_measure_expressions_evaluated_from_scalars() -> None:
    test = _make_test("tb_gain", ["gain", "bandwidth"],
                      measure={"gbw": "gain * bandwidth"})
    engine = _FakeEngine("MY_DATA: 60.0 1e7")
    sample = simulator._simulate_single_case_with_engine(
        {"temp": 27}, [test], engine,
    )
    assert sample["gain"] == pytest.approx(60.0)
    assert sample["gbw"] == pytest.approx(6e8)
    assert sample["sim_error"] == "None"


def test_measure_can_reference_numeric_params() -> None:
    test = _make_test("tb_x", ["vout"], measure={"vratio": "vout / vdd"})
    engine = _FakeEngine("MY_DATA: 0.9")
    sample = simulator._simulate_single_case_with_engine(
        {"vdd": 1.8}, [test], engine,
    )
    assert sample["vratio"] == pytest.approx(0.5)


def test_measure_failure_records_nan_and_note() -> None:
    test = _make_test("tb_x", ["gain"], measure={"bad": "nonexistent + 1"})
    engine = _FakeEngine("MY_DATA: 42")
    sample = simulator._simulate_single_case_with_engine({}, [test], engine)
    assert math.isnan(sample["bad"])
    assert "bad" in sample["tb_x__measure_error"]
    # A broken derived measure must not fail the run itself.
    assert sample["sim_error"] == "None"


# ── INVALID_OUTPUT on value-count mismatch ────────────────────────────────────

def test_fewer_my_data_values_than_declared_is_an_error() -> None:
    test = _make_test("tb_x", ["gain", "bandwidth", "pm"])
    engine = _FakeEngine("MY_DATA: 60.0")
    sample = simulator._simulate_single_case_with_engine({}, [test], engine)
    assert "INVALID_OUTPUT" in sample["sim_error"]
    assert sample["tb_x_overall_pass"] is False
    assert math.isnan(sample["bandwidth"])
    assert sample["bandwidth_pass"] is False
    assert math.isnan(sample["pm"])


def test_exact_my_data_count_is_clean() -> None:
    test = _make_test("tb_x", ["a", "b"])
    engine = _FakeEngine("MY_DATA: 1 2")
    sample = simulator._simulate_single_case_with_engine({}, [test], engine)
    assert sample["sim_error"] == "None"
    assert sample["tb_x_overall_pass"] is True


# ── Per-testbench engine selection ────────────────────────────────────────────

def test_resolve_engine_name_precedence() -> None:
    t = _make_test("tb", ["x"])
    cfg_ng = {"simulator_engine": "ngspice"}
    # 1) per-testbench engine wins over everything
    t.engine = "vacask"
    assert simulator.resolve_engine_name(t, override="ngspice", cfg=cfg_ng) == "vacask"
    # 2) else the CLI override
    t.engine = None
    assert simulator.resolve_engine_name(t, override="vacask", cfg=cfg_ng) == "vacask"
    # 3) else the global setting
    assert simulator.resolve_engine_name(t, override=None, cfg={"simulator_engine": "vacask"}) == "vacask"
    # 4) else ngspice
    assert simulator.resolve_engine_name(t, override=None, cfg={}) == "ngspice"


def test_mixed_engines_select_per_testbench() -> None:
    ta = _make_test("tb_a", ["a"]); ta.engine = "ngspice"
    tb = _make_test("tb_b", ["b"]); tb.engine = "vacask"
    engines = {"ngspice": _FakeEngine("MY_DATA: 1"),
               "vacask": _FakeEngine("MY_DATA: 2")}
    used: dict[str, str] = {}

    def engine_for(test):
        used[test.tb_path] = test.engine
        return engines[test.engine]

    sample = simulator._simulate_single_case({}, [ta, tb], engine_for)
    assert used == {"tb_a": "ngspice", "tb_b": "vacask"}
    assert sample["a"] == pytest.approx(1.0)
    assert sample["b"] == pytest.approx(2.0)
    assert sample["sim_error"] == "None"


def test_unavailable_engine_fails_only_that_testbench() -> None:
    ok = _make_test("tb_ok", ["g"]); ok.engine = "ngspice"
    bad = _make_test("tb_bad", ["h"]); bad.engine = "vacask"

    def engine_for(test):
        if test.engine == "vacask":
            raise RuntimeError("PyOPUS not installed")
        return _FakeEngine("MY_DATA: 5")

    sample = simulator._simulate_single_case({}, [ok, bad], engine_for)
    assert sample["g"] == pytest.approx(5.0)
    assert sample["tb_ok_overall_pass"] is True
    assert math.isnan(sample["h"])
    assert sample["tb_bad_overall_pass"] is False
    assert "engine unavailable" in sample["sim_error"]


def test_template_error_fails_only_that_testbench() -> None:
    ok = _make_test("tb_ok", ["g"])
    bad = _make_test("tb_bad", ["h"])
    bad.template_error = "tb_bad: [vacask] netlist generation failed: boom"

    sample = simulator._simulate_single_case(
        {}, [ok, bad], lambda _t: _FakeEngine("MY_DATA: 7"),
    )
    assert sample["g"] == pytest.approx(7.0)
    assert math.isnan(sample["h"])
    assert "netlist generation failed" in sample["sim_error"]


def test_generate_templates_uses_per_test_extension(tmp_path) -> None:
    from chipify.util import Stimuli
    ng = _make_test("tb_ng", ["a"]); ng.engine = "ngspice"
    vc = _make_test("tb_vc", ["b"]); vc.engine = "vacask"
    stim = Stimuli()
    stim.tests = [ng, vc]
    # Pre-rendered templates: ngspice reads .spice, vacask reads .sim.
    (tmp_path / "tb_ng.spice").write_text("NG", encoding="utf-8")
    (tmp_path / "tb_vc.sim").write_text("VC", encoding="utf-8")
    simulator.generate_templates(stim, templates_dir=str(tmp_path))
    assert ng.template_str == "NG" and ng.template_error is None
    assert vc.template_str == "VC" and vc.template_error is None


def test_generate_templates_missing_file_isolates_failure(tmp_path) -> None:
    from chipify.util import Stimuli
    ok = _make_test("tb_ok", ["a"]); ok.engine = "ngspice"
    miss = _make_test("tb_miss", ["b"]); miss.engine = "ngspice"
    (tmp_path / "tb_ok.spice").write_text("OK", encoding="utf-8")
    stim = Stimuli()
    stim.tests = [ok, miss]
    simulator.generate_templates(stim, templates_dir=str(tmp_path))
    assert ok.template_str == "OK" and ok.template_error is None
    assert miss.template_str == ""
    assert "netlist generation failed" in (miss.template_error or "")


# ── Direct netlist import (per-testbench `source: netlist`) ──────────────────

def _use_tb_dir(monkeypatch, tmp_path) -> None:
    from chipify import settings
    monkeypatch.setattr(settings, "TB_DIR", str(tmp_path))


def _no_xschem(monkeypatch, module) -> None:
    def _boom(*_a, **_k):
        raise AssertionError("run_xschem must not run for an imported netlist")
    monkeypatch.setattr(module, "run_xschem", _boom)


def test_ngspice_import_netlist_skips_xschem_and_injects_capture(
    monkeypatch, tmp_path,
) -> None:
    from chipify.engines import ngspice as ng_mod
    _use_tb_dir(monkeypatch, tmp_path)
    _no_xschem(monkeypatch, ng_mod)

    # source="netlist" loads tb/<tb_path>.spice by convention.
    (tmp_path / "amp.spice").write_text(
        "V1 vdd 0 {{ vdd }}\n.control\ntran 1n 100n\n.endc\n", encoding="utf-8",
    )
    test = _make_test("amp", ["gain", "bw"])
    test.netlist_source = "netlist"

    out = ng_mod.NgspiceSimulator().generate_test_template(test)
    # Managed capture is injected exactly as for xschem output …
    assert "echo MY_DATA:$&gain $&bw" in out
    assert "set num_threads=1" in out
    # … while the imported deck's Jinja placeholder survives for the sweep.
    assert "{{ vdd }}" in out


def test_vacask_import_netlist_read_verbatim(monkeypatch, tmp_path) -> None:
    vc_mod = pytest.importorskip("chipify.engines.vacask")
    _use_tb_dir(monkeypatch, tmp_path)
    _no_xschem(monkeypatch, vc_mod)

    content = "* vacask deck\nsave all\ntran 1n 100n\n"
    (tmp_path / "amp.sim").write_text(content, encoding="utf-8")
    test = _make_test("amp", ["gain"])
    test.netlist_source = "netlist"

    out = vc_mod.VacaskSimulator().generate_test_template(test)
    assert out == content


def test_generate_templates_missing_import_isolates_failure(
    monkeypatch, tmp_path,
) -> None:
    from chipify.util import Stimuli
    from chipify.engines import ngspice as ng_mod
    _use_tb_dir(monkeypatch, tmp_path)
    _no_xschem(monkeypatch, ng_mod)

    (tmp_path / "tb_ok.spice").write_text(
        "* ok\n.control\ntran 1n 1u\n.endc\n", encoding="utf-8",
    )
    ok = _make_test("tb_ok", ["a"]); ok.engine = "ngspice"
    ok.netlist_source = "netlist"
    miss = _make_test("tb_miss", ["b"]); miss.engine = "ngspice"
    miss.netlist_source = "netlist"   # tb_miss.spice is absent
    stim = Stimuli()
    stim.tests = [ok, miss]

    simulator.generate_templates(stim)
    assert "echo MY_DATA:$&a" in ok.template_str and ok.template_error is None
    assert miss.template_str == ""
    assert "netlist generation failed" in (miss.template_error or "")


def test_rendered_netlist_keeps_its_final_newline() -> None:
    """Jinja2 dropped a template's last newline, so a native VACASK deck
    ending in `endc` and one newline failed with a syntax error at EOF."""
    seen = []

    class _Recording(_FakeEngine):
        def run(self, netlist, timeout_sec=10, test=None, analysis_tab_paths=None):
            seen.append(netlist)
            return self._output, None

    test = _make_test("tb_x", ["v"])
    test.template_str = "analysis op1 op vdd={{ vdd }}\nendc\n"
    simulator._simulate_single_case_with_engine({"vdd": 1.8}, [test], _Recording("MY_DATA: 1"))
    assert seen == ["analysis op1 op vdd=1.8\nendc\n"]


def test_template_render_error_fails_only_that_testbench() -> None:
    """A StrictUndefined render error (e.g. param-name typo in the testbench)
    must fail that testbench's row — not blow up the whole worker batch."""
    ok = _make_test("tb_ok", ["g"])
    bad = _make_test("tb_bad", ["h"])
    bad.template_str = "{{ undefined_variable }}"

    sample = simulator._simulate_single_case(
        {}, [ok, bad], lambda _t: _FakeEngine("MY_DATA: 7"),
    )
    assert sample["g"] == pytest.approx(7.0)
    assert math.isnan(sample["h"])
    assert "TEMPLATE_RENDER_ERROR" in sample["sim_error"]


def test_engine_exception_fails_only_that_testbench() -> None:
    """A plugin engine that raises from run() is contained per-testbench."""

    class _Boom(simulator.BaseSimulator):
        name = "boom"

        def generate_test_template(self, test) -> str:
            return ""

        def run(self, netlist, timeout_sec=10, test=None, analysis_tab_paths=None):
            raise RuntimeError("kaput")

    ok = _make_test("tb_ok", ["g"])
    bad = _make_test("tb_bad", ["h"])
    by_tb = {"tb_ok": _FakeEngine("MY_DATA: 7"), "tb_bad": _Boom()}

    sample = simulator._simulate_single_case(
        {}, [ok, bad], lambda t: by_tb[t.tb_path],
    )
    assert sample["g"] == pytest.approx(7.0)
    assert math.isnan(sample["h"])
    assert "ENGINE_ERROR" in sample["sim_error"]
    assert "kaput" in sample["sim_error"]


def test_unparsable_my_data_token_records_nan() -> None:
    """A non-numeric MY_DATA token is failed data, not a silently absent column."""
    test = _make_test("tb_x", ["gain", "bw"])
    engine = _FakeEngine("MY_DATA: abc 2.0")
    sample = simulator._simulate_single_case_with_engine({}, [test], engine)
    assert math.isnan(sample["gain"])
    assert sample["gain_pass"] is False
    assert sample["bw"] == pytest.approx(2.0)
    assert "INVALID_OUTPUT" in sample["sim_error"]
    assert sample["tb_x_overall_pass"] is False


# ── Analysis-capture failures are testbench errors ───────────────────────────

class _TabEngine(_FakeEngine):
    """Engine stub that also writes the requested transient tab."""

    def run(self, netlist, timeout_sec=10, test=None, analysis_tab_paths=None):
        with open(analysis_tab_paths["transient"], "w", encoding="utf-8") as fh:
            fh.write("0.0 1.0\n1.0 2.0\n")
        return self._output, None


def _case_with_transient(monkeypatch, tmp_path, test, engine):
    from chipify import settings
    from chipify.analyses import TransientAnalysis
    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    test.analyses = [TransientAnalysis(["v(out)"])]
    return simulator._simulate_single_case(
        {}, [test], lambda _t: engine, run_id="000000",
        analysis_dirs={"transient": str(tmp_path / "tran")},
    )


def test_capture_failure_fails_the_testbench_row(monkeypatch, tmp_path) -> None:
    """A declared waveform that never arrived used to be a diagnostic note only:
    sim_error stayed 'None' and the row passed with its curve missing."""
    from chipify import data_loader as dl
    import pandas as pd
    test = _make_test("tb_x", ["gain"])
    sample = _case_with_transient(monkeypatch, tmp_path, test,
                                  _FakeEngine("MY_DATA: 60.0"))

    assert "CAPTURE_ERROR" in sample["tb_x__error"]
    assert "transient produced no data" in sample["sim_error"]
    assert sample["tb_x_overall_pass"] is False
    assert sample["gain"] == pytest.approx(60.0)   # the value itself is kept
    df = dl.prepare_results(pd.DataFrame([sample]))
    assert not df["global_pass"].iloc[0]
    assert dl.result_summary(df).crashes == 1


def test_capture_failure_fails_a_waveform_only_testbench(monkeypatch, tmp_path) -> None:
    test = _make_test("tb_w", [])
    sample = _case_with_transient(monkeypatch, tmp_path, test, _FakeEngine(""))
    assert "CAPTURE_ERROR" in sample["tb_w__error"]
    assert sample["tb_w_overall_pass"] is False


def test_captured_waveform_leaves_the_row_clean(monkeypatch, tmp_path) -> None:
    test = _make_test("tb_x", ["gain"])
    sample = _case_with_transient(monkeypatch, tmp_path, test,
                                  _TabEngine("MY_DATA: 60.0"))
    assert sample["sim_error"] == "None"
    assert sample["tb_x_overall_pass"] is True
    assert (tmp_path / "tran" / "run_000000__tb_x.csv").exists()


# ── The simulator's own reason reaches the result row ────────────────────────

class _LoggingEngine(_FakeEngine):
    """Returns a canned MY_DATA line and a canned run log."""

    def __init__(self, output_line: str, log_text: str) -> None:
        super().__init__(output_line)
        self._log = log_text

    def run_log_tail(self, n_lines: int = 25) -> str:
        return self._log


_NO_PDK_LOG = (
    "Note: No compatibility mode selected!\n"
    "Error: &a_v: no such variable.\n"
    "Circuit: tb\n"
    "MY_DATA:\n"
    "ngspice-47 done\n"
)


@pytest.mark.parametrize("output", ["MY_DATA:", ""])
def test_missing_values_carry_the_simulator_error_line(output) -> None:
    """A broken simulation (e.g. no PDK setup) read as a bare
    INVALID_OUTPUT(... got 0) or NO_MY_DATA_FOUND."""
    test = _make_test("tb_x", ["a_v"])
    sample = simulator._simulate_single_case_with_engine(
        {}, [test], _LoggingEngine(output, _NO_PDK_LOG))
    assert "fake: Error: &a_v: no such variable." in sample["sim_error"]


def test_no_hint_when_the_log_shows_no_error() -> None:
    test = _make_test("tb_x", ["a", "b"])
    sample = simulator._simulate_single_case_with_engine(
        {}, [test], _LoggingEngine("MY_DATA: 1", "Circuit: tb\nngspice-47 done\n"))
    assert sample["sim_error"] == "tb_x: INVALID_OUTPUT(expected 2 values, got 1)"


def _fake_ngspice(log_text: str, returncode: int):
    class _Process:
        def __init__(self, cmd, stdout=None, **_kw) -> None:
            stdout.write(log_text)
            self.returncode = returncode
            self.args = cmd

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    return _Process


@pytest.mark.parametrize("log_text, code, expected", [
    # A fatal error near the top used to be cut off by the last-5-lines tail.
    ("Error: Could not find library file cornerMOSlv.lib\n"
     + "".join(f"line {i}\n" for i in range(20)),
     1, "CRASH: ngspice exited with code 1: Error: Could not find library file"),
    # An OOM kill read as its last progress line only.
    ("Reference value : 1.18547e-04\n", -9, "CRASH: ngspice was killed by"),
])
def test_ngspice_crash_names_the_cause(tmp_path, monkeypatch, log_text, code,
                                       expected) -> None:
    from chipify import settings
    from chipify.engines import ngspice as ng_mod

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(ng_mod.subprocess, "Popen", _fake_ngspice(log_text, code))
    output, error = ng_mod.NgspiceSimulator().run("* deck\n")
    assert output is None
    assert error.startswith(expected)
    assert "\n" not in error


@pytest.mark.parametrize("windows, console_build, expected", [
    (True, r"D:\EDA\Spice64\bin\ngspice_con.exe", "ngspice_con"),
    (True, None, "ngspice"),       # a simulation must still run
    (False, None, "ngspice"),
])
def test_ngspice_runs_the_console_build(tmp_path, monkeypatch, windows,
                                        console_build, expected) -> None:
    """ngspice.exe on Windows is a GUI program that opened a window for every
    simulation; its console build ngspice_con.exe sits next to it."""
    from chipify import settings
    from chipify.engines import base
    from chipify.engines import ngspice as ng_mod

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(base, "_WINDOWS", windows)
    monkeypatch.setattr(base.shutil, "which",
                        lambda name: console_build if name == "ngspice_con" else None)
    started = []
    fake = _fake_ngspice("MY_DATA: 1\n", 0)

    def recording(cmd, **kw):
        started.append(cmd[0])
        return fake(cmd, **kw)

    monkeypatch.setattr(ng_mod.subprocess, "Popen", recording)
    assert ng_mod.NgspiceSimulator().run("* deck\n") == ("MY_DATA: 1", None)
    assert started == [expected]


def test_vacask_crash_is_one_line_with_exit_code_and_error(tmp_path, monkeypatch) -> None:
    """The last five log lines went into the cell verbatim (caret line and
    file offsets included), with no exit code."""
    vc_mod = pytest.importorskip("chipify.engines.vacask")
    from chipify import settings

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path / "fast"))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))
    (tmp_path / "fast").mkdir()
    log_text = ("Parser syntax error, unexpected end of file, expecting newline\n"
                "  15:5 (0x166) in /tmp/chipify/vc_1/sim.sim\n  endc\n      ^\n")
    monkeypatch.setattr(vc_mod.subprocess, "Popen", _fake_ngspice(log_text, 1))
    output, error = vc_mod.VacaskSimulator().run("analysis op1 op\nendc")
    assert output is None
    assert error.startswith("CRASH: vacask exited with code 1: Parser syntax error, "
                            "unexpected end of file, expecting newline (full log: ")
    assert "\n" not in error


def test_describe_exit_code() -> None:
    import signal
    from chipify.engines.base import describe_exit_code
    assert describe_exit_code(3) == "exited with code 3"
    if hasattr(signal, "SIGKILL"):
        assert describe_exit_code(-signal.SIGKILL) == (
            "was killed by SIGKILL (out of memory?)")
    assert describe_exit_code(None) == "exited"


# ── Plans with nothing to execute ─────────────────────────────────────────────

def test_run_sim_refuses_a_plan_without_testbenches() -> None:
    """Every case used to come back error-free with no verdict: 100 % yield."""
    from chipify.util import Stimuli
    stim = Stimuli()
    stim.params = {"temp": [27, 85]}
    with pytest.raises(ValueError, match="no testbenches"):
        simulator.run_sim(stim)


def test_run_sim_refuses_when_no_testbench_could_be_netlisted(tmp_path, monkeypatch) -> None:
    """Testbenches that had all been moved away: 9000 cases, 9000 crashes."""
    from chipify.util import Stimuli

    def _must_not_stage(*_a, **_k):
        raise AssertionError("nothing may be dispatched")

    monkeypatch.setattr(simulator, "stage_files_to_ram", _must_not_stage)
    stim = Stimuli()
    stim.params = {"temp": [27, 85]}
    stim.tests = [_make_test("tb_a", ["gain"]), _make_test("tb_b", ["bw"])]
    # An empty --templates-dir: neither testbench has a netlist.
    with pytest.raises(RuntimeError, match="No testbench could be netlisted.*tb_a.*tb_b"):
        simulator.run_sim(stim, templates_dir=str(tmp_path))


def test_run_sim_refuses_a_testbench_that_checks_nothing() -> None:
    from chipify.util import Stimuli
    stim = Stimuli()
    stim.params = {"temp": [27]}
    stim.tests = [_make_test("tb_ok", ["gain"]), _make_test("tb_empty", [])]
    with pytest.raises(ValueError, match="tb_empty"):
        simulator.run_sim(stim)


# ── sim_timeout_sec resolution ────────────────────────────────────────────────

def test_resolve_sim_timeout() -> None:
    assert simulator._resolve_sim_timeout({}) == 10.0
    assert simulator._resolve_sim_timeout({"sim_timeout_sec": 120}) == 120.0
    assert simulator._resolve_sim_timeout({"sim_timeout_sec": "abc"}) == 10.0
    assert simulator._resolve_sim_timeout({"sim_timeout_sec": -5}) == 10.0


# ── ASCII .raw parsing ────────────────────────────────────────────────────────

def _write_ascii_raw(path, *, flags: str, varlines: list[str], values: str,
                     n_points: int) -> None:
    n_vars = len(varlines)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("Title: t\nDate: now\nPlotname: Transient Analysis\n")
        fh.write(f"Flags: {flags}\n")
        fh.write(f"No. Variables: {n_vars}\nNo. Points: {n_points}\n")
        fh.write("Variables:\n")
        for line in varlines:
            fh.write(line + "\n")
        fh.write("Values:\n")
        fh.write(values)


def test_parse_ascii_raw_with_point_indices(tmp_path) -> None:
    """Standard SPICE ASCII layout: each point starts with its index token."""
    raw = tmp_path / "t.raw"
    _write_ascii_raw(
        raw, flags="real", n_points=3,
        varlines=["\t0\ttime\ttime", "\t1\tv(out)\tvoltage"],
        values=(
            " 0\t0.0\n\t1.0\n"
            " 1\t0.5\n\t2.0\n"
            " 2\t1.0\n\t3.0\n"
        ),
    )
    parsed = simulator._parse_ascii_raw(str(raw))
    assert list(parsed["time"]) == pytest.approx([0.0, 0.5, 1.0])
    assert list(parsed["v(out)"]) == pytest.approx([1.0, 2.0, 3.0])


def test_parse_ascii_raw_without_indices(tmp_path) -> None:
    """Writers that omit the per-point index still parse correctly."""
    raw = tmp_path / "t.raw"
    _write_ascii_raw(
        raw, flags="real", n_points=2,
        varlines=["\t0\ttime\ttime", "\t1\tv(out)\tvoltage"],
        values="0.0 1.0\n0.5 2.0\n",
    )
    parsed = simulator._parse_ascii_raw(str(raw))
    assert list(parsed["time"]) == pytest.approx([0.0, 0.5])
    assert list(parsed["v(out)"]) == pytest.approx([1.0, 2.0])


def test_parse_ascii_raw_complex_values(tmp_path) -> None:
    """AC analyses write complex values as 're,im' pairs."""
    raw = tmp_path / "t.raw"
    _write_ascii_raw(
        raw, flags="complex", n_points=2,
        varlines=["\t0\tfrequency\tfrequency", "\t1\tv(out)\tvoltage"],
        values=(
            " 0\t1.0,0.0\n\t0.5,0.5\n"
            " 1\t10.0,0.0\n\t0.1,0.2\n"
        ),
    )
    parsed = simulator._parse_ascii_raw(str(raw))
    assert parsed["v(out)"][0] == pytest.approx(0.5 + 0.5j)
    assert parsed["v(out)"][1] == pytest.approx(0.1 + 0.2j)
    assert parsed["frequency"][1] == pytest.approx(10.0 + 0.0j)


# ── PyOPUS raw reader adapter ────────────────────────────────────────────────

def _install_fake_pyopus(monkeypatch, raw_read) -> None:
    """Put a stand-in pyopus.simulator.rawfile exposing *raw_read* on sys.modules."""
    import sys
    import types

    pkg, sim, mod = (types.ModuleType(n) for n in
                     ("pyopus", "pyopus.simulator", "pyopus.simulator.rawfile"))
    mod.raw_read = raw_read
    sim.rawfile = mod
    pkg.simulator = sim
    for name, module in (("pyopus", pkg), ("pyopus.simulator", sim),
                         ("pyopus.simulator.rawfile", mod)):
        monkeypatch.setitem(sys.modules, name, module)


def _transient_raw(path):
    _write_ascii_raw(
        path, flags="real", n_points=2,
        varlines=["\t0\ttime\tnotype", "\t1\tvout\tnotype"],
        values=" 0\t0.0\n\t1.0\n 1\t1e-6\n\t0.5\n",
    )


def test_pyopus_raw_read_is_used_and_matches_the_builtin_parser(tmp_path, monkeypatch) -> None:
    """chipify imported a RawFile class the installed PyOPUS lacks, so its
    reader never ran; it exposes raw_read() returning one tuple per plot."""
    import numpy as np
    from chipify.engines import rawfile

    raw = tmp_path / "t.raw"
    _transient_raw(raw)
    builtin = rawfile.read_raw_file(str(raw))         # no pyopus on this box
    calls = []

    def raw_read(filename):
        calls.append(filename)
        vectors = {"time": np.array([0.0, 1e-6]), "VOUT": np.array([1.0, 0.5])}
        return [(vectors, "time", {}, "title", "date", "Transient Analysis")]

    _install_fake_pyopus(monkeypatch, raw_read)
    via_pyopus = rawfile.read_raw_file(str(raw))

    assert calls == [str(raw)]
    assert via_pyopus.keys() == builtin.keys() == {"transient"}
    assert via_pyopus["transient"].keys() == builtin["transient"].keys()
    for name, vec in builtin["transient"].items():
        assert list(via_pyopus["transient"][name]) == pytest.approx(list(vec))


def test_a_failing_pyopus_read_falls_back_to_the_builtin_parser(tmp_path, monkeypatch) -> None:
    from chipify.engines import rawfile

    raw = tmp_path / "t.raw"
    _transient_raw(raw)
    _install_fake_pyopus(monkeypatch, lambda _f: None)   # PyOPUS's error result
    buckets = rawfile.read_raw_file(str(raw))
    assert list(buckets["transient"]["vout"]) == pytest.approx([1.0, 0.5])


def test_missing_pyopus_is_not_a_warning(tmp_path, caplog) -> None:
    """It is optional, and the built-in parser reads binary files too; the old
    warning claimed an ASCII-only fallback on every run."""
    import sys
    from chipify.engines import rawfile

    if "pyopus" in sys.modules:
        pytest.skip("PyOPUS is installed here")
    raw = tmp_path / "t.raw"
    _transient_raw(raw)
    with caplog.at_level("WARNING", logger="chipify.engines.rawfile"):
        assert rawfile.read_raw_file(str(raw))["transient"]
    assert not caplog.records


# ── stage_files_to_ram freshness check ───────────────────────────────────────

def test_staged_copy_is_stale(tmp_path) -> None:
    src = tmp_path / "models.lib"
    dest = tmp_path / "staged.lib"
    src.write_text("v1", encoding="utf-8")

    assert simulator._staged_copy_is_stale(str(src), str(dest))  # missing dest

    import shutil
    shutil.copy2(str(src), str(dest))
    assert not simulator._staged_copy_is_stale(str(src), str(dest))

    # Edit the source: newer mtime + different size → stale again.
    src.write_text("v2 edited", encoding="utf-8")
    os.utime(str(src), (os.path.getmtime(str(dest)) + 5,) * 2)
    assert simulator._staged_copy_is_stale(str(src), str(dest))


def test_ngspice_rawfile_is_its_own_file_not_devnull(monkeypatch, tmp_path) -> None:
    # After a deck that does not `quit`, ngspice deletes the -r path if nothing
    # was written to it, which always looks true for /dev/null: -r /dev/null
    # deleted it when chipify ran as root, as in a CI container.
    from chipify import settings
    from chipify.engines import ngspice as ng_mod

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(ng_mod, "console_ngspice", lambda: "ngspice")
    calls = []

    class _FakeProcess:
        returncode = 0

        def __init__(self, args, **_kwargs) -> None:
            calls.append(args)
            raw = args[args.index("-r") + 1]
            open(raw, "w").close()
            _kwargs["stdout"].write("MY_DATA:1.0\n")

        def poll(self) -> int:
            return 0

        def wait(self, timeout=None) -> int:
            return 0

        def kill(self) -> None:
            pass

    monkeypatch.setattr(ng_mod.subprocess, "Popen", _FakeProcess)

    line, err = ng_mod.NgspiceSimulator().run("* deck\n.end\n")

    assert (line, err) == ("MY_DATA:1.0", None)
    raw = calls[0][calls[0].index("-r") + 1]
    assert raw != os.devnull
    assert os.path.dirname(raw) == str(tmp_path)
    assert not os.path.exists(raw)


def test_ngspice_result_survives_a_rawfile_that_cannot_be_deleted(
        tmp_path, monkeypatch) -> None:
    """On Windows another program can hold the file open. The error came out of
    run()'s `finally` and replaced the finished result."""
    from chipify import settings
    from chipify.engines import ngspice as ng_mod

    def locked(self, missing_ok=False):
        raise PermissionError(13, "used by another process", str(self))

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path))
    monkeypatch.setattr(ng_mod.subprocess, "Popen", _fake_ngspice("MY_DATA: 1\n", 0))
    with monkeypatch.context() as patch:
        patch.setattr(ng_mod.Path, "unlink", locked)
        result = ng_mod.NgspiceSimulator().run("* deck\n")
    assert result == ("MY_DATA: 1", None)


def test_vacask_reads_its_own_raw_not_one_from_the_scratch_folder(
        tmp_path, monkeypatch) -> None:
    """The scratch folder's files are linked into the run's own folder, where an
    ngspice worker's sim_1.raw sorts before VACASK's tran1.raw."""
    vc_mod = pytest.importorskip("chipify.engines.vacask")
    from chipify import settings

    def write_raw(path, out: float) -> None:
        _write_ascii_raw(path, flags="real", n_points=1,
                         varlines=["\t0\ttime\ttime", "\t1\tout\tvoltage"],
                         values=f" 0\t0.0\n\t{out}\n")

    def vacask(cmd, **kw):
        write_raw(kw["cwd"] / "tran1.raw", 2.0)
        return _fake_ngspice("", 0)(cmd, **kw)

    monkeypatch.setattr(settings, "FAST_TMP", str(tmp_path / "fast"))
    monkeypatch.setattr(settings, "OUT_DIR", str(tmp_path / "out"))
    (tmp_path / "fast").mkdir()
    write_raw(tmp_path / "fast" / "sim_1.raw", 1.0)
    monkeypatch.setattr(vc_mod.subprocess, "Popen", vacask)
    assert vc_mod.VacaskSimulator().run("analysis tran1 tran\n",
                                        test=_make_test("tb", ["out"])) == (
        "MY_DATA: 2.0", None)
