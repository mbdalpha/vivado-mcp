"""MCP server that lets AI agents drive AMD/Xilinx Vivado."""

from __future__ import annotations

import argparse
import logging
import sys
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("vivado-mcp")
except PackageNotFoundError:  # running from a source tree without installing
    __version__ = "0.0.0"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vivado-mcp", description=__doc__)
    parser.add_argument("--version", action="version", version=f"vivado-mcp {__version__}")
    sub = parser.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the MCP server (default: stdio)")
    serve.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="stdio")
    serve.add_argument("--host", default="127.0.0.1", help="HTTP host (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    sub.add_parser("doctor", help="check that Vivado and the GUI capture tools can be found")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    if args.cmd == "doctor":
        return doctor()
    from .server import build_server

    server = build_server()
    transport = getattr(args, "transport", "stdio")
    if transport == "stdio":
        server.run("stdio")
    else:
        server.run(transport, host=args.host, port=args.port)
    return 0


def doctor() -> int:
    from .gui import GuiError, find_gui_tools
    from .manager import work_root
    from .toolchain import ToolchainError, find_toolchain

    ok = True
    print(f"vivado-mcp {__version__}, Python {sys.version.split()[0]}")
    try:
        tc = find_toolchain()
        print(f"Vivado: {tc.bin_dir} (via {tc.source})")
        print(f"Version: {tc.version()}")
        missing = [t for t in ("xvhdl", "xvlog", "xelab", "xsim") if not tc.wrapper and not tc.tool_path(t).exists()]
        if missing:
            ok = False
            print(f"Missing simulator tools: {', '.join(missing)}")
    except ToolchainError as exc:
        ok = False
        print(f"Vivado: NOT FOUND. {exc}")
    try:
        tools = find_gui_tools(allow_nix=False)
        print("GUI capture: " + ", ".join(f"{k}={v}" for k, v in tools.items()))
    except GuiError as exc:
        print(f"GUI capture: unavailable ({exc}). Batch tools still work.")
    print(f"Work folder: {work_root()}")
    return 0 if ok else 1
