"""Persistent Vivado processes driven through a Tcl request/response folder.

Same idea as auto_vivado's native capture: a boot script polls a folder with
`after`, sources each request and writes the result back. It works the same in
`-mode batch` (the boot script waits in `vwait`) and in `-mode gui` (the GUI
event loop runs the poll). Console output is cut out of Vivado's own log file
between per-request markers, because GUI mode stops writing to stdout once the
window opens.

A heartbeat file guards against orphans: if this server dies, Vivado notices
the heartbeat going stale and exits at its next idle moment.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .procs import group_alive, kill_tree, popen_group_kwargs, wait_group
from .simulate import Diagnostic, parse_diagnostics
from .toolchain import Toolchain

HEARTBEAT_SECONDS = 5
STALE_SECONDS = 90

BOOT_TCL = r"""
set ::vivado_mcp_dir {@DIR@}
set ::vivado_mcp_busy 0
proc ::vivado_mcp_file {name} { return [file join $::vivado_mcp_dir $name] }
proc ::vivado_mcp_poll {} {
  set req [::vivado_mcp_file request.tcl]
  if {!$::vivado_mcp_busy && [file exists $req]} {
    set ::vivado_mcp_busy 1
    set f [open $req r]; fconfigure $f -encoding utf-8
    set id [gets $f]; set script [read $f]; close $f
    file delete -force $req
    puts "@@VIVADO_MCP_BEGIN $id"
    set t0 [clock milliseconds]
    set code [catch {uplevel #0 $script} result options]
    set info ""
    if {$code == 1} { set info [dict get $options -errorinfo] }
    set ms [expr {[clock milliseconds] - $t0}]
    puts "@@VIVADO_MCP_END $id"
    flush stdout
    set tmp [::vivado_mcp_file response.tmp]
    set f [open $tmp w]; fconfigure $f -encoding utf-8
    puts $f $id; puts $f $code; puts $f $ms
    puts $f [string length $result]; puts -nonewline $f $result
    puts -nonewline $f $info
    close $f
    file rename -force $tmp [::vivado_mcp_file response]
    set ::vivado_mcp_busy 0
  }
  set beat [::vivado_mcp_file heartbeat]
  if {[file exists $beat] && [clock seconds] - [file mtime $beat] > @STALE@} {
    puts "vivado-mcp: the controlling server went away; exiting"
    exit 0
  }
  if {[info exists ::vivado_mcp_quit]} { set ::vivado_mcp_done 1; return }
  after 50 ::vivado_mcp_poll
}
set f [open [::vivado_mcp_file ready.tmp] w]
puts $f [version -short]
close $f
file rename -force [::vivado_mcp_file ready.tmp] [::vivado_mcp_file ready]
after 50 ::vivado_mcp_poll
"""


class SessionError(RuntimeError):
    pass


class SessionTimeout(SessionError):
    pass


@dataclass
class TclResult:
    code: int  # Tcl return code: 0 ok, 1 error, 2 return, 3 break, 4 continue
    result: str
    output: str  # console text Vivado logged while the command ran
    error_info: str
    seconds: float

    @property
    def ok(self) -> bool:
        return self.code in (0, 2)

    @property
    def diagnostics(self) -> list[Diagnostic]:
        return parse_diagnostics(self.output)

    def describe(self, max_chars: int = 20000) -> str:
        parts = []
        status = "ok" if self.ok else f"Tcl error (code {self.code})"
        parts.append(f"[{status}, {self.seconds:.1f} s]")
        if self.result:
            parts.append("Result:\n" + clip(self.result, max_chars // 2))
        if self.output.strip():
            parts.append("Console:\n" + clip(self.output.strip(), max_chars // 2))
        if not self.ok and self.error_info and self.error_info.strip() != self.result.strip():
            parts.append("Tcl traceback:\n" + clip(self.error_info, 3000))
        return "\n".join(parts)


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    return text[:head] + f"\n... [{len(text) - limit} characters cut] ...\n" + text[-tail:]


class VivadoSession:
    def __init__(
        self,
        toolchain: Toolchain,
        name: str = "default",
        mode: str = "batch",
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        on_stop=None,
    ):
        if mode not in ("batch", "gui"):
            raise SessionError("mode must be 'batch' or 'gui'")
        self.toolchain = toolchain
        self.name = name
        self.mode = mode
        self.env = env
        self.dir = Path(tempfile.mkdtemp(prefix=f"vivado-mcp-{re.sub(r'\W', '_', name)}-"))
        self.cwd = Path(cwd) if cwd else self.dir
        self.log = self.dir / "vivado.log"
        self.proc: subprocess.Popen | None = None
        self.version: str | None = None
        self.started_at: float | None = None
        self.commands = 0
        self._lock = threading.Lock()
        self._pending: str | None = None
        self._stop_beat = threading.Event()
        self._on_stop = on_stop
        self.extras: dict = {}  # per-session state for higher-level tools (display, open wave DB, ...)

    # -- lifecycle -----------------------------------------------------------

    @property
    def alive(self) -> bool:
        return group_alive(self.proc)

    def start(self, timeout: float = 300) -> str:
        boot = self.dir / "boot.tcl"
        script = BOOT_TCL.replace("@DIR@", self.dir.as_posix()).replace("@STALE@", str(STALE_SECONDS))
        if self.mode == "batch":
            script += "vwait ::vivado_mcp_done\n"
        boot.write_text(script, encoding="utf-8")
        self._beat()
        args = ["-mode", self.mode, "-nojournal", "-log", self.log.as_posix(), "-notrace", "-source", boot.as_posix()]
        kwargs = popen_group_kwargs()
        self.cwd.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "stdout.txt", "wb") as stdout:
            try:
                self.proc = subprocess.Popen(
                    self.toolchain.vivado_command(args),
                    cwd=self.cwd,
                    env=self.env,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=subprocess.STDOUT,
                    **kwargs,
                )
            except OSError as exc:
                raise SessionError(f"Could not start Vivado: {exc}") from exc
        self.started_at = time.time()
        threading.Thread(target=self._heartbeat_loop, daemon=True, name=f"vivado-mcp-beat-{self.name}").start()
        ready = self.dir / "ready"
        deadline = time.monotonic() + timeout
        while not ready.exists():
            if not self.alive:
                raise SessionError(f"Vivado exited with status {self.proc.returncode} during startup.\n{self.tail()}")
            if time.monotonic() > deadline:
                self.stop()
                raise SessionError(f"Vivado did not become ready within {timeout:g} s.\n{self.tail()}")
            time.sleep(0.1)
        self.version = ready.read_text().strip()
        return self.version

    def stop(self, timeout: float = 30) -> None:
        """Ask Vivado to exit, then kill its process group if it has not gone within `timeout`."""
        self._stop_beat.set()
        if self.proc is not None:
            if self.alive and self._pending is None and not self._lock.locked():
                try:
                    self._submit("exit", uuid.uuid4().hex)
                except OSError:
                    pass
                wait_group(self.proc, timeout)
            kill_tree(self.proc)
        if self._on_stop:
            self._on_stop(self)

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def tail(self, lines: int = 40) -> str:
        text = ""
        for path in (self.log, self.dir / "stdout.txt"):
            if path.exists():
                text = path.read_text(errors="replace")
                if text.strip():
                    break
        return "\n".join(text.strip().splitlines()[-lines:])

    def _beat(self) -> None:
        (self.dir / "heartbeat").touch()

    def _heartbeat_loop(self) -> None:
        while not self._stop_beat.wait(HEARTBEAT_SECONDS):
            try:
                self._beat()
            except OSError:
                return

    # -- requests ------------------------------------------------------------

    def _submit(self, script: str, request_id: str) -> None:
        tmp = self.dir / "request.tmp"
        tmp.write_text(f"{request_id}\n{script}", encoding="utf-8")
        os.replace(tmp, self.dir / "request.tcl")

    def _wait_response(self, request_id: str, timeout: float) -> tuple[int, str, str, float] | None:
        response = self.dir / "response"
        deadline = time.monotonic() + timeout
        delay = 0.01
        while True:
            if response.exists():
                raw = response.read_text(encoding="utf-8", errors="replace")
                header = raw.split("\n", 4)
                if len(header) == 5 and header[0] == request_id:
                    response.unlink(missing_ok=True)
                    code, ms, length = int(header[1]), int(header[2]), int(header[3])
                    body = header[4]
                    return code, body[:length], body[length:], ms / 1000
                if len(header) >= 1 and header[0] != request_id:
                    response.unlink(missing_ok=True)  # a stale answer to an abandoned request
            if not self.alive:
                raise SessionError(
                    f"Vivado exited (status {self.proc.returncode if self.proc else '?'}) while running a command.\n"
                    + self.tail()
                )
            if time.monotonic() > deadline:
                return None
            time.sleep(delay)
            delay = min(delay * 1.5, 0.2)

    def run(self, script: str, timeout: float = 600) -> TclResult:
        """Evaluate Tcl at global level. Raises SessionTimeout if Vivado is still busy at the deadline.

        After a timeout the command keeps running inside Vivado; the next call
        waits for it to finish first.
        """
        if not self.alive:
            raise SessionError(f"Session {self.name!r} is not running.\n{self.tail()}")
        if not self._lock.acquire(timeout=timeout):
            raise SessionTimeout(f"Session {self.name!r} is busy with another command")
        try:
            started = time.monotonic()
            if self._pending is not None:
                if self._wait_response(self._pending, timeout) is None:
                    raise SessionTimeout(
                        f"Session {self.name!r} is still running an earlier command that timed out. "
                        "Wait and retry, or stop the session.\nLast log lines:\n" + self.tail(15)
                    )
                self._pending = None
            remaining = max(1.0, timeout - (time.monotonic() - started))
            request_id = uuid.uuid4().hex
            offset = self.log.stat().st_size if self.log.exists() else 0
            self._submit(script, request_id)
            answer = self._wait_response(request_id, remaining)
            if answer is None:
                self._pending = request_id
                raise SessionTimeout(
                    f"The command was still running after {timeout:g} s. It continues inside Vivado; "
                    "later calls wait for it to finish. Console so far:\n" + clip(self._log_since(offset), 4000)
                )
            self.commands += 1
            code, result, info, seconds = answer
            return TclResult(code, result, self._output(offset, request_id), info, seconds)
        finally:
            self._lock.release()

    def _log_since(self, offset: int) -> str:
        if not self.log.exists():
            return ""
        with open(self.log, "rb") as f:
            f.seek(offset)
            # Vivado on Windows writes CRLF line endings.
            return f.read().decode("utf-8", errors="replace").replace("\r\n", "\n")

    def _output(self, offset: int, request_id: str) -> str:
        begin, end = f"@@VIVADO_MCP_BEGIN {request_id}", f"@@VIVADO_MCP_END {request_id}"
        deadline = time.monotonic() + 3  # Vivado flushes its log line by line, but give it a moment
        while True:
            text = self._log_since(offset)
            if end in text or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        start = text.find(begin)
        text = text[start + len(begin) :] if start >= 0 else text
        stop = text.find(end)
        text = text[:stop] if stop >= 0 else text
        return text.strip("\n")
