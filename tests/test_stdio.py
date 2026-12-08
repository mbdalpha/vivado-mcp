"""Start the real server over stdio, as an MCP client would."""

import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED = {
    "vivado_info",
    "start_session",
    "stop_session",
    "run_tcl",
    "inspect_hdl",
    "check_syntax",
    "simulate_hdl",
    "read_waveform",
    "measure_timing",
    "synthesize",
    "implement",
    "report",
    "run_project",
    "program_device",
    "export_schematic",
    "capture_waveform",
    "screenshot",
}


def test_stdio_lists_tools_and_calls_one(tmp_path):
    async def main():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "vivado_mcp", "serve"],
            env={"VIVADO_MCP_WORK": str(tmp_path), "VIVADO_MCP_VIVADO": str(tmp_path / "none"), "PATH": ""},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            init = await session.initialize()
            tools = (await session.list_tools()).tools
            info = await session.call_tool("vivado_info", {})
            return init, tools, info

    init, tools, info = asyncio.run(asyncio.wait_for(main(), 60))
    assert init.server_info.name == "vivado"
    assert "Vivado" in init.instructions
    assert {t.name for t in tools} == EXPECTED
    for t in tools:
        assert t.description and len(t.description) > 30, t.name
    assert "does not point at a Vivado installation" in info.content[0].text


def test_cli_version_and_doctor(tmp_path):
    import subprocess

    out = subprocess.run([sys.executable, "-m", "vivado_mcp", "--version"], capture_output=True, text=True)
    assert out.stdout.startswith("vivado-mcp ")
    import os

    env = dict(os.environ, VIVADO_MCP_VIVADO=str(tmp_path / "none"), HOME=str(tmp_path))
    out = subprocess.run([sys.executable, "-m", "vivado_mcp", "doctor"], capture_output=True, text=True, env=env)
    assert out.returncode == 1 and "NOT FOUND" in out.stdout


def test_main_in_process(capsys, monkeypatch, tmp_path):
    import vivado_mcp

    monkeypatch.setenv("VIVADO_MCP_VIVADO", str(tmp_path / "none"))
    assert vivado_mcp.main(["doctor"]) == 1
    assert "NOT FOUND" in capsys.readouterr().out

    served = []
    monkeypatch.setattr("vivado_mcp.server.MCPServer.run", lambda self, transport, **kw: served.append((transport, kw)))
    assert vivado_mcp.main([]) == 0
    assert vivado_mcp.main(["serve", "--transport", "streamable-http", "--port", "9000"]) == 0
    assert served == [("stdio", {}), ("streamable-http", {"host": "127.0.0.1", "port": 9000})]


def test_doctor_with_fake_vivado(capsys, monkeypatch):
    from conftest import fake_toolchain

    import vivado_mcp

    monkeypatch.setattr("vivado_mcp.toolchain.find_toolchain", lambda: fake_toolchain())
    assert vivado_mcp.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Version: 2099.1" in out and "Work folder" in out
