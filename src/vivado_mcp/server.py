"""The MCP tools."""

from __future__ import annotations

import asyncio
import base64
import functools
import io
import re
import shutil
import time
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from . import __version__, hdl, reports, timing, waves
from .gui import GuiError, canvas_bounds, trace_pixels, wave_config, zoom_range
from .hdl import Catalog, HdlError, fmt_ns, parse_time
from .manager import Manager, new_work_dir
from .session import SessionError, SessionTimeout, TclResult, VivadoSession, clip
from .simulate import END_MARKER, SimulationError, compile_sources, simulate
from .timing import TimingError, analyse
from .toolchain import ToolchainError

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
ARBITRARY = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)
HARDWARE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

Sources = Annotated[
    list[str],
    Field(
        description="HDL files, folders (searched recursively) or glob patterns. "
        "VHDL (.vhd/.vhdl), Verilog (.v) and SystemVerilog (.sv). Relative paths are from the server's working folder."
    ),
]
SessionName = Annotated[str, Field(description="Session name. Batch tools share 'default'.")]
Radix = Literal["bin", "hex", "unsigned", "signed"]
Timeout = Annotated[float, Field(ge=1, le=86400, description="Seconds to wait before giving up.")]

INSTRUCTIONS = """\
Drives AMD/Xilinx Vivado: simulation with XSim, synthesis, implementation, bitstreams, reports, \
schematics and waveform screenshots, plus raw Tcl in a persistent Vivado session.

Typical flows:
- Check or debug HDL: inspect_hdl to see units, ports and testbenches; check_syntax to compile; \
simulate to run a testbench; read_waveform and measure_timing on the VCD it returns.
- Build for an FPGA: synthesize (non-project, in memory), then implement (optionally to a bitstream), \
then report for detail. For an existing .xpr project use run_project.
- Pictures: export_schematic gives the RTL schematic PDF and a preview; capture_waveform shows \
Vivado's real waveform viewer for a simulation's .wdb. These use a hidden GUI on a private X display (Linux).
- Anything else: run_tcl evaluates Vivado Tcl in a persistent session (started on demand), so state \
such as an open project or design carries over between calls.

Vivado commands are slow (a session takes 5-30 s to start, synthesis takes minutes). Results report \
errors and critical warnings with file:line where Vivado gives them."""


def _guard(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except (
            ToolchainError,
            SessionError,
            HdlError,
            SimulationError,
            waves.WaveError,
            TimingError,
            GuiError,
            ValueError,
            OSError,
        ) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


def _resolve(path: str) -> Path:
    return Path(path).expanduser().resolve()


def _work_dir(work_dir: str | None, label: str) -> Path:
    if not work_dir:
        return new_work_dir(label)
    path = _resolve(work_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _png(data: bytes, max_width: int = 1600) -> ImageContent:
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    if image.width > max_width:
        image = image.resize((max_width, round(image.height * max_width / image.width)), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        data = buffer.getvalue()
    return ImageContent(type="image", data=base64.b64encode(data).decode(), mime_type="image/png")


def _tcl_word(value: str | Path) -> str:
    """Brace-quote a path or name for Tcl. Braces and backslashes cannot be quoted this way."""
    text = Path(value).as_posix() if isinstance(value, Path) else str(value)
    if not text or any(c in text for c in "{}\\"):
        raise ValueError(f"Cannot pass {text!r} to Tcl safely (braces and backslashes are not supported)")
    return "{" + text + "}"


def _read_commands(files: list[Path], constraints: list[Path], vhdl2008: bool) -> list[str]:
    lines = []
    for path in files:
        lang = hdl.language(path)
        if lang == "vhdl":
            lines.append(f"read_vhdl {'-vhdl2008 ' if vhdl2008 else ''}{_tcl_word(path)}")
        elif lang == "sv":
            lines.append(f"read_verilog -sv {_tcl_word(path)}")
        else:
            lines.append(f"read_verilog {_tcl_word(path)}")
    for path in constraints:
        if path.suffix.lower() == ".tcl":
            lines.append(f"source {_tcl_word(path)}")
        else:
            lines.append(f"read_xdc {_tcl_word(path)}")
    return lines


def _check(result: TclResult, what: str) -> TclResult:
    if not result.ok:
        problems = [d.describe() for d in result.diagnostics if d.severity in ("ERROR", "CRITICAL WARNING")]
        detail = "\n".join(problems[:40]) or clip(result.output, 6000)
        raise ToolError(f"{what} failed: {result.result}\n{detail}")
    return result


def _message_summary(result: TclResult, limit: int = 30) -> str:
    counts: dict[tuple[str, str, str], int] = {}
    for d in result.diagnostics:
        if d.severity != "INFO":
            key = (d.severity, d.id, d.describe())
            counts[key] = counts.get(key, 0) + 1
    order = {"ERROR": 0, "CRITICAL WARNING": 1, "WARNING": 2}
    unique = sorted(counts.items(), key=lambda item: order.get(item[0][0], 3))
    totals = {sev: sum(n for (s, _, _), n in counts.items() if s == sev) for sev in order}
    lines = [
        f"Messages: {totals['ERROR']} error(s), {totals['CRITICAL WARNING']} critical warning(s), "
        f"{totals['WARNING']} warning(s)."
    ]
    for (_, _, text), n in unique[:limit]:
        lines.append(f"  {text}" + (f"  (x{n})" if n > 1 else ""))
    if len(unique) > limit:
        lines.append(f"  ... {len(unique) - limit} more; report kind='messages' lists them all")
    return "\n".join(lines)


def build_server(manager: Manager | None = None) -> MCPServer:
    manager = manager or Manager()
    mcp = MCPServer(name="vivado", title="Vivado", instructions=INSTRUCTIONS, version=__version__)
    tool = functools.partial(mcp.tool, structured_output=False)

    async def run_in(session: VivadoSession, script: str, timeout: float) -> TclResult:
        try:
            return await asyncio.to_thread(session.run, script, timeout)
        except SessionTimeout as exc:
            raise ToolError(str(exc)) from exc

    async def ensure(name: str, gui: bool = False) -> VivadoSession:
        return await asyncio.to_thread(manager.ensure, name, gui)

    # ------------------------------------------------------------------ setup

    @tool(annotations=READ_ONLY)
    @_guard
    async def vivado_info() -> str:
        """Where Vivado is, its version, running sessions, and whether GUI capture is available."""
        lines = [f"vivado-mcp {__version__}"]
        try:
            tc = manager.toolchain
            version = await asyncio.to_thread(tc.version)
            lines.append(f"Vivado {version} at {tc.bin_dir} (found via {tc.source})")
        except ToolchainError as exc:
            lines.append(f"Vivado: not available. {exc}")
        from .gui import find_gui_tools

        try:
            tools = await asyncio.to_thread(find_gui_tools, False)
            lines.append("GUI capture tools: " + ", ".join(f"{k}={v}" for k, v in tools.items()))
        except GuiError as exc:
            hint = " Nix can fetch them on first use." if "needs " in str(exc) and shutil.which("nix") else ""
            lines.append(f"GUI capture: {exc}{hint}")
        from .manager import work_root

        lines.append(f"Work folder: {work_root()}")
        if manager.sessions:
            lines.append("Sessions:")
            for name, s in manager.sessions.items():
                state = "running" if s.alive else "stopped"
                lines.append(f"- {name}: {s.mode}, {state}, Vivado {s.version}, {s.commands} command(s), log {s.log}")
        else:
            lines.append("No sessions running.")
        return "\n".join(lines)

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def start_session(
        name: SessionName = "default",
        gui: Annotated[
            bool, Field(description="Start the Vivado GUI (needed for schematics and waveform views).")
        ] = False,
        visible: Annotated[
            bool,
            Field(description="With gui: open the window on the user's own display instead of a hidden one."),
        ] = False,
        working_dir: Annotated[
            str | None, Field(description="Vivado's working folder (where .Xil and runs go).")
        ] = None,
    ) -> str:
        """Start a persistent Vivado process. Other tools start sessions on demand; use this for a GUI
        session the user can watch (gui=true, visible=true) or to pick the working folder."""
        cwd = _resolve(working_dir) if working_dir else None
        session = await asyncio.to_thread(manager.start, name, gui, visible, cwd)
        where = " on the user's display" if visible else (" on a private display" if gui else "")
        return f"Started {session.mode} session {name!r}{where}: Vivado {session.version}, working folder {session.cwd}"

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def stop_session(name: SessionName = "default") -> str:
        """Stop a Vivado session and free its memory (each one holds 1-3 GB)."""
        stopped = await asyncio.to_thread(manager.stop, name)
        return f"Stopped session {name!r}." if stopped else f"No session named {name!r}."

    @tool(annotations=ARBITRARY)
    @_guard
    async def run_tcl(
        script: Annotated[str, Field(description="Vivado Tcl to evaluate at global level, e.g. 'report_utilization'.")],
        session: SessionName = "default",
        timeout_s: Timeout = 600,
        max_chars: Annotated[int, Field(ge=500, le=200000)] = 20000,
    ) -> str:
        """Run Tcl in a persistent Vivado session and return its result and console output.

        State carries over between calls (open projects, designs, variables). A batch session starts
        automatically. Commands that print to the console (report_*) are captured; for long reports
        prefer `report_x -return_string` or `-file`."""
        s = await ensure(session, gui=session == "gui")
        result = await run_in(s, script, timeout_s)
        return result.describe(max_chars)

    # -------------------------------------------------------------- sources

    @tool(annotations=READ_ONLY)
    @_guard
    async def inspect_hdl(sources: Sources) -> str:
        """List the design units in HDL sources: entities/modules with ports, packages, instances,
        which units look like testbenches, top-level candidates and a compile order. No Vivado needed."""
        paths = hdl.expand_sources(sources)
        if not paths:
            raise ToolError("No HDL files found")
        catalog = Catalog.from_paths(paths)
        lines = [f"{len(paths)} file(s)."]
        tops = {t.lower() for t in catalog.tops()}
        for info in catalog.files:
            lines.append(f"\n{info.path} ({info.lang})")
            for package in info.packages:
                lines.append(f"  package {package}")
            for unit in info.entities:
                tags = []
                if catalog.is_testbench(unit):
                    tags.append("testbench")
                if unit.lower() in tops:
                    tags.append("top")
                lines.append(
                    f"  {'entity' if info.lang == 'vhdl' else 'module'} {unit}"
                    + (f" [{', '.join(tags)}]" if tags else "")
                )
                try:
                    ports = hdl.ports_of(info, unit)
                except HdlError as exc:
                    lines.append(f"    ports: could not parse ({exc})")
                    ports = []
                for port in ports:
                    lines.append(f"    {port.describe()}")
            for inst in info.instances:
                mapping = ", ".join(f"{k}=>{v}" for k, v in list(inst.port_map.items())[:12])
                lines.append(f"  instance {inst.label}: {inst.unit}" + (f" ({mapping})" if mapping else ""))
            if info.uses:
                lines.append(f"  uses: {', '.join(info.uses)}")
        lines.append("\nCompile order: " + ", ".join(p.name for p in catalog.order()))
        benches = [t for t in catalog.tops() if catalog.is_testbench(t)]
        if benches:
            lines.append("Testbenches: " + ", ".join(benches))
        designs = [t for t in catalog.tops() if not catalog.is_testbench(t)]
        if designs:
            lines.append("Synthesis top candidates: " + ", ".join(designs))
        if catalog.duplicates:
            lines.append("Duplicate declarations:\n  " + "\n  ".join(catalog.duplicates))
        return "\n".join(lines)

    def pick_sources(sources: list[str], top: str | None, want_testbench: bool) -> tuple[list[Path], str, Catalog]:
        paths = hdl.expand_sources(sources)
        if not paths:
            raise ToolError("No HDL files found in sources")
        catalog = Catalog.from_paths(paths)
        if top is None:
            tops = catalog.tops()
            candidates = [t for t in tops if catalog.is_testbench(t) == want_testbench]
            if len(candidates) != 1:
                kind = "testbench" if want_testbench else "design top"
                raise ToolError(
                    f"Could not choose a {kind} automatically; candidates: {', '.join(candidates or tops) or 'none'}. "
                    "Pass top."
                )
            top = candidates[0]
        catalog.file_for(top)
        top = next(u for f in catalog.files for u in f.entities if u.lower() == top.lower())
        return catalog.closure(top), top, catalog

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def check_syntax(
        sources: Sources,
        vhdl2008: Annotated[bool, Field(description="Compile VHDL as VHDL-2008.")] = False,
    ) -> str:
        """Compile HDL with xvhdl/xvlog and report errors and warnings with file:line. Fast; no session."""
        paths = hdl.expand_sources(sources)
        if not paths:
            raise ToolError("No HDL files found")
        ordered = Catalog.from_paths(paths).order()
        work = new_work_dir("check")
        steps = await asyncio.to_thread(compile_sources, manager.toolchain, ordered, work, vhdl2008, 600)
        from .simulate import _dedupe, parse_diagnostics

        diags = _dedupe(parse_diagnostics("\n".join(s.log for s in steps)))
        errors = [d for d in diags if d.severity in ("ERROR", "CRITICAL WARNING")]
        warnings = [d for d in diags if d.severity == "WARNING"]
        ok = all(s.returncode == 0 for s in steps) and not errors
        lines = [f"{'OK' if ok else 'FAILED'}: compiled {len(ordered)} file(s): {', '.join(p.name for p in ordered)}"]
        lines += [d.describe() for d in errors]
        lines += [d.describe() for d in warnings[:40]]
        if not ok and not errors:
            lines.append(clip("\n".join(s.log for s in steps), 4000))
        return "\n".join(lines)

    # ----------------------------------------------------------- simulation

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def simulate_hdl(
        sources: Sources,
        top: Annotated[
            str | None, Field(description="Testbench entity/module. Found automatically if there is one.")
        ] = None,
        runtime: Annotated[
            str | None,
            Field(
                description="Simulated time, e.g. '500 ns' or '2 us'; 'all' runs until the testbench stops. "
                "Default: inferred from the testbench's waits, else 'all'."
            ),
        ] = None,
        vhdl2008: bool = False,
        generics: Annotated[dict[str, str] | None, Field(description="Top-level generics/parameters.")] = None,
        defines: Annotated[list[str] | None, Field(description="Verilog defines, NAME or NAME=VALUE.")] = None,
        work_dir: Annotated[
            str | None, Field(description="Folder for logs and traces (default: a new cache folder).")
        ] = None,
        timeout_s: Timeout = 900,
    ) -> str:
        """Simulate a testbench with XSim (compile, elaborate, run). Returns errors with file:line, the
        testbench's report/assert/$display output, final values of the top-level signals, and the paths
        of the VCD (for read_waveform/measure_timing) and WDB (for capture_waveform)."""
        ordered, top_name, _ = pick_sources(sources, top, want_testbench=True)
        work = _work_dir(work_dir, f"sim-{top_name}")
        result = await asyncio.to_thread(
            simulate,
            manager.toolchain,
            ordered,
            top_name,
            work,
            runtime,
            vhdl2008,
            generics,
            True,
            timeout_s,
            defines,
        )
        text = result.summary()
        if result.vcd:
            try:
                trace = load_trace(str(result.vcd))
                top_signals = trace.top_level()[:40]
                values = ", ".join(
                    f"{s.name}={waves.format_value(s.value_at(trace.end_ns), 'bin', s.width)}" for s in top_signals
                )
                text += f"\nFinal values at {fmt_ns(trace.end_ns)}: {values}"
            except waves.WaveError as exc:
                text += f"\n(Could not read the VCD: {exc})"
        return text

    def load_trace(vcd: str) -> waves.Trace:
        path = _resolve(vcd)
        if path.is_dir():
            found = sorted(path.glob("*.vcd"))
            if len(found) != 1:
                raise ToolError(f"{path} holds {len(found)} VCD files; pass one")
            path = found[0]
        trace = waves.parse_vcd(path)
        # A VCD ends at its last value change; simulate_hdl's log knows when the run really stopped.
        log = path.parent / "simulate.log"
        if log.exists():
            stopped = END_MARKER.search(log.read_text(errors="replace"))
            if stopped:
                try:
                    trace.end_ns = max(trace.end_ns, parse_time(stopped.group(1)))
                except HdlError:
                    pass
        return trace

    @tool(annotations=READ_ONLY)
    @_guard
    async def read_waveform(
        vcd: Annotated[str, Field(description="VCD file from simulate_hdl (or its work folder).")],
        signals: Annotated[
            list[str] | None,
            Field(description="Signal names or paths (/tb/uut/q). Default: the testbench's top-level signals."),
        ] = None,
        start: Annotated[str | None, Field(description="Window start, e.g. '0 ns'.")] = None,
        end: Annotated[str | None, Field(description="Window end, e.g. '200 ns'. Default: end of trace.")] = None,
        at: Annotated[list[str] | None, Field(description="Instead of a change table, values at these times.")] = None,
        radix: Radix = "bin",
        list_signals: Annotated[bool, Field(description="Only list the signals in the trace.")] = False,
        scope: Annotated[str | None, Field(description="With list_signals: only paths under this scope.")] = None,
        max_rows: Annotated[int, Field(ge=10, le=5000)] = 200,
    ) -> str:
        """Read a VCD trace as text: a table of value changes over a time window, values at given
        times, or the list of signals. Lets you check simulation behaviour without a GUI."""
        trace = await asyncio.to_thread(load_trace, vcd)
        if list_signals:
            if scope:
                prefix = "/" + scope.strip("/").replace(".", "/").lower()
                trace = waves.Trace(
                    {p: s for p, s in trace.signals.items() if p.lower().startswith(prefix)},
                    trace.end_ns,
                    trace.timescale_ns,
                )
            return waves.signal_list(trace)
        chosen = [trace.find(name) for name in signals] if signals else trace.top_level()[:40]
        if at:
            return waves.values_at(trace, chosen, [parse_time(t) for t in at], radix)
        start_ns = parse_time(start) if start else 0.0
        end_ns = parse_time(end) if end else trace.end_ns
        if end_ns < start_ns:
            raise ToolError("end is before start")
        return waves.change_table(trace, chosen, start_ns, end_ns, radix, max_rows)

    @tool(annotations=READ_ONLY)
    @_guard
    async def measure_timing(
        vcd: Annotated[str, Field(description="VCD file from simulate_hdl.")],
        inputs: Annotated[list[str], Field(description="DUT input signals as named in the trace.")],
        outputs: Annotated[list[str], Field(description="DUT output signals as named in the trace.")],
        clocks: Annotated[
            dict[str, Literal["rising_edge", "falling_edge"]] | None,
            Field(description="Clock inputs and their active edge. Default: inputs named clk/clock, rising edge."),
        ] = None,
        radix: Radix = "bin",
    ) -> str:
        """Measure observed propagation delays (input change -> output change) and tabulate settled
        output values for each stimulus. These are simulation observations, not static timing."""
        trace = await asyncio.to_thread(load_trace, vcd)
        ins = [trace.find(n) for n in inputs]
        outs = [trace.find(n) for n in outputs]
        if clocks is None:
            clocks = {
                s.name: "rising_edge"
                for s in ins
                if re.fullmatch(r"(?:clk|clock)(?:_\w+)?|\w*_(?:clk|clock)", s.name, re.I)
            }
        return timing.report(analyse(trace, ins, outs, clocks), radix)

    # ------------------------------------------------------------ synthesis

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def synthesize(
        sources: Sources,
        top: Annotated[str | None, Field(description="Top entity/module. Found automatically if there is one.")] = None,
        part: Annotated[
            str | None, Field(description="FPGA part, e.g. xc7a35tcpg236-1. Default: an installed part.")
        ] = None,
        constraints: Annotated[list[str] | None, Field(description="XDC (or Tcl) constraint files.")] = None,
        vhdl2008: bool = False,
        generics: dict[str, str] | None = None,
        out_of_context: Annotated[
            bool, Field(description="Synthesize without I/O buffers (no pin constraints needed).")
        ] = False,
        extra_options: Annotated[
            str | None, Field(description="Extra synth_design options, e.g. '-flatten_hierarchy none'.")
        ] = None,
        session: SessionName = "default",
        work_dir: str | None = None,
        timeout_s: Timeout = 3600,
    ) -> str:
        """Synthesize in a persistent session (non-project flow). Replaces any design open in that session,
        leaves the synthesized design open for implement/report/run_tcl, and writes post_synth.dcp."""
        ordered, top_name, catalog = pick_sources(sources, top, want_testbench=False)
        xdc = [_resolve(c) for c in constraints or []]
        for c in xdc:
            if not c.is_file():
                raise ToolError(f"Constraint file not found: {c}")
        s = await ensure(session)
        chosen_part = part or await asyncio.to_thread(manager.default_part, s)
        work = _work_dir(work_dir, f"synth-{top_name}")
        options = [f"-top {_tcl_word(top_name)}", f"-part {_tcl_word(chosen_part)}"]
        for k, v in (generics or {}).items():
            options.append(f"-generic {_tcl_word(f'{k}={v}')}")
        if out_of_context:
            options.append("-mode out_of_context")
        if extra_options:
            options.append(extra_options)
        script = "\n".join(
            [
                "catch {close_design}",
                "catch {close_project}",
                f"create_project -in_memory -part {_tcl_word(chosen_part)}",
                *_read_commands(ordered, xdc, vhdl2008),
                "synth_design " + " ".join(options),
                f"write_checkpoint -force {_tcl_word(work / 'post_synth.dcp')}",
                f"report_utilization -file {_tcl_word(work / 'utilization_synth.rpt')}",
                f"report_timing_summary -max_paths 10 -file {_tcl_word(work / 'timing_synth.rpt')}",
            ]
        )
        result = await run_in(s, script, timeout_s)
        lines = [
            f"Synthesis of {top_name} for {chosen_part} {'succeeded' if result.ok else 'FAILED'} "
            f"in {result.seconds:.0f} s.",
            "Sources: " + ", ".join(p.name for p in ordered),
        ]
        if not result.ok:
            lines.append(f"Tcl error: {result.result}")
        lines.append(_message_summary(result))
        if result.ok:
            lines.append(reports.utilization_summary((work / "utilization_synth.rpt").read_text(errors="replace")))
            if xdc:
                lines.append(reports.timing_line((work / "timing_synth.rpt").read_text(errors="replace"), "estimated"))
            lines.append(f"Checkpoint and reports: {work}")
            lines.append(f"The design stays open in session {session!r}: next, implement or report.")
        return "\n".join(lines)

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def implement(
        bitstream: Annotated[bool, Field(description="Also write a .bit file.")] = False,
        phys_opt: Annotated[bool, Field(description="Run phys_opt_design after placement.")] = False,
        checkpoint: Annotated[
            str | None, Field(description="Open this .dcp first instead of using the open design.")
        ] = None,
        session: SessionName = "default",
        work_dir: str | None = None,
        timeout_s: Timeout = 7200,
    ) -> str:
        """Place and route the design open in a session (after synthesize), report timing and
        utilization, and optionally write a bitstream."""
        s = await ensure(session)
        if checkpoint:
            _check(
                await run_in(s, f"catch {{close_design}}\nopen_checkpoint {_tcl_word(_resolve(checkpoint))}", 1800),
                "open_checkpoint",
            )
        top = await run_in(s, "get_property TOP [current_design]", 60)
        if not top.ok:
            raise ToolError("No design is open in this session. Run synthesize first, or pass checkpoint.")
        name = top.result.strip() or "design"
        work = _work_dir(work_dir, f"impl-{name}")
        bit = work / f"{name}.bit"
        steps = ["opt_design", "place_design"] + (["phys_opt_design"] if phys_opt else []) + ["route_design"]
        script = "\n".join(
            [
                *steps,
                f"write_checkpoint -force {_tcl_word(work / 'post_route.dcp')}",
                f"report_timing_summary -max_paths 10 -file {_tcl_word(work / 'timing.rpt')}",
                f"report_utilization -file {_tcl_word(work / 'utilization.rpt')}",
                f"report_drc -file {_tcl_word(work / 'drc.rpt')}",
                f"report_power -file {_tcl_word(work / 'power.rpt')}",
                *([f"write_bitstream -force {_tcl_word(bit)}"] if bitstream else []),
            ]
        )
        result = await run_in(s, script, timeout_s)
        lines = [f"Implementation of {name} {'succeeded' if result.ok else 'FAILED'} in {result.seconds:.0f} s."]
        if not result.ok:
            lines.append(f"Tcl error: {result.result}")
        lines.append(_message_summary(result))
        if (work / "timing.rpt").exists():
            lines.append(reports.timing_line((work / "timing.rpt").read_text(errors="replace"), "post-route"))
        if (work / "utilization.rpt").exists():
            lines.append(reports.utilization_summary((work / "utilization.rpt").read_text(errors="replace")))
        if (work / "power.rpt").exists():
            power = reports.power_line((work / "power.rpt").read_text(errors="replace"))
            if power:
                lines.append(power)
        if bitstream and bit.exists():
            lines.append(f"Bitstream: {bit}")
        lines.append(f"Checkpoint and reports: {work}")
        return "\n".join(lines)

    @tool(annotations=READ_ONLY)
    @_guard
    async def report(
        kind: Annotated[
            Literal[
                "timing_summary",
                "timing_paths",
                "utilization",
                "utilization_hierarchical",
                "power",
                "drc",
                "methodology",
                "clocks",
                "clock_interaction",
                "io",
                "control_sets",
                "messages",
            ],
            Field(description="Which report to run on the design open in the session."),
        ],
        session: SessionName = "default",
        max_chars: Annotated[int, Field(ge=1000, le=200000)] = 30000,
    ) -> str:
        """Run a Vivado report on the design open in a session and return its text."""
        commands = {
            "timing_summary": "report_timing_summary -max_paths 10 -return_string",
            "timing_paths": "report_timing -max_paths 20 -nworst 1 -sort_by group -return_string",
            "utilization": "report_utilization -return_string",
            "utilization_hierarchical": "report_utilization -hierarchical -return_string",
            "power": "report_power -return_string",
            "drc": "report_drc -return_string",
            "methodology": "report_methodology -return_string",
            "clocks": "report_clocks -return_string",
            "clock_interaction": "report_clock_interaction -return_string",
            "io": "report_io -return_string",
            "control_sets": "report_control_sets -return_string",
        }
        s = await ensure(session)
        if kind == "messages":
            log = s.log.read_text(errors="replace") if s.log.exists() else ""
            from .simulate import _dedupe, parse_diagnostics

            diags = [d for d in _dedupe(parse_diagnostics(log)) if d.severity != "INFO"]
            return f"{len(diags)} warning/error message(s) in session {session!r}:\n" + clip(
                "\n".join(d.describe() for d in diags), max_chars
            )
        result = _check(await run_in(s, commands[kind], 1800), f"report {kind}")
        return clip(result.result or result.output, max_chars)

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def run_project(
        project: Annotated[str, Field(description="Path to an existing .xpr project.")],
        step: Annotated[
            Literal["synthesis", "implementation", "bitstream"],
            Field(description="How far to run. Earlier steps run as needed."),
        ] = "synthesis",
        reset: Annotated[bool, Field(description="Reset the runs first so they rerun from scratch.")] = True,
        jobs: Annotated[int, Field(ge=1, le=64)] = 4,
        session: SessionName = "default",
        timeout_s: Timeout = 14400,
    ) -> str:
        """Run an existing Vivado project's synthesis/implementation runs (project mode) and summarise
        the result: run status, errors and critical warnings from the run logs, timing and utilization."""
        xpr = _resolve(project)
        if not xpr.is_file():
            raise ToolError(f"Project not found: {xpr}")
        s = await ensure(session)
        target = "synth_1" if step == "synthesis" else "impl_1"
        launch = f"launch_runs {target} -jobs {jobs}" + (" -to_step write_bitstream" if step == "bitstream" else "")
        script = "\n".join(
            [
                "if {[catch {current_project}] || "
                f"[get_property DIRECTORY [current_project]] ne {_tcl_word(xpr.parent)}}} {{",
                "  catch {close_project}",
                f"  open_project {_tcl_word(xpr)}",
                "}",
                *(["reset_run synth_1"] if reset else []),
                *(["reset_run impl_1"] if reset and target == "impl_1" else []),
                launch,
                f"wait_on_run {target}",
                "set out {}",
                "foreach r [get_runs] {",
                "  set fields [list $r [get_property STATUS $r] [get_property PROGRESS $r]"
                " [get_property DIRECTORY $r]]",
                '  lappend out [join $fields "\\t"]',
                "}",
                'join $out "\\n"',
            ]
        )
        result = await run_in(s, script, timeout_s)
        if not result.ok:
            raise ToolError(f"Could not run the project: {result.result}\n{clip(result.output, 6000)}")
        lines = [f"Project {xpr.name}, step {step}:"]
        run_dirs = {}
        for entry in result.result.splitlines():
            fields = entry.split("\t")
            if len(fields) == 4:
                run, status, progress, directory = fields
                run_dirs[run] = Path(directory)
                lines.append(f"- {run}: {status} ({progress})")
        for run in ("synth_1", "impl_1"):
            directory = run_dirs.get(run)
            log = directory / "runme.log" if directory else None
            if log and log.exists():
                from .simulate import _dedupe, parse_diagnostics

                diags = [
                    d
                    for d in _dedupe(parse_diagnostics(log.read_text(errors="replace")))
                    if d.severity in ("ERROR", "CRITICAL WARNING")
                ]
                if diags:
                    lines.append(f"{run} errors/critical warnings:")
                    lines += ["  " + d.describe() for d in diags[:30]]
        impl = run_dirs.get("impl_1")
        if target == "impl_1" and impl:
            timing = next(iter(sorted(impl.glob("*_timing_summary_routed.rpt"))), None)
            if timing:
                lines.append(reports.timing_line(timing.read_text(errors="replace"), "post-route"))
            util = next(iter(sorted(impl.glob("*_utilization_placed.rpt"))), None)
            if util:
                lines.append(reports.utilization_summary(util.read_text(errors="replace")))
            bits = sorted(impl.glob("*.bit"))
            if bits:
                lines.append(f"Bitstream: {bits[0]}")
        elif run_dirs.get("synth_1"):
            util = next(iter(sorted(run_dirs["synth_1"].glob("*_utilization_synth.rpt"))), None)
            if util:
                lines.append(reports.utilization_summary(util.read_text(errors="replace")))
        lines.append(f"The project stays open in session {session!r}.")
        return "\n".join(lines)

    @tool(annotations=HARDWARE)
    @_guard
    async def program_device(
        bitstream: Annotated[str, Field(description="The .bit file to load.")],
        device: Annotated[
            str | None, Field(description="Device name pattern, e.g. 'xc7a35t*'. Default: the first FPGA.")
        ] = None,
        probes: Annotated[str | None, Field(description="Optional .ltx debug probes file.")] = None,
        hw_server: Annotated[
            str | None, Field(description="hw_server URL, e.g. 'remotehost:3121'. Default: local.")
        ] = None,
        session: SessionName = "default",
        timeout_s: Timeout = 600,
    ) -> str:
        """Program a connected FPGA board over JTAG with a bitstream (Vivado hardware manager).
        This changes the board's configuration; ask the user before using it."""
        bit = _resolve(bitstream)
        if not bit.is_file():
            raise ToolError(f"Bitstream not found: {bit}")
        s = await ensure(session)
        pattern = device or "xc*"
        script = "\n".join(
            [
                "open_hw_manager",
                "catch {disconnect_hw_server}",
                f"connect_hw_server -allow_non_jtag{' -url ' + _tcl_word(hw_server) if hw_server else ''}",
                "open_hw_target",
                f"set dev [lindex [get_hw_devices {_tcl_word(pattern)}] 0]",
                'if {$dev eq ""} { error "No hardware device matches the pattern. Found: [get_hw_devices]" }',
                "current_hw_device $dev",
                "refresh_hw_device -update_hw_probes false $dev",
                f"set_property PROGRAM.FILE {_tcl_word(bit)} $dev",
                *([f"set_property PROBES.FILE {_tcl_word(_resolve(probes))} $dev"] if probes else []),
                "program_hw_devices $dev",
                "refresh_hw_device $dev",
                'set result "Programmed $dev"',
                "close_hw_target",
                "disconnect_hw_server",
                "set result",
            ]
        )
        result = await run_in(s, script, timeout_s)
        if not result.ok:
            raise ToolError(f"Programming failed: {result.result}\n{clip(result.output, 4000)}")
        return f"{result.result} with {bit.name}."

    # ------------------------------------------------------------------ GUI

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def export_schematic(
        sources: Sources,
        top: Annotated[
            str | None, Field(description="Entity/module to draw. Found automatically if there is one.")
        ] = None,
        output: Annotated[str | None, Field(description="PDF path. Default: <work folder>/<top>_schematic.pdf")] = None,
        part: str | None = None,
        vhdl2008: bool = False,
        flatten: Annotated[bool, Field(description="Show every hierarchy level expanded.")] = True,
        preview: Annotated[bool, Field(description="Return a PNG preview of the first page.")] = True,
        session: SessionName = "gui",
        timeout_s: Timeout = 1800,
    ) -> list[TextContent | ImageContent]:
        """Elaborate the RTL and export Vivado's native schematic as a PDF, with an image preview.
        Uses a hidden GUI session (Linux, Xvfb)."""
        ordered, top_name, _ = pick_sources(sources, top, want_testbench=False)
        s = await ensure(session, gui=True)
        chosen_part = part or await asyncio.to_thread(manager.default_part, s)
        out = _resolve(output) if output else new_work_dir(f"schematic-{top_name}") / f"{top_name}_schematic.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        nets = "[get_nets -hierarchical]" if flatten else "[get_nets]"
        script = "\n".join(
            [
                "catch {close_design}",
                "catch {close_project}",
                f"create_project -in_memory -part {_tcl_word(chosen_part)}",
                *_read_commands(ordered, [], vhdl2008),
                f"synth_design -rtl -rtl_skip_mlo -top {_tcl_word(top_name)}",
                f"set objs {nets}",
                "if {[llength $objs] == 0} { set objs [concat [get_cells] [get_ports]] }",
                "show_schematic -name vivado_mcp_schematic $objs",
                "write_schematic -force -format pdf -scope all -name vivado_mcp_schematic " + _tcl_word(out),
            ]
        )
        result = _check(await run_in(s, script, timeout_s), "Schematic export")
        if not out.exists():
            raise ToolError(f"Vivado did not write {out}\n{clip(result.output, 3000)}")
        content: list[TextContent | ImageContent] = [
            TextContent(type="text", text=f"Schematic of {top_name} ({chosen_part}): {out}")
        ]
        if preview:
            png = await asyncio.to_thread(reports.pdf_preview, out)
            if png:
                content.append(_png(png))
        return content

    @tool(annotations=LOCAL_WRITE)
    @_guard
    async def capture_waveform(
        wdb: Annotated[str, Field(description="Waveform database (.wdb) from simulate_hdl, or its work folder.")],
        signals: Annotated[
            list[str] | None, Field(description="Signals to show. Default: the testbench's top-level signals.")
        ] = None,
        start: Annotated[str | None, Field(description="View start, e.g. '0 ns'.")] = None,
        end: Annotated[str | None, Field(description="View end. Default: end of simulation.")] = None,
        radix: Radix = "bin",
        output: Annotated[str | None, Field(description="PNG path. Default: next to the .wdb.")] = None,
        session: SessionName = "gui",
        timeout_s: Timeout = 600,
    ) -> list[TextContent | ImageContent]:
        """Screenshot Vivado's own waveform viewer for a finished simulation, zoomed to a time window.
        Uses a hidden GUI session (Linux, Xvfb). For values as text, read_waveform is faster."""
        path = _resolve(wdb)
        if path.is_dir():
            found = sorted(path.glob("*.wdb"))
            if len(found) != 1:
                raise ToolError(f"{path} holds {len(found)} .wdb files; pass one")
            path = found[0]
        if not path.is_file():
            raise ToolError(f"Waveform database not found: {path}")
        vcds = sorted(path.parent.glob("*.vcd"))
        if not vcds:
            raise ToolError(
                "capture_waveform needs the VCD that simulate_hdl writes next to the .wdb (for signal names)"
            )
        trace = await asyncio.to_thread(load_trace, str(vcds[0]))
        chosen = [trace.find(n) for n in signals] if signals else trace.top_level()[:60]
        if not chosen:
            raise ToolError("No signals to show")
        top = chosen[0].path.strip("/").split("/")[0]
        start_ns = parse_time(start) if start else 0.0
        end_ns = parse_time(end) if end else trace.end_ns
        if not 0 <= start_ns < end_ns:
            raise ToolError("Need 0 <= start < end")
        out = (
            _resolve(output)
            if output
            else path.parent / f"{top}_{fmt_ns(start_ns)}-{fmt_ns(end_ns)}.png".replace(" ", "")
        )
        s = await ensure(session, gui=True)
        png = await asyncio.to_thread(
            _capture_waveform,
            s,
            path,
            top,
            [(c.path, c.width) for c in chosen],
            start_ns,
            end_ns,
            radix,
            out,
            timeout_s,
        )
        return [
            TextContent(type="text", text=f"Waveform {fmt_ns(start_ns)} to {fmt_ns(end_ns)} of {top}: {out}"),
            _png(png),
        ]

    @tool(annotations=READ_ONLY)
    @_guard
    async def screenshot(session: SessionName = "gui") -> list[TextContent | ImageContent]:
        """Screenshot the Vivado window of a GUI session, to see what the GUI currently shows."""
        s = manager.get(session)
        display = s.extras.get("display")
        if display is None:
            raise ToolError(f"Session {session!r} has no GUI")
        window = await asyncio.to_thread(display.vivado_window)
        out = s.dir / f"screenshot-{int(time.time())}.png"
        await asyncio.to_thread(display.screenshot, window, out)
        return [TextContent(type="text", text=f"Screenshot: {out}"), _png(out.read_bytes())]

    return mcp


def _capture_waveform(
    s: VivadoSession,
    wdb: Path,
    top: str,
    signals: list[tuple[str, int]],
    start_ns: float,
    end_ns: float,
    radix: str,
    out: Path,
    timeout: float,
) -> bytes:
    from PIL import Image

    display = s.extras["display"]
    if s.extras.get("wdb") != str(wdb):
        script = f"catch {{close_sim -force -quiet}}\nopen_wave_database {_tcl_word(wdb)}"
        _check(s.run(script, timeout), "open_wave_database")
        s.extras["wdb"] = str(wdb)
    window = display.vivado_window()
    x, y, w, h = display.maximize(window)
    config = s.dir / "view.wcfg"
    saved = s.dir / "view_saved.wcfg"
    requested_end = end_ns
    # Vivado may resize the pane after loading the config; read the range back and correct.
    for _ in range(5):
        config.write_text(wave_config(wdb, top, signals, start_ns, requested_end, radix), encoding="utf-8")
        _check(
            s.run(
                f"foreach c [get_wave_configs] {{close_wave_config -force $c}}\nopen_wave_config {_tcl_word(config)}",
                timeout,
            ),
            "open_wave_config",
        )
        time.sleep(0.8)  # let the GUI lay the pane out; a Tcl 'after' would block its event loop
        _check(s.run(f"save_wave_config {_tcl_word(saved)}", timeout), "save_wave_config")
        shown_start, shown_end = zoom_range(saved)
        if abs(shown_end - end_ns) < max(0.01, (end_ns - start_ns) * 0.002) or shown_end <= shown_start:
            break
        requested_end = start_ns + (requested_end - start_ns) * (end_ns - start_ns) / (shown_end - shown_start)
    shot = s.dir / "wave_screen.png"
    image = None
    for _ in range(40):  # wait for the trace history to paint
        display.screenshot(window, shot)
        image = Image.open(shot).convert("RGB")
        if trace_pixels(image) >= 100:
            break
        time.sleep(0.25)
    assert image is not None
    try:
        left, top_y, right, bottom = canvas_bounds(image)
        import xml.etree.ElementTree as ET

        widths = ET.parse(saved).getroot().find("column_width_setting")
        name_w = int(widths.find("NameColumnWidth").get("column_width")) if widths is not None else 160
        value_w = int(widths.find("ValueColumnWidth").get("column_width")) if widths is not None else 110
        crop = (
            max(0, left - name_w - value_w - 8),
            max(0, top_y - 70),
            min(image.width, right + 10),
            min(image.height, bottom + 14),
        )
        image = image.crop(crop)
    except GuiError:
        pass  # no canvas found: return the whole window so the caller can see why
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    return out.read_bytes()
