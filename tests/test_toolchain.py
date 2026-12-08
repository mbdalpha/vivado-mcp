import os
import stat
import sys

import pytest

from vivado_mcp import toolchain
from vivado_mcp.toolchain import Toolchain, ToolchainError, find_toolchain

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX executables")


def make_install(root, version="2025.2", layout="new"):
    bin_dir = root / version / "Vivado" / "bin" if layout == "new" else root / "Vivado" / version / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("vivado", "xvhdl", "xvlog", "xelab", "xsim"):
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\necho 'vivado v" + version + " (64-bit)'\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def test_env_var_accepts_install_dir_and_settings(tmp_path):
    bin_dir = make_install(tmp_path)
    for hint in (bin_dir / "vivado", bin_dir, bin_dir.parent, tmp_path):
        tc = find_toolchain({"VIVADO_MCP_VIVADO": str(hint), "PATH": ""})
        assert tc.bin_dir == bin_dir
    settings = bin_dir.parent / "settings64.sh"
    settings.write_text("")
    assert find_toolchain({"VIVADO_MCP_VIVADO": str(settings), "PATH": ""}).bin_dir == bin_dir


def test_env_var_pointing_nowhere(tmp_path):
    with pytest.raises(ToolchainError, match="does not point"):
        find_toolchain({"VIVADO_MCP_VIVADO": str(tmp_path), "PATH": ""})


def test_vivado_on_path(tmp_path):
    bin_dir = make_install(tmp_path)
    tc = find_toolchain({"PATH": str(bin_dir)})
    assert tc.bin_dir == bin_dir and tc.wrapper == []
    assert tc.command("xvhdl", ["--prj", "a.prj"]) == [str(bin_dir / "xvhdl"), "--prj", "a.prj"]
    assert tc.version() == "2025.2"


def test_nixos_wrapper(tmp_path):
    real = make_install(tmp_path / "real")
    wrappers = tmp_path / "wrappers"
    wrappers.mkdir()
    (wrappers / "vivado").write_text(f'#!/bin/sh\n[ "$1" = --print-path ] && echo {real}/vivado\n')
    (wrappers / "vivado-shell").write_text('#!/bin/sh\nexec sh "$@"\n')
    for f in wrappers.iterdir():
        f.chmod(0o755)
    tc = find_toolchain({"PATH": str(wrappers)})
    assert tc.wrapper == [str(wrappers / "vivado-shell"), "-lc"]
    assert tc.bin_dir == real
    cmd = tc.command("xsim", ["snap", "-tclbatch", "my run.tcl"])
    assert cmd[:2] == tc.wrapper and cmd[2] == f"{real}/xsim snap -tclbatch 'my run.tcl'"
    assert tc.vivado_command(["-mode", "batch"]) == [str(wrappers / "vivado"), "-mode", "batch"]


def test_search_prefers_newest(tmp_path, monkeypatch):
    make_install(tmp_path, "2023.2", layout="old")
    newest = make_install(tmp_path, "2025.1")
    make_install(tmp_path, "2024.2")
    monkeypatch.setattr(toolchain, "SEARCH_ROOTS", [str(tmp_path)])
    assert find_toolchain({"PATH": ""}).bin_dir == newest


def test_xilinx_vivado_env(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchain, "SEARCH_ROOTS", [])
    bin_dir = make_install(tmp_path, "2024.1", layout="old")
    assert find_toolchain({"PATH": "", "XILINX_VIVADO": str(bin_dir.parent)}).bin_dir == bin_dir


def test_not_found(monkeypatch):
    monkeypatch.setattr(toolchain, "SEARCH_ROOTS", [])
    with pytest.raises(ToolchainError, match="was not found"):
        find_toolchain({"PATH": ""})


def test_version_failure(tmp_path):
    tc = Toolchain(tmp_path, [str(tmp_path / "missing")], "test")
    with pytest.raises(ToolchainError):
        tc.version()


def test_launcher_and_suffix(tmp_path):
    tc = Toolchain(tmp_path, ["x"], "t", launcher=["python"], suffix=".py")
    assert tc.command("xelab", ["a"]) == ["python", os.path.join(str(tmp_path), "xelab.py"), "a"]
