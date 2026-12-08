"""Every tool through the MCP layer, with Vivado replaced by fakes."""

import asyncio

import pytest
from conftest import FIXTURES, fake_toolchain, needs_tclsh
from mcp.server.mcpserver.exceptions import ToolError

from vivado_mcp.manager import Manager
from vivado_mcp.server import build_server


@pytest.fixture
def manager():
    m = Manager(toolchain=fake_toolchain())
    yield m
    m.stop_all()


@pytest.fixture
def call(manager):
    server = build_server(manager)

    def run(tool, /, **args):
        return asyncio.run(server.call_tool(tool, args)).content

    return run


def text(content) -> str:
    return "\n".join(c.text for c in content if c.type == "text")


def test_info_without_sessions(call):
    out = text(call("vivado_info"))
    assert "Vivado 2099.1" in out and "No sessions running" in out


def test_inspect_hdl(call):
    out = text(call("inspect_hdl", sources=[str(FIXTURES / "counter"), str(FIXTURES / "mux")]))
    assert "entity counter_tb [testbench, top]" in out
    assert "count: out std_logic_vector[4]" in out
    assert "instance dut: counter (clk=>clk" in out
    assert "package counter_pkg" in out
    assert "Testbenches: counter_tb, mux4_tb" in out
    assert "Synthesis top candidates" not in out  # every design is instantiated by a bench
    with pytest.raises(ToolError, match="No HDL files"):
        call("inspect_hdl", sources=[str(FIXTURES / "reports")])


def test_check_syntax(call):
    out = text(call("check_syntax", sources=[str(FIXTURES / "mux")]))
    assert out.startswith("OK: compiled 2 file(s): mux4.vhd, mux4_tb.vhd")
    out = text(call("check_syntax", sources=[str(FIXTURES / "broken")]))
    assert out.startswith("FAILED") and "bad.vhd:10: 'undeclared_signal' is not declared" in out


def test_simulate_then_read_and_measure(call, tmp_path):
    work = tmp_path / "sim"
    out = text(call("simulate_hdl", sources=[str(FIXTURES / "mux")], work_dir=str(work)))
    assert "Simulation of mux4_tb succeeded" in out
    assert "Final values at 80 ns: d_tb=1010, sel_tb=11, y_tb=1" in out
    vcd = str(work / "mux4_tb.vcd")

    table = text(call("read_waveform", vcd=vcd, signals=["sel_tb", "y_tb"], end="30 ns"))
    assert "23 ns | 01     | 1" in table
    assert "values" not in table
    listing = text(call("read_waveform", vcd=str(work), list_signals=True, scope="mux4_tb/uut"))
    assert "3 signal(s)" in listing and "/mux4_tb/uut/y" in listing
    at = text(call("read_waveform", vcd=vcd, at=["30 ns"], signals=["y_tb"]))
    assert at == "@ 30 ns: y_tb=1"
    with pytest.raises(ToolError, match="end is before start"):
        call("read_waveform", vcd=vcd, start="50 ns", end="10 ns")

    timing = text(call("measure_timing", vcd=vcd, inputs=["d_tb", "sel_tb"], outputs=["y_tb"]))
    assert "sel_tb -> y_tb: 3 response(s), min 3 ns" in timing
    assert "not settled" not in timing  # the true 80 ns end comes from simulate.log


def test_simulate_needs_a_single_testbench(call, tmp_path):
    for folder in ("mux", "counter"):
        for f in (FIXTURES / folder).glob("*.vhd"):
            (tmp_path / f.name).write_text(f.read_text())
    with pytest.raises(ToolError, match="candidates: counter_tb, mux4_tb"):
        call("simulate_hdl", sources=[str(tmp_path)])
    out = text(call("simulate_hdl", sources=[str(tmp_path)], top="COUNTER_TB"))
    assert "Compile order: counter_pkg.vhd, counter.vhd, counter_tb.vhd" in out  # only what the top needs


def test_measure_timing_detects_clocks(call, tmp_path):
    call("simulate_hdl", sources=[str(FIXTURES / "counter")], work_dir=str(tmp_path))
    out = text(call("measure_timing", vcd=str(tmp_path), inputs=["clk", "rst", "enable"], outputs=["count"]))
    assert "Clocks: clk (rising_edge)" in out


def test_simulate_reports_compile_errors(call):
    out = text(call("simulate_hdl", sources=[str(FIXTURES / "broken/bad.vhd")], top="bad"))
    assert "FAILED during compile (xvhdl)" in out and "bad.vhd:10" in out


def test_bad_paths_become_tool_errors(call):
    with pytest.raises(ToolError, match="Source not found"):
        call("simulate_hdl", sources=["/no/such/file.vhd"])
    with pytest.raises(ToolError):
        call("read_waveform", vcd="/no/such.vcd")


@needs_tclsh
def test_run_tcl_starts_a_session_on_demand(call, manager):
    out = text(call("run_tcl", script="set a 5\nexpr {$a + 1}"))
    assert "Result:\n6" in out and "[ok" in out
    assert "default" in manager.sessions
    out = text(call("run_tcl", script="bogus_thing"))
    assert "Tcl error" in out and "invalid command name" in out
    info = text(call("vivado_info"))
    assert "- default: batch, running, Vivado 2099.1, 2 command(s)" in info
    assert "Stopped session 'default'" in text(call("stop_session"))
    assert "No session named" in text(call("stop_session"))


@needs_tclsh
def test_start_session_twice(call):
    out = text(call("start_session", name="mine"))
    assert "Started batch session 'mine'" in out
    with pytest.raises(ToolError, match="already running"):
        call("start_session", name="mine")


@needs_tclsh
def test_synthesize_and_implement(call, manager, tmp_path):
    out = text(
        call(
            "synthesize",
            sources=[str(FIXTURES / "counter")],
            top="counter",
            constraints=[str(FIXTURES / "counter/counter.xdc")],
            generics={"WIDTH": "8"},
            out_of_context=True,
            work_dir=str(tmp_path / "s"),
        )
    )
    assert "Synthesis of counter for xc7a35tcpg236-1 succeeded" in out
    assert "Sources: counter_pkg.vhd, counter.vhd" in out
    assert "WARNING [Synth 8-7129] Port enable in module counter is either unconnected or has no load  (x2)" in out
    assert "Timing (estimated): constraints met" in out
    calls = manager.sessions["default"].run("fake_calls").result
    assert "synth_design -top counter -part xc7a35tcpg236-1 -generic WIDTH=8 -mode out_of_context" in calls
    assert "read_xdc" in calls and "create_project -in_memory -part xc7a35tcpg236-1" in calls

    out = text(call("implement", bitstream=True, work_dir=str(tmp_path / "i")))
    assert "Implementation of counter succeeded" in out
    assert "WNS=3.498 ns" in out and "Power (vectorless estimate)" in out
    assert f"Bitstream: {tmp_path / 'i' / 'counter.bit'}" in out
    assert "route_design" in manager.sessions["default"].run("fake_calls").result

    assert text(call("report", kind="drc")) == "fake report_drc report"


@needs_tclsh
def test_synthesis_failure_lists_errors(call, tmp_path):
    (tmp_path / "broken_top.v").write_text("module broken_top(input a, output y); missing m(.a(a)); endmodule\n")
    out = text(call("synthesize", sources=[str(tmp_path)], part="xc7a35tcpg236-1"))
    assert "FAILED" in out and "Synth 8-439" in out and "/src/broken_top.v:3" in out


@needs_tclsh
def test_default_part_prefers_common_boards(call, manager, monkeypatch):
    s = manager.ensure("default")
    assert manager.default_part(s) == "xc7a35tcpg236-1"
    monkeypatch.setenv("VIVADO_MCP_PART", "xczu3eg-sbva484-1-e")
    assert manager.default_part(s) == "xczu3eg-sbva484-1-e"


@needs_tclsh
def test_program_device_script(call, manager, tmp_path):
    bit = tmp_path / "top.bit"
    bit.write_text("bits")
    out = text(call("program_device", bitstream=str(bit), device="xc7a35t*"))
    assert "top.bit" in out
    calls = manager.sessions["default"].run("fake_calls").result
    assert "program_hw_devices" in calls and "open_hw_target" in calls
    with pytest.raises(ToolError, match="not found"):
        call("program_device", bitstream=str(tmp_path / "nope.bit"))


@needs_tclsh
def test_run_project_bitstream(call, manager, tmp_path, monkeypatch):
    import shutil

    runs = tmp_path / "proj" / "proj.runs"
    (runs / "synth_1").mkdir(parents=True)
    (runs / "impl_1").mkdir()
    (runs / "synth_1" / "runme.log").write_text(
        "CRITICAL WARNING: [Constraints 18-619] A clock with name 'clk' already exists [/p/top.xdc:2]\n"
    )
    (runs / "impl_1" / "runme.log").write_text("INFO: [Common 17-206] Exiting Vivado\n")
    shutil.copy(FIXTURES / "reports/timing_met.rpt", runs / "impl_1" / "top_timing_summary_routed.rpt")
    shutil.copy(FIXTURES / "reports/utilization_impl.rpt", runs / "impl_1" / "top_utilization_placed.rpt")
    (runs / "impl_1" / "top.bit").write_text("bits")
    xpr = tmp_path / "proj" / "proj.xpr"
    xpr.write_text("<Project/>")
    monkeypatch.setenv("FAKE_RUN_DIR", str(runs))
    out = text(call("run_project", project=str(xpr), step="bitstream", jobs=2))
    assert "- synth_1: synth_design Complete! (100%)" in out
    assert "- impl_1: write_bitstream Complete! (100%)" in out
    assert "/p/top.xdc:2: A clock with name 'clk' already exists" in out
    assert "WNS=3.498 ns" in out and "CLB LUTs 2/162720" in out
    assert f"Bitstream: {runs / 'impl_1' / 'top.bit'}" in out
    calls = manager.sessions["default"].run("fake_calls").result
    assert "launch_runs impl_1 -jobs 2 -to_step write_bitstream" in calls
    assert "reset_run impl_1" in calls and f"open_project {xpr.as_posix()}" in calls


@needs_tclsh
def test_run_project_requires_existing_xpr(call):
    with pytest.raises(ToolError, match="Project not found"):
        call("run_project", project="/no/such.xpr")


def test_gui_tools_fail_cleanly_without_display(call, manager, monkeypatch):
    from vivado_mcp import gui

    monkeypatch.setattr(gui, "find_gui_tools", lambda allow_nix=True: (_ for _ in ()).throw(gui.GuiError("no X")))
    monkeypatch.setattr("vivado_mcp.manager.find_gui_tools", gui.find_gui_tools)
    with pytest.raises(ToolError, match="no X"):
        call("export_schematic", sources=[str(FIXTURES / "mux")], top="mux4")
    with pytest.raises(ToolError, match="No running session"):
        call("screenshot")


def test_tcl_quoting_rejects_braces():
    from vivado_mcp.server import _tcl_word

    assert _tcl_word("a b/c.vhd") == "{a b/c.vhd}"
    for bad in ("a}b", "a{b", "a\\b", ""):
        with pytest.raises(ValueError):
            _tcl_word(bad)
