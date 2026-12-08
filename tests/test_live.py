"""End-to-end against a real Vivado. Opt in: VIVADO_MCP_LIVE=1 (batch) or =gui (also GUI capture).

These start real Vivado processes, which use 1-3 GB of memory each. They run one at a time.
"""

import asyncio
import os

import pytest
from conftest import FIXTURES

from vivado_mcp.manager import Manager
from vivado_mcp.server import build_server

LIVE = os.environ.get("VIVADO_MCP_LIVE", "")
pytestmark = [pytest.mark.live, pytest.mark.skipif(not LIVE, reason="set VIVADO_MCP_LIVE=1 to run against Vivado")]


@pytest.fixture(scope="module")
def call():
    manager = Manager()
    server = build_server(manager)

    def run(tool, /, **args):
        return asyncio.run(server.call_tool(tool, args)).content

    yield run
    manager.stop_all()


def text(content):
    return "\n".join(c.text for c in content if c.type == "text")


def test_check_and_simulate(call, tmp_path):
    assert "FAILED" in text(call("check_syntax", sources=[str(FIXTURES / "broken")]))
    out = text(call("simulate_hdl", sources=[str(FIXTURES / "counter")], work_dir=str(tmp_path)))
    assert "succeeded" in out and "count=0110" in out
    out = text(call("simulate_hdl", sources=[str(FIXTURES / "verilog")], work_dir=str(tmp_path / "v")))
    assert "200 + 100 = 300" in out


def test_session_synth_implement(call, tmp_path):
    out = text(
        call(
            "synthesize",
            sources=[str(FIXTURES / "counter")],
            top="counter",
            constraints=[str(FIXTURES / "counter/counter.xdc")],
            out_of_context=True,
            work_dir=str(tmp_path / "s"),
        )
    )
    assert "succeeded" in out
    out = text(call("implement", work_dir=str(tmp_path / "i")))
    assert "Timing (post-route): constraints met" in out
    assert "counter" in text(call("run_tcl", script="get_property TOP [current_design]"))
    call("stop_session")


@pytest.mark.gui
@pytest.mark.skipif(LIVE != "gui", reason="set VIVADO_MCP_LIVE=gui for GUI capture")
def test_gui_schematic_and_waveform(call, tmp_path):
    content = call("export_schematic", sources=[str(FIXTURES / "mux")], top="mux4", output=str(tmp_path / "m.pdf"))
    assert (tmp_path / "m.pdf").stat().st_size > 1000
    assert any(c.type == "image" for c in content)
    call("simulate_hdl", sources=[str(FIXTURES / "mux")], work_dir=str(tmp_path / "sim"))
    content = call("capture_waveform", wdb=str(tmp_path / "sim"), end="80 ns")
    assert any(c.type == "image" for c in content)
    assert any(c.type == "image" for c in call("screenshot"))
    call("stop_session", name="gui")
