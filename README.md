# vivado-mcp

[![CI](https://github.com/mbdalpha/vivado-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/mbdalpha/vivado-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that lets an AI agent drive AMD/Xilinx Vivado. It speaks stdio (and streamable HTTP), so Claude Code, Codex, Gemini CLI, Cursor, VS Code, Claude Desktop, opencode and any other MCP client can use it.

The agent can:

- compile VHDL, Verilog and SystemVerilog and get errors back as `file:line` messages,
- run XSim testbenches and read the results as text: assertion and `$display` output, value tables from the VCD, propagation delays,
- synthesize and implement in a persistent Vivado session, get timing, utilization and power, write bitstreams, and run existing `.xpr` projects,
- export Vivado's own RTL schematic as a PDF with a PNG preview, and screenshot Vivado's waveform viewer zoomed to a window,
- run any Vivado Tcl in a session that keeps its state between calls.

It grew out of `auto_vivado`, a set of scripts that generated lab deliverables (schematics, waveform captures, timing evidence) from VHDL. The persistent Tcl session, the hidden GUI on Xvfb, the HDL discovery and the timing analysis all come from there.

## Requirements

- Vivado, any recent version (tested with 2026.1). The free Standard edition is enough. The server finds it on `PATH`, through `XILINX_VIVADO`, the NixOS `vivado-shell` wrapper, or common install folders (`/tools/Xilinx`, `/opt/Xilinx`, `~/opt/Xilinx`, `C:\Xilinx`, `C:\AMDDesignTools`). Set `VIVADO_MCP_VIVADO` to the install folder if it picks the wrong one.
- Python 3.12+ and [uv](https://docs.astral.sh/uv/).
- For schematics and waveform screenshots only: Linux with Xvfb, Openbox, xdotool and ImageMagick (`apt install xvfb openbox xdotool imagemagick`). On NixOS, or anywhere `nix` is installed, the server fetches them from nixpkgs on first use. Everything else works without them, and on Windows.

Each Vivado session uses 1 to 3 GB of RAM. Stop sessions you no longer need (`stop_session`). On a 16 GB machine that already has Vivado open, two more GUI sessions can be enough to bring in the kernel's OOM killer, and it picks the largest Vivado, which may be yours.

## Install

The repository is private for now, so install from a clone or through git with your GitHub credentials:

```sh
uv tool install git+https://github.com/mbdalpha/vivado-mcp   # puts vivado-mcp on PATH
vivado-mcp doctor                                             # checks Vivado and the GUI tools
```

From a clone: `git clone https://github.com/mbdalpha/vivado-mcp && cd vivado-mcp && uv sync`, then use `uv run --directory /path/to/vivado-mcp vivado-mcp serve` as the command below.

## Connect it to your agent

The command is `vivado-mcp serve` everywhere. Synthesis and implementation can take many minutes, so raise the client's tool timeout where it has one.

**Claude Code**

```sh
claude mcp add -s user vivado -- vivado-mcp serve
export MCP_TOOL_TIMEOUT=3600000   # ms; implementation runs can be long
```

**Codex CLI** (`~/.codex/config.toml`)

```toml
[mcp_servers.vivado]
command = "vivado-mcp"
args = ["serve"]
tool_timeout_sec = 3600
```

**Gemini CLI** (`~/.gemini/settings.json`), **Cursor** (`~/.cursor/mcp.json`), **Claude Desktop**, **Windsurf**

```json
{
  "mcpServers": {
    "vivado": { "command": "vivado-mcp", "args": ["serve"] }
  }
}
```

Gemini CLI also takes `"timeout": 3600000` inside the server entry.

**VS Code** (`.vscode/mcp.json`)

```json
{
  "servers": {
    "vivado": { "type": "stdio", "command": "vivado-mcp", "args": ["serve"] }
  }
}
```

**opencode** (`opencode.json`)

```json
{
  "mcp": {
    "vivado": { "type": "local", "command": ["vivado-mcp", "serve"] }
  }
}
```

**Over HTTP**, for clients on another machine or in a container: `vivado-mcp serve --transport streamable-http --port 8765` serves `http://127.0.0.1:8765/mcp`. It binds to localhost unless you pass `--host`, and it has no authentication, so don't expose it.

## Tools

| Tool | What it does |
| --- | --- |
| `vivado_info` | Where Vivado is, its version, running sessions, whether GUI capture works. |
| `inspect_hdl` | Entities/modules with ports, packages, instances, testbenches, top candidates and compile order. No Vivado needed. |
| `check_syntax` | Compiles with `xvhdl`/`xvlog` and lists errors and warnings with `file:line`. |
| `simulate_hdl` | Compiles, elaborates and runs a testbench in XSim. Picks the testbench if there's only one, compiles only the files it needs, infers the runtime from the testbench's waits (or runs until `$finish`). Returns assertion/report/`$display` output, final signal values, and paths to the VCD and WDB. |
| `read_waveform` | A VCD as text: a table of value changes in a time window, values at given times, or the signal list. Binary, hex, signed or unsigned. |
| `measure_timing` | Input-to-output delays seen in simulation, and the settled outputs for each stimulus (inputs sampled at the capture edge for clocked designs). |
| `synthesize` | Non-project synthesis in a session, with optional XDC, generics and out-of-context mode. Writes `post_synth.dcp` and reports; leaves the design open. |
| `implement` | `opt_design`, `place_design`, optional `phys_opt_design`, `route_design`, then timing, utilization, DRC and power reports, and optionally a bitstream. |
| `report` | Timing summary or paths, utilization (flat or hierarchical), power, DRC, methodology, clocks, clock interaction, IO, control sets, or the session's warning/error messages. |
| `run_project` | Opens an existing `.xpr`, runs `synth_1`/`impl_1` (optionally to bitstream) and summarises run status, critical warnings, timing and utilization. |
| `program_device` | Loads a bitstream onto a board over JTAG through the hardware manager. |
| `export_schematic` | Vivado's RTL schematic as a PDF, plus a cropped PNG preview. |
| `capture_waveform` | A screenshot of Vivado's waveform viewer for a finished simulation, zoomed to a window. |
| `screenshot` | Whatever a GUI session currently shows. |
| `run_tcl` | Any Tcl in a persistent session. Returns the result, console output and, on error, the Tcl traceback. |
| `start_session` / `stop_session` | Start a named batch or GUI session (`gui=true, visible=true` opens the GUI on your own display so you can watch), or stop one. |

Paths are files, folders (searched recursively) or globs, relative to the folder the server was started in. Outputs go to `~/.cache/vivado-mcp/runs/<time>-<name>/` unless you pass `work_dir`, so nothing is written into your source tree.

`run_tcl` and `program_device` can do anything Vivado can, including overwrite files and reprogram hardware. The tool annotations mark them as destructive so clients that ask before such calls will ask.

## How it works

**Sessions.** A session is a Vivado process started with a small boot script. The script polls a private folder every 50 ms (`after`), sources each request file, and writes the result and Tcl return code back. In batch mode the boot script sits in `vwait`; in GUI mode the GUI's event loop runs the poll. Console output comes from Vivado's own log file, cut between per-request markers, because GUI mode stops writing to stdout once the window opens. If a command outlives its timeout it keeps running, and the next call waits for it. Sessions are tracked by process group, because Vivado's launchers (the vendor `loader` script, the NixOS wrapper) can exit while Vivado keeps running. If the server dies, a heartbeat file goes stale and Vivado exits at its next idle moment, so sessions are not orphaned.

**Simulation** runs `xvlog`/`xvhdl` with a generated `.prj`, then `xelab --debug typical`, then `xsim` with a Tcl batch that logs every signal to both a VCD and a WDB. Report and assert lines are cut from the region between the `run` command and an end marker, so the log's own noise doesn't leak in.

**GUI capture** starts Xvfb with its own display number (`-displayfd`) and Openbox, so it never touches your desktop. The waveform capture loads a generated `.wcfg`, reads the zoom range back from Vivado and corrects it (Vivado resizes the pane after loading), waits until the trace history has painted, then crops the screenshot to the name, value and waveform columns.

## Configuration

| Variable | Meaning |
| --- | --- |
| `VIVADO_MCP_VIVADO` | Vivado install folder, `bin` folder, `vivado` executable or `settings64.sh`. |
| `VIVADO_MCP_PART` | Default FPGA part. Otherwise the first installed one of Basys 3, Nexys A7, PYNQ-Z2/Zybo, Zybo Z7-10, Arty S7-50 and KU3P, else the first installed part. |
| `VIVADO_MCP_WORK` | Where run folders go. Default `~/.cache/vivado-mcp`. |

## Development

```sh
uv sync
uv run pytest                        # needs tclsh for the session tests: apt install tcl
VIVADO_MCP_LIVE=1 uv run pytest -m live     # against the real Vivado
VIVADO_MCP_LIVE=gui uv run pytest -m live   # also schematics and waveform screenshots
uv run ruff check . && uv run ruff format .
```

Most tests don't need Vivado. `tests/fakes` holds stand-ins: `vivado.py` runs the real session boot script in `tclsh` with stubbed Vivado commands, and the `xvhdl`/`xelab`/`xsim` scripts replay logs and VCDs captured from Vivado 2026.1. The report parsers are tested on real report files. CI runs on Linux (Python 3.12 and 3.13), macOS and Windows, and builds and smoke-tests the wheel.

## Releasing

Releases are automatic. When a push to `main` carries a version in `pyproject.toml` that has no `v<version>` tag yet, the Release workflow runs the full CI, builds the wheel and sdist, and publishes them as GitHub release `v<version>` with generated notes. To cut one:

```sh
uv version --bump patch   # or minor / major
git commit -am "release 0.1.1" && git push
```

## License

AGPL-3.0-or-later. Vivado itself is AMD's proprietary software and is not included.
