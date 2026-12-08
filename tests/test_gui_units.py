"""GUI helpers that work without a display."""

import xml.etree.ElementTree as ET

import numpy as np
import pytest
from PIL import Image

from vivado_mcp import gui
from vivado_mcp.gui import GuiError


def canvas_image():
    a = np.full((600, 1000, 3), 255, dtype=np.uint8)
    a[100:560, 200:990] = 0
    for y in (210, 230, 250, 270, 290):
        a[y, 250:350] = [120, 160, 0]
    a[:, 0] = 0  # an unrelated dark border is not the canvas
    return Image.fromarray(a)


def test_canvas_bounds_and_trace_pixels():
    image = canvas_image()
    assert gui.canvas_bounds(image) == (200, 100, 990, 560)
    assert gui.trace_pixels(image) == 500
    blank = Image.new("RGB", (1000, 600), "white")
    with pytest.raises(GuiError):
        gui.canvas_bounds(blank)
    assert gui.trace_pixels(blank) == 0


def test_window_geometry():
    assert gui.window_geometry("WINDOW=1\nX=0\nY=5\nWIDTH=1900\nHEIGHT=1000\nSCREEN=0\n") == (0, 5, 1900, 1000)
    with pytest.raises(GuiError):
        gui.window_geometry("X=1")


def test_wave_config_xml(tmp_path):
    xml = gui.wave_config(tmp_path / "s.wdb", "tb", [("/tb/clk", 1), ("/tb/count", 4)], 10, 200, "hex")
    root = ET.fromstring(xml)
    assert root.find("db_ref_list/db_ref").get("path") == str(tmp_path / "s.wdb")
    assert root.find("zoom_setting/ZoomEndTime").get("time") == "200.000000 ns"
    objs = root.findall("wvobject")
    assert [(o.get("fp_name"), o.get("type")) for o in objs] == [("/tb/clk", "logic"), ("/tb/count", "array")]
    assert objs[1].find("obj_property[@name='Radix']").text == "HEXRADIX"
    saved = tmp_path / "saved.wcfg"
    saved.write_text(xml)
    assert gui.zoom_range(saved) == (10, 200)


def test_vivado_time():
    assert gui.vivado_time("1,250.000 ns") == 1250
    assert gui.vivado_time("2 us") == 2000
    with pytest.raises(GuiError):
        gui.vivado_time("soon")


def test_find_gui_tools_reports_missing(monkeypatch):
    monkeypatch.setattr(gui.shutil, "which", lambda name, **_: None)
    monkeypatch.setattr(gui.sys, "platform", "linux")
    with pytest.raises(GuiError, match="needs Xvfb"):
        gui.find_gui_tools(allow_nix=False)
    monkeypatch.setattr(gui.sys, "platform", "darwin")
    with pytest.raises(GuiError, match="needs Linux"):
        gui.find_gui_tools()
