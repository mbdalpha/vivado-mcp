"""Find a Vivado installation and build commands for its tools.

Vivado installs differ: a vendor install puts ``vivado``, ``xvhdl`` and friends in
``<root>/Vivado/<version>/bin`` (or ``<root>/<version>/Vivado/bin`` since 2024.1),
usually activated by sourcing ``settings64.sh``. NixOS packages wrap Vivado in an
FHS sandbox and ship ``vivado-shell``, which runs a command inside it. Windows
installs use ``.bat`` launchers.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ENV_VIVADO = "VIVADO_MCP_VIVADO"
IS_WINDOWS = sys.platform == "win32"

SEARCH_ROOTS = [
    "/tools/Xilinx",
    "/opt/Xilinx",
    "/opt/xilinx",
    "/opt/AMD",
    "/opt/amd",
    "~/Xilinx",
    "~/opt/Xilinx",
    "~/tools/Xilinx",
    "C:/Xilinx",
    "C:/AMD",
    "C:/AMDDesignTools",
]


class ToolchainError(RuntimeError):
    """Vivado could not be found or one of its tools failed to start."""


@dataclass
class Toolchain:
    """How to start Vivado and its simulator tools on this machine.

    ``wrapper`` is a command prefix that takes one shell string, such as
    ``["vivado-shell", "-lc"]`` on NixOS. ``launcher`` is an argv prefix for every
    tool, which tests use to run Python stand-ins.
    """

    bin_dir: Path
    vivado: list[str]
    source: str
    wrapper: list[str] = field(default_factory=list)
    launcher: list[str] = field(default_factory=list)
    suffix: str = ".bat" if IS_WINDOWS else ""
    _version: str | None = field(default=None, repr=False)

    def tool_path(self, name: str) -> Path:
        return self.bin_dir / f"{name}{self.suffix}"

    def command(self, name: str, args: list[str]) -> list[str]:
        """argv that runs one of Vivado's command-line tools (xvhdl, xelab, xsim, ...)."""
        argv = [*self.launcher, str(self.tool_path(name)), *map(str, args)]
        if self.wrapper:
            return [*self.wrapper, shlex.join(argv)]
        return argv

    def vivado_command(self, args: list[str]) -> list[str]:
        return [*self.vivado, *map(str, args)]

    def version(self, timeout: float = 120) -> str:
        if self._version is None:
            try:
                out = subprocess.run(
                    self.vivado_command(["-version"]),
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    stdin=subprocess.DEVNULL,
                ).stdout
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ToolchainError(f"Could not run {self.vivado[0]} -version: {exc}") from exc
            match = re.search(r"Vivado\s+v?(\d{4}\.\d+(?:\.\d+)?)", out, re.I)
            self._version = match.group(1) if match else (out.strip().splitlines() or ["unknown"])[0]
        return self._version


def _version_key(path: Path) -> tuple[int, ...]:
    numbers = re.findall(r"(\d{4})\.(\d+)(?:\.(\d+))?", str(path))
    if not numbers:
        return (0,)
    return tuple(int(n or 0) for n in numbers[-1])


def _bin_from_hint(hint: str) -> Path | None:
    """Accept a vivado executable, its bin folder, an install folder or settings64.sh."""
    path = Path(hint).expanduser()
    if path.is_file() and path.name.startswith("settings"):
        path = path.parent
    if path.is_file():
        return path.parent
    for candidate in (path / "bin", path):
        if (candidate / ("vivado.bat" if IS_WINDOWS else "vivado")).exists():
            return candidate
    found = _search_installs([path])
    return found[0] if found else None


def _search_installs(roots: list[Path]) -> list[Path]:
    """bin folders of vendor installs under the given roots, newest first."""
    exe = "vivado.bat" if IS_WINDOWS else "vivado"
    found: set[Path] = set()
    for root in roots:
        root = root.expanduser()
        if not root.is_dir():
            continue
        for pattern in (f"*/Vivado/bin/{exe}", f"Vivado/*/bin/{exe}", f"*/bin/{exe}"):
            for match in root.glob(pattern):
                found.add(match.parent)
    return sorted(found, key=_version_key, reverse=True)


def find_toolchain(env: dict[str, str] | None = None) -> Toolchain:
    """Locate Vivado. Raises ToolchainError with setup advice if it is missing."""
    env = dict(os.environ if env is None else env)
    path = env.get("PATH")

    hint = env.get(ENV_VIVADO)
    if hint:
        bin_dir = _bin_from_hint(hint)
        if bin_dir is None:
            raise ToolchainError(f"{ENV_VIVADO}={hint} does not point at a Vivado installation")
        return _direct(bin_dir, f"{ENV_VIVADO}={hint}")

    shell = shutil.which("vivado-shell", path=path)
    vivado = shutil.which("vivado", path=path)
    if shell and vivado:
        # NixOS: the binaries only run inside the FHS sandbox that vivado-shell enters.
        try:
            printed = subprocess.run(
                [vivado, "--print-path"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            printed = ""
        if printed:
            return Toolchain(Path(printed).parent, [vivado], "vivado-shell (NixOS FHS wrapper)", wrapper=[shell, "-lc"])

    if vivado:
        resolved = Path(vivado).resolve()
        if (resolved.parent / ("xvhdl.bat" if IS_WINDOWS else "xvhdl")).exists():
            return _direct(resolved.parent, f"PATH ({vivado})")

    xilinx = env.get("XILINX_VIVADO")
    if xilinx and (bin_dir := _bin_from_hint(xilinx)):
        return _direct(bin_dir, f"XILINX_VIVADO={xilinx}")

    installs = _search_installs([Path(root) for root in SEARCH_ROOTS])
    if installs:
        return _direct(installs[0], f"found in {installs[0].parent}")

    raise ToolchainError(
        "Vivado was not found. Put it on PATH (source <install>/settings64.sh), or set "
        f"{ENV_VIVADO} to the Vivado install folder or its vivado executable."
    )


def _direct(bin_dir: Path, source: str) -> Toolchain:
    exe = bin_dir / ("vivado.bat" if IS_WINDOWS else "vivado")
    return Toolchain(bin_dir, [str(exe)], source)
