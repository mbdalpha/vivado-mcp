"""Vivado's GUI on a private X display (Linux): screenshots, waveform views, schematics.

Ported from auto_vivado's native capture. Xvfb gives each GUI session its own
display; Openbox lets the window maximise; xdotool finds and sizes the window;
ImageMagick's `import` takes the screenshot. When these are missing and Nix is
available, they are fetched from nixpkgs on first use.
"""

from __future__ import annotations

import os
import select
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .procs import kill_tree

GUI_TOOLS = {"Xvfb": "xorg.xorgserver", "openbox": "openbox", "xdotool": "xdotool", "import": "imagemagick"}


class GuiError(RuntimeError):
    pass


def find_gui_tools(allow_nix: bool = True) -> dict[str, str]:
    """Paths of Xvfb, openbox, xdotool and import. Fetches missing ones with Nix when possible."""
    if sys.platform != "linux":
        raise GuiError("GUI capture needs Linux (Xvfb). Use batch tools, or a visible session on your own desktop.")
    found = {name: shutil.which(name) for name in GUI_TOOLS}
    missing = [name for name, path in found.items() if not path]
    if missing and allow_nix and shutil.which("nix"):
        attrs = [f"nixpkgs#{GUI_TOOLS[name]}" for name in missing]
        try:
            out = subprocess.run(
                ["nix", "build", "--no-link", "--print-out-paths", *attrs],
                capture_output=True,
                text=True,
                timeout=900,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GuiError(f"Could not fetch {', '.join(missing)} with Nix: {exc}") from exc
        for store in out.stdout.split():
            for name in missing:
                candidate = Path(store) / "bin" / name
                if candidate.exists():
                    found[name] = str(candidate)
    missing = [name for name, path in found.items() if not path]
    if missing:
        raise GuiError(
            f"GUI capture needs {', '.join(missing)}. Install Xvfb, openbox, xdotool and ImageMagick "
            "(Debian/Ubuntu: apt install xvfb openbox xdotool imagemagick)."
        )
    return {k: v for k, v in found.items() if v}


@dataclass
class Display:
    """A private Xvfb display with a window manager, or the user's own display."""

    tools: dict[str, str]
    env: dict[str, str]
    visible: bool
    processes: list[subprocess.Popen] = field(default_factory=list)
    log: Path | None = None

    @classmethod
    def private(cls, tools: dict[str, str], log: Path, width: int = 1920, height: int = 1200) -> Display:
        env = os.environ.copy()
        env.pop("WAYLAND_DISPLAY", None)
        env["_JAVA_AWT_WM_NONREPARENTING"] = "1"
        display = cls(tools, env, visible=False, log=log)
        out = open(log, "ab")  # noqa: SIM115 - kept open for the child processes' lifetime
        read_fd, write_fd = os.pipe()
        try:
            xvfb = subprocess.Popen(
                [
                    tools["Xvfb"],
                    "-displayfd",
                    str(write_fd),
                    "-screen",
                    "0",
                    f"{width}x{height}x24",
                    "-nolisten",
                    "tcp",
                ],
                pass_fds=(write_fd,),
                stdout=out,
                stderr=out,
                start_new_session=True,
            )
            display.processes.append(xvfb)
            os.close(write_fd)
            if not select.select([read_fd], [], [], 20)[0]:
                display.close()
                raise GuiError("Xvfb did not start")
            number = os.read(read_fd, 64).decode().strip()
        finally:
            os.close(read_fd)
        if not number:
            display.close()
            raise GuiError("Xvfb did not report a display number")
        env["DISPLAY"] = ":" + number
        display.processes.append(
            subprocess.Popen([tools["openbox"]], env=env, stdout=out, stderr=out, start_new_session=True)
        )
        return display

    @classmethod
    def current(cls, tools: dict[str, str]) -> Display:
        if not os.environ.get("DISPLAY"):
            raise GuiError("visible=true needs an X display (DISPLAY is not set)")
        return cls(tools, os.environ.copy(), visible=True)

    def close(self) -> None:
        for proc in reversed(self.processes):
            kill_tree(proc)
        self.processes.clear()

    def xdo(self, *args: str) -> str:
        try:
            return subprocess.check_output(
                [self.tools["xdotool"], *args], env=self.env, text=True, stderr=subprocess.STDOUT, timeout=30
            ).strip()
        except subprocess.CalledProcessError as exc:
            raise GuiError(f"xdotool {' '.join(args)} failed: {exc.output.strip()}") from exc

    def vivado_window(self, timeout: float = 60) -> str:
        """The largest visible window whose title mentions Vivado."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                ids = self.xdo("search", "--onlyvisible", "--name", "Vivado").split()
            except GuiError:
                ids = []
            best = None
            for window in ids:
                try:
                    x, y, w, h = window_geometry(self.xdo("getwindowgeometry", "--shell", window))
                except GuiError:
                    continue
                if w * h > 200 * 200 and (best is None or w * h > best[0]):
                    best = (w * h, window)
            if best:
                return best[1]
            if time.monotonic() > deadline:
                raise GuiError("No Vivado window appeared on the display")
            time.sleep(0.5)

    def maximize(self, window: str) -> tuple[int, int, int, int]:
        if self.visible:
            return window_geometry(self.xdo("getwindowgeometry", "--shell", window))
        screen_w, screen_h = map(int, self.xdo("getdisplaygeometry").split())
        self.xdo("windowactivate", "--sync", window)
        self.xdo("windowmove", window, "0", "0")
        self.xdo("windowsize", window, str(screen_w), str(screen_h))
        deadline = time.monotonic() + 8
        while True:
            geometry = window_geometry(self.xdo("getwindowgeometry", "--shell", window))
            if geometry[2] >= screen_w * 0.85 and geometry[3] >= screen_h * 0.8:
                return geometry
            if time.monotonic() > deadline:
                return geometry
            time.sleep(0.2)

    def screenshot(self, window: str, out: Path) -> Path:
        try:
            subprocess.run(
                [self.tools["import"], "-window", window, str(out)],
                env=self.env,
                check=True,
                capture_output=True,
                timeout=60,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise GuiError(f"Screenshot failed: {exc}") from exc
        return out


def window_geometry(text: str) -> tuple[int, int, int, int]:
    values = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            try:
                values[key] = int(value)
            except ValueError:
                pass
    if any(key not in values for key in ("X", "Y", "WIDTH", "HEIGHT")):
        raise GuiError("Could not read window geometry")
    return values["X"], values["Y"], values["WIDTH"], values["HEIGHT"]


# ---------------------------------------------------------------------------
# Waveform viewer


def canvas_bounds(image) -> tuple[int, int, int, int]:
    """Find the waveform viewer's black canvas in a screenshot (auto_vivado's detector)."""
    import numpy as np

    a = np.asarray(image.convert("RGB"))
    dark = a.max(axis=2) < 125
    cols = np.flatnonzero(dark.sum(axis=0) > max(50, image.height * 0.2))
    groups: list[list[int]] = []
    for x in cols:
        if not groups or x > groups[-1][-1] + 4:
            groups.append([])
        groups[-1].append(int(x))
    groups = [g for g in groups if g[-1] - g[0] > 30]
    if not groups:
        raise GuiError("No waveform canvas visible")
    xs = max(groups, key=lambda g: g[-1] - g[0])
    left, right = xs[0], xs[-1] + 1
    pane = dark[:, left:right]
    rows = np.flatnonzero(pane.sum(axis=1) > max(15, (right - left) * 0.3))
    groups = []
    for y in rows:
        if not groups or y > groups[-1][-1] + 10:
            groups.append([])
        groups[-1].append(int(y))
    groups = [g for g in groups if len(g) > 100]
    if not groups:
        raise GuiError("Waveform canvas has no measurable height")
    ys = max(groups, key=len)
    return left, ys[0], right, ys[-1] + 1


def trace_pixels(image) -> int:
    """Green trace pixels inside the canvas; zero means the history did not paint."""
    import numpy as np

    try:
        left, top, right, bottom = canvas_bounds(image)
    except GuiError:
        return 0
    px = np.asarray(image.convert("RGB"))[top:bottom, left:right]
    green = (px[:, :, 1] > 130) & (px[:, :, 0] < 160) & (px[:, :, 2] < 100)
    return int(green.sum())


def wave_config(
    wdb: Path, top: str, signals: list[tuple[str, int]], start_ns: float, end_ns: float, radix: str | None = None
) -> str:
    """A .wcfg that shows `signals` (full paths) zoomed to [start, end]."""
    root = ET.Element("wave_config")
    ET.SubElement(root, "wave_state")
    ref = ET.SubElement(ET.SubElement(root, "db_ref_list"), "db_ref", path=str(wdb), id="1")
    ET.SubElement(ET.SubElement(ref, "top_modules"), "top_module", name=top)
    zoom = ET.SubElement(root, "zoom_setting")
    for key, value in (("ZoomStartTime", start_ns), ("ZoomEndTime", end_ns), ("Cursor1Time", start_ns)):
        ET.SubElement(zoom, key, time=f"{value:.6f} ns")
    widths = ET.SubElement(root, "column_width_setting")
    longest = max((len(path.rsplit("/", 1)[-1]) for path, _ in signals), default=8)
    ET.SubElement(widths, "NameColumnWidth", column_width=str(max(160, min(400, 9 * longest + 40))))
    ET.SubElement(widths, "ValueColumnWidth", column_width="110")
    ET.SubElement(root, "WVObjectSize", size=str(len(signals)))
    radix_name = {"bin": "BINARYRADIX", "hex": "HEXRADIX", "unsigned": "UNSIGNEDDECRADIX", "signed": "SIGNEDDECRADIX"}
    for path, width in signals:
        obj = ET.SubElement(root, "wvobject", type="logic" if width == 1 else "array", fp_name=path)
        short = path.rsplit("/", 1)[-1]
        for key in ("ElementShortName", "ObjectShortName"):
            ET.SubElement(obj, "obj_property", name=key).text = short
        if width > 1:
            ET.SubElement(obj, "obj_property", name="Radix").text = radix_name.get(radix or "bin", "BINARYRADIX")
    return ET.tostring(root, encoding="unicode")


def zoom_range(saved_wcfg: Path) -> tuple[float, float]:
    zoom = ET.parse(saved_wcfg).getroot().find("zoom_setting")
    if zoom is None:
        raise GuiError("Saved wave config has no zoom setting")
    return vivado_time(zoom.find("ZoomStartTime").get("time")), vivado_time(zoom.find("ZoomEndTime").get("time"))


def vivado_time(text: str) -> float:
    import re

    match = re.fullmatch(r"([\d.,]+)\s*(fs|ps|ns|us|ms|s)", text.strip())
    if not match:
        raise GuiError(f"Unknown Vivado time {text!r}")
    scale = {"fs": 1e-6, "ps": 1e-3, "ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9}[match.group(2)]
    return float(match.group(1).replace(",", "")) * scale
