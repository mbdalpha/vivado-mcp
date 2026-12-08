"""Batch simulation with Vivado's simulator: xvhdl/xvlog -> xelab -> xsim."""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .hdl import Catalog, fmt_ns, infer_runtime, language, parse_time, read_text
from .procs import kill_tree, popen_group_kwargs
from .toolchain import Toolchain

MESSAGE = re.compile(r"^(ERROR|CRITICAL WARNING|WARNING|INFO):\s*\[([^\]]+)\]\s*(.*)$")
LOCATION = re.compile(r"\[([^\[\]]+?\.(?:vhdl?|s?v|svh|vh|xdc|sdc|tcl)):(\d+)\]\s*$", re.I)
# XSim prints VHDL report/assert and Verilog $display severity lines like "Error: ... Time: 10 ns ..."
SIM_SEVERITY = re.compile(r"^(Note|Warning|Error|Failure|Fatal|Info):\s*(.*)$")


END_MARKER = re.compile(r"^VIVADO_MCP_SIM_END\s+(.+)$", re.M)
# Warnings about the host environment that say nothing about the design.
NOISE_IDS = {"XSIM 43-3431"}


class SimulationError(RuntimeError):
    pass


@dataclass
class Diagnostic:
    severity: str
    id: str
    text: str
    file: str | None = None
    line: int | None = None

    def describe(self) -> str:
        where = f"{self.file}:{self.line}: " if self.file else ""
        return f"{self.severity} [{self.id}] {where}{self.text}"


def parse_diagnostics(log: str) -> list[Diagnostic]:
    found = []
    for line in log.splitlines():
        match = MESSAGE.match(line.strip())
        if not match:
            continue
        severity, ident, text = match.groups()
        if ident in NOISE_IDS:
            continue
        location = LOCATION.search(text)
        file = line_no = None
        if location:
            file, line_no = location.group(1), int(location.group(2))
            text = text[: location.start()].rstrip()
        found.append(Diagnostic(severity, ident, text, file, line_no))
    return found


@dataclass
class Step:
    name: str
    command: list[str]
    returncode: int | None
    seconds: float
    log: str


@dataclass
class SimResult:
    ok: bool
    failed_step: str | None
    steps: list[Step]
    diagnostics: list[Diagnostic]
    sim_messages: list[str]
    work_dir: Path
    vcd: Path | None
    wdb: Path | None
    snapshot: str
    top: str
    runtime: str
    sources: list[Path] = field(default_factory=list)
    stopped_early: str | None = None

    def summary(self, max_messages: int = 60) -> str:
        lines = []
        state = "succeeded" if self.ok else f"FAILED during {self.failed_step}"
        lines.append(f"Simulation of {self.top} {state}. Runtime: {self.runtime}.")
        lines.append("Compile order: " + ", ".join(p.name for p in self.sources))
        errors = [d for d in self.diagnostics if d.severity in ("ERROR", "CRITICAL WARNING")]
        warnings = [d for d in self.diagnostics if d.severity == "WARNING"]
        if errors:
            lines.append(f"{len(errors)} error(s):")
            lines += ["  " + d.describe() for d in errors[:max_messages]]
        if warnings:
            lines.append(f"{len(warnings)} warning(s):")
            lines += ["  " + d.describe() for d in warnings[:20]]
            if len(warnings) > 20:
                lines.append(f"  ... {len(warnings) - 20} more")
        if self.sim_messages:
            lines.append(f"Simulator output ({len(self.sim_messages)} report/assert line(s)):")
            shown = self.sim_messages[:max_messages]
            lines += ["  " + m for m in shown]
            if len(self.sim_messages) > len(shown):
                lines.append(f"  ... {len(self.sim_messages) - len(shown)} more in {self.work_dir / 'simulate.log'}")
        if self.stopped_early:
            lines.append(self.stopped_early)
        if self.vcd and self.vcd.exists():
            lines.append(f"VCD trace: {self.vcd}")
        if self.wdb and self.wdb.exists():
            lines.append(f"Waveform database (for capture_waveform): {self.wdb}")
        lines.append(f"Work folder with logs: {self.work_dir}")
        if not self.ok and not errors:
            failing = next((s for s in self.steps if s.name == self.failed_step), None)
            if failing:
                tail = "\n".join(failing.log.strip().splitlines()[-30:])
                lines.append(f"Last lines of the {failing.name} log:\n{tail}")
        return "\n".join(lines)


def _run(command: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None) -> tuple[int | None, str]:
    """Run a tool in its own process group so a timeout can stop all of it."""
    kwargs = popen_group_kwargs()
    try:
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            **kwargs,
        )
    except OSError as exc:
        return 127, f"Could not start {command[0]}: {exc}"
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        out, _ = proc.communicate()
        return None, (out or "") + f"\nStopped after the {timeout:g} s timeout."


def _prj_line(path: Path, vhdl2008: bool) -> str:
    lang = language(path)
    kind = ("vhdl2008" if vhdl2008 else "vhdl") if lang == "vhdl" else lang  # verilog | sv
    return f'{kind} xil_defaultlib "{path.as_posix()}"'


def _tcl_path(path: Path) -> str:
    text = path.as_posix()
    if "{" in text or "}" in text:
        raise SimulationError(f"Path contains a brace, which Tcl cannot quote: {text}")
    return "{" + text + "}"


def compile_sources(
    tc: Toolchain,
    sources: list[Path],
    work: Path,
    vhdl2008: bool = False,
    timeout: float = 600,
    defines: list[str] | None = None,
    include_dirs: list[Path] | None = None,
) -> list[Step]:
    """Analyse sources into xil_defaultlib. Returns one step per language family."""
    for path in sources:
        if '"' in str(path):
            raise SimulationError(f"Path contains a double quote: {path}")
    steps = []
    vhdl = [p for p in sources if language(p) == "vhdl"]
    verilog = [p for p in sources if language(p) != "vhdl"]
    if verilog:
        prj = work / "verilog.prj"
        prj.write_text("\n".join(_prj_line(p, vhdl2008) for p in verilog) + "\nnosort\n", encoding="utf-8")
        args = ["--relax", "--prj", prj.name, "--log", "compile_verilog.log"]
        for define in defines or []:
            args += ["-d", define]
        for inc in include_dirs or []:
            args += ["-i", str(inc)]
        steps.append(_step(tc, "xvlog", args, work, timeout, "compile (xvlog)"))
        if steps[-1].returncode != 0:
            return steps
    if vhdl:
        prj = work / "vhdl.prj"
        prj.write_text("\n".join(_prj_line(p, vhdl2008) for p in vhdl) + "\nnosort\n", encoding="utf-8")
        steps.append(
            _step(
                tc,
                "xvhdl",
                ["--relax", "--prj", prj.name, "--log", "compile_vhdl.log"],
                work,
                timeout,
                "compile (xvhdl)",
            )
        )
    return steps


def _step(tc: Toolchain, tool: str, args: list[str], work: Path, timeout: float, name: str) -> Step:
    command = tc.command(tool, args)
    started = time.monotonic()
    code, out = _run(command, work, timeout)
    return Step(name, command, code, time.monotonic() - started, out)


def simulate(
    tc: Toolchain,
    sources: list[Path],
    top: str,
    work: Path,
    runtime: str | float | None = None,
    vhdl2008: bool = False,
    generics: dict[str, str] | None = None,
    write_vcd: bool = True,
    timeout: float = 900,
    defines: list[str] | None = None,
    include_dirs: list[Path] | None = None,
) -> SimResult:
    """Compile, elaborate and run `top`. Sources must already be in compile order."""
    work.mkdir(parents=True, exist_ok=True)
    snapshot = re.sub(r"\W", "_", top) + "_snap"
    vcd = work / f"{top}.vcd"
    wdb = work / f"{snapshot}.wdb"
    for stale in (vcd, wdb):
        stale.unlink(missing_ok=True)
    runtime_text, run_cmd, inferred_note = _runtime(runtime, sources, top)

    steps = compile_sources(tc, sources, work, vhdl2008, timeout, defines, include_dirs)

    def result(ok: bool, failed: str | None, messages: list[str] | None = None, early: str | None = None):
        logs = "\n".join(s.log for s in steps)
        for name in ("compile_vhdl.log", "compile_verilog.log", "elaborate.log", "simulate.log"):
            path = work / name
            if path.exists():
                logs += "\n" + path.read_text(errors="replace")
        diagnostics = _dedupe(parse_diagnostics(logs))
        return SimResult(
            ok,
            failed,
            steps,
            diagnostics,
            messages or [],
            work,
            vcd if vcd.exists() else None,
            wdb if wdb.exists() else None,
            snapshot,
            top,
            runtime_text + inferred_note,
            sources,
            early,
        )

    for step in steps:
        if step.returncode != 0:
            return result(False, step.name)

    elab_args = [
        "--debug",
        "typical",
        "--relax",
        "--mt",
        "auto",
        "-L",
        "xil_defaultlib",
        "-L",
        "unisims_ver",
        "-L",
        "unimacro_ver",
        "-L",
        "secureip",
        "--snapshot",
        snapshot,
        "--log",
        "elaborate.log",
    ]
    for name, value in (generics or {}).items():
        elab_args += ["-generic_top", f"{name}={value}"]
    elab_args.append(f"xil_defaultlib.{top}")
    steps.append(_step(tc, "xelab", elab_args, work, timeout, "elaborate (xelab)"))
    if steps[-1].returncode != 0:
        return result(False, steps[-1].name)

    tcl = work / "run.tcl"
    lines = []
    if write_vcd:
        lines += [f"open_vcd {_tcl_path(vcd)}", "catch {log_vcd [get_objects -r /*]}"]
    lines += ["catch {log_wave -r /}", run_cmd, 'puts "VIVADO_MCP_SIM_END [current_time]"']
    if write_vcd:
        lines.append("close_vcd")
    lines.append("quit")
    tcl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    steps.append(
        _step(
            tc,
            "xsim",
            [snapshot, "-tclbatch", tcl.name, "-wdb", wdb.name, "-log", "simulate.log"],
            work,
            timeout,
            "simulate (xsim)",
        )
    )
    sim = steps[-1]
    log_path = work / "simulate.log"
    sim_log = log_path.read_text(errors="replace") if log_path.exists() else sim.log
    messages = _sim_messages(sim_log)
    end = END_MARKER.search(sim_log)
    early = None
    if end is None:
        early = "The simulator exited without finishing the run command; see simulate.log."
    else:
        stopped = end.group(1).strip()
        runtime_text = f"{runtime_text}, stopped at {stopped}"
        requested = re.fullmatch(r"run ([\d.]+) ns", run_cmd)
        try:
            stopped_ns = parse_time(stopped)
        except ValueError:
            stopped_ns = None
        if requested and stopped_ns is not None and stopped_ns + 1e-6 < float(requested.group(1)):
            early = (
                f"The testbench stopped the simulation at {stopped}, before the requested runtime "
                "($finish, std.env.stop/finish, or a failure-severity assertion)."
            )
    if sim.returncode is None:
        return result(False, sim.name, messages, f"xsim was stopped after {timeout:g} s; pass a shorter runtime.")
    asserts = [m for m in messages if SIM_SEVERITY.match(m) and m.split(":", 1)[0] in ("Error", "Failure", "Fatal")]
    errors = any(d.severity == "ERROR" for d in parse_diagnostics(sim_log))
    if sim.returncode != 0 or errors:
        return result(False, sim.name, messages, early)
    if asserts:
        return result(False, f"testbench checks ({len(asserts)} assertion/error message(s))", messages, early)
    return result(True, None, messages, early)


def _runtime(runtime: str | float | None, sources: list[Path], top: str) -> tuple[str, str, str]:
    if runtime is None or (isinstance(runtime, str) and runtime.strip().lower() in ("", "auto")):
        try:
            text = read_text(Catalog.from_paths(sources).file_for(top).path)
        except Exception:
            text = ""
        inferred = infer_runtime(text) if text else None
        if inferred:
            return fmt_ns(inferred), f"run {inferred:.6f} ns", " (inferred from the testbench's waits)"
        return "run -all", "run -all", " (until the testbench stops; set runtime if it has a free-running clock)"
    if isinstance(runtime, str) and runtime.strip().lower() == "all":
        return "run -all", "run -all", ""
    ns = parse_time(runtime)
    if ns <= 0:
        raise SimulationError("runtime must be positive")
    return fmt_ns(ns), f"run {ns:.6f} ns", ""


def _sim_messages(log: str) -> list[str]:
    """What the testbench printed while running: report/assert, $display, $finish.

    XSim echoes the Tcl it runs as '## ...' lines, so the run output is the text
    between the '## run' echo and the end marker. An assert's 'Time: ...' line is
    folded into the message before it.
    """
    lines = log.splitlines()
    begin = next((i for i, line in enumerate(lines) if line.startswith("## run")), None)
    if begin is None:
        return []
    found: list[str] = []
    for line in lines[begin + 1 :]:
        line = line.rstrip()
        if line.startswith("## ") or END_MARKER.match(line):
            break
        if not line.strip():
            continue
        if line.startswith("Time:") and found:
            found[-1] += f"  ({line.strip()})"
            continue
        found.append(line.strip())
    return found


def _dedupe(items: list[Diagnostic]) -> list[Diagnostic]:
    seen = set()
    out = []
    for d in items:
        key = (d.severity, d.id, d.text, d.file, d.line)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out
