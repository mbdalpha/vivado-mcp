import pytest
from conftest import FIXTURES

from vivado_mcp import hdl, simulate
from vivado_mcp.hdl import Catalog
from vivado_mcp.simulate import parse_diagnostics


def ordered(folder, top):
    return Catalog.from_paths(hdl.discover(FIXTURES / folder)).closure(top)


def test_parse_real_compile_errors():
    diags = parse_diagnostics((FIXTURES / "logs/compile_error.log").read_text())
    errors = [d for d in diags if d.severity == "ERROR"]
    assert [(d.id, d.line) for d in errors] == [("VRFC 10-2989", 10), ("VRFC 10-2123", 10), ("VRFC 10-9458", 8)]
    assert errors[0].file == "/src/broken/bad.vhd"
    assert errors[0].text == "'undeclared_signal' is not declared"
    assert errors[0].describe() == "ERROR [VRFC 10-2989] /src/broken/bad.vhd:10: 'undeclared_signal' is not declared"


def test_noise_ids_are_dropped():
    assert parse_diagnostics("WARNING: [XSIM 43-3431] One or more environment variables") == []


def test_sim_messages_from_real_logs():
    mux = simulate._sim_messages((FIXTURES / "logs/simulate_mux.log").read_text())
    assert mux == [
        "Note: mux4 test finished  (Time: 80 ns  Iteration: 0  Process: /mux4_tb/stimulus  File: /src/mux/mux4_tb.vhd)"
    ]
    verilog = simulate._sim_messages((FIXTURES / "logs/simulate_verilog.log").read_text())
    assert verilog[:2] == ["3 + 4 = 7", "200 + 100 = 300"]
    assert verilog[2].startswith("$finish called at time : 20 ns")
    assert simulate._sim_messages((FIXTURES / "logs/simulate_counter.log").read_text()) == []
    assert simulate._sim_messages("no run here") == []


def test_simulate_vhdl(fake_tc, tmp_path):
    result = simulate.simulate(fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path)
    assert result.ok, result.summary()
    assert result.runtime.startswith("80 ns, stopped at 80 ns")
    assert result.vcd.exists() and result.wdb.exists()
    assert (tmp_path / "run.tcl").read_text().count("run 80.000000 ns") == 1
    prj = (tmp_path / "vhdl.prj").read_text()
    assert prj.index("mux4.vhd") < prj.index("mux4_tb.vhd")
    assert not (tmp_path / "verilog.prj").exists()
    summary = result.summary()
    assert "Note: mux4 test finished" in summary and "VCD trace" in summary


def test_simulate_verilog_runs_until_finish(fake_tc, tmp_path):
    result = simulate.simulate(fake_tc, ordered("verilog", "adder_tb"), "adder_tb", tmp_path)
    assert result.ok
    assert "run -all" in (tmp_path / "run.tcl").read_text()
    assert "until the testbench stops" in result.runtime
    assert (tmp_path / "verilog.prj").read_text().startswith("verilog xil_defaultlib")


def test_explicit_runtime_and_generics(fake_tc, tmp_path):
    result = simulate.simulate(
        fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path, runtime="2 us", generics={"N": "4"}, vhdl2008=True
    )
    assert "run 2000.000000 ns" in (tmp_path / "run.tcl").read_text()
    assert (tmp_path / "vhdl.prj").read_text().startswith("vhdl2008 ")
    # The replayed log stops at 80 ns, earlier than the 2 us asked for.
    assert result.stopped_early and "before the requested runtime" in result.stopped_early


def test_compile_error_stops_before_elaboration(fake_tc, tmp_path):
    sources = [FIXTURES / "broken/bad.vhd"]
    result = simulate.simulate(fake_tc, sources, "bad", tmp_path, runtime="10 ns")
    assert not result.ok and result.failed_step == "compile (xvhdl)"
    assert [s.name for s in result.steps] == ["compile (xvhdl)"]
    assert "bad.vhd:10" in result.summary()


def test_elaboration_failure(fake_tc, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_XELAB_FAIL", "1")
    result = simulate.simulate(fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path)
    assert not result.ok and result.failed_step == "elaborate (xelab)"
    assert "XSIM 43-3225" in result.summary()


def test_assertion_failures_fail_the_run(fake_tc, tmp_path, monkeypatch):
    log = tmp_path / "failing.log"
    log.write_text(
        "## run 80.000000 ns\nError: sel=01 should pass d(1)\nTime: 40 ns  Iteration: 0  Process: /mux4_tb/stimulus\n"
        'Failure: stop here\nTime: 60 ns\n## puts "VIVADO_MCP_SIM_END [current_time]"\nVIVADO_MCP_SIM_END 60 ns\n'
    )
    monkeypatch.setenv("FAKE_XSIM_LOG", str(log))
    result = simulate.simulate(fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path / "w")
    assert not result.ok
    assert result.failed_step.startswith("testbench checks (2")
    assert (
        result.sim_messages[0]
        == "Error: sel=01 should pass d(1)  (Time: 40 ns  Iteration: 0  Process: /mux4_tb/stimulus)"
    )
    assert "stopped the simulation at 60 ns" in result.stopped_early


def test_missing_tool_is_reported(fake_tc, tmp_path):
    fake_tc.bin_dir = tmp_path  # no tools here
    fake_tc.launcher = []
    result = simulate.simulate(fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path / "w")
    assert not result.ok
    assert "Could not start" in result.steps[0].log


def test_timeout_kills_the_tool(fake_tc, tmp_path):
    code, out = simulate._run([fake_tc.launcher[0], "-c", "import time; time.sleep(30)"], tmp_path, timeout=0.5)
    assert code is None and "timeout" in out


def test_bad_runtime(fake_tc, tmp_path):
    with pytest.raises(simulate.SimulationError):
        simulate.simulate(fake_tc, ordered("mux", "mux4_tb"), "mux4_tb", tmp_path, runtime="-5 ns")
