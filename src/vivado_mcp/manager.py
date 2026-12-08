"""Owns the toolchain, the Vivado sessions and their displays for one server process."""

from __future__ import annotations

import atexit
import os
import re
import threading
import time
from pathlib import Path

from .gui import Display, find_gui_tools
from .session import SessionError, VivadoSession
from .toolchain import Toolchain, find_toolchain

PREFERRED_PARTS = [
    "xc7a35tcpg236-1",  # Basys 3
    "xc7a100tcsg324-1",  # Nexys A7
    "xc7z020clg400-1",  # PYNQ-Z2 / Zybo Z7-20
    "xc7z010clg400-1",
    "xc7s50csga324-1",
    "xcku3p-ffva676-1-e",
]


def work_root() -> Path:
    root = os.environ.get("VIVADO_MCP_WORK")
    if root:
        return Path(root).expanduser()
    cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(cache) / "vivado-mcp"


def new_work_dir(label: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = work_root() / "runs" / f"{stamp}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', label)[:60]}"
    suffix = 1
    candidate = path
    while candidate.exists():
        suffix += 1
        candidate = path.with_name(f"{path.name}-{suffix}")
    candidate.mkdir(parents=True)
    return candidate


class Manager:
    def __init__(self, toolchain: Toolchain | None = None, gui_tools: dict[str, str] | None = None):
        self._toolchain = toolchain
        self._gui_tools = gui_tools
        self.sessions: dict[str, VivadoSession] = {}
        self._lock = threading.Lock()
        self._parts: dict[str, list[str]] = {}
        atexit.register(self.stop_all)

    @property
    def toolchain(self) -> Toolchain:
        if self._toolchain is None:
            self._toolchain = find_toolchain()
        return self._toolchain

    def gui_tools(self) -> dict[str, str]:
        if self._gui_tools is None:
            self._gui_tools = find_gui_tools()
        return self._gui_tools

    def get(self, name: str) -> VivadoSession:
        session = self.sessions.get(name)
        if session is None or not session.alive:
            known = ", ".join(n for n, s in self.sessions.items() if s.alive) or "none"
            raise SessionError(f"No running session named {name!r} (running: {known}). Start one with start_session.")
        return session

    def ensure(self, name: str = "default", gui: bool = False) -> VivadoSession:
        """The named session, started on demand. A GUI request upgrades nothing: names are fixed to a mode."""
        with self._lock:
            session = self.sessions.get(name)
            if session is not None and session.alive:
                if gui and session.mode != "gui":
                    raise SessionError(
                        f"Session {name!r} is a batch session, and this needs the GUI. "
                        "Use a GUI session (the default for GUI tools is 'gui')."
                    )
                return session
        return self.start(name, gui=gui)

    def start(
        self, name: str = "default", gui: bool = False, visible: bool = False, cwd: Path | None = None
    ) -> VivadoSession:
        with self._lock:
            existing = self.sessions.get(name)
            if existing is not None and existing.alive:
                raise SessionError(f"Session {name!r} is already running ({existing.mode}). Stop it first.")
            display = None
            env = None
            session = VivadoSession(self.toolchain, name, "gui" if gui else "batch", cwd, on_stop=self._forget)
            if gui:
                tools = self.gui_tools()
                display = Display.current(tools) if visible else Display.private(tools, session.dir / "display.log")
                env = display.env
                session.env = env
                session.extras["display"] = display
            self.sessions[name] = session
        try:
            session.start()
        except Exception:
            if display is not None:
                display.close()
            self.sessions.pop(name, None)
            raise
        return session

    def _forget(self, session: VivadoSession) -> None:
        display = session.extras.pop("display", None)
        if display is not None:
            display.close()
        if self.sessions.get(session.name) is session:
            self.sessions.pop(session.name, None)

    def stop(self, name: str) -> bool:
        session = self.sessions.get(name)
        if session is None:
            return False
        session.stop()
        return True

    def stop_all(self) -> None:
        for session in list(self.sessions.values()):
            try:
                session.stop(timeout=10)
            except Exception:
                pass

    def parts(self, session: VivadoSession) -> list[str]:
        key = self.toolchain.bin_dir.as_posix()
        if key not in self._parts:
            result = session.run("join [get_parts] \\n", timeout=300)
            self._parts[key] = result.result.split() if result.ok else []
        return self._parts[key]

    def default_part(self, session: VivadoSession) -> str:
        env_part = os.environ.get("VIVADO_MCP_PART")
        if env_part:
            return env_part
        parts = self.parts(session)
        if not parts:
            raise SessionError("This Vivado installation has no device parts installed. Pass part explicitly.")
        lowered = {p.lower(): p for p in parts}
        for preferred in PREFERRED_PARTS:
            if preferred in lowered:
                return lowered[preferred]
        return parts[0]
