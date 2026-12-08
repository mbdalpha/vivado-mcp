import shutil
import sys
from pathlib import Path

import pytest

from vivado_mcp.toolchain import Toolchain

TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / "fixtures"
FAKES = TESTS / "fakes"
TCLSH = shutil.which("tclsh") or shutil.which("tclsh8.6")

needs_tclsh = pytest.mark.skipif(TCLSH is None, reason="the fake Vivado needs tclsh (apt install tcl)")


def fake_toolchain() -> Toolchain:
    """Vivado's tools replaced by Python scripts that replay real Vivado output."""
    return Toolchain(
        bin_dir=FAKES,
        vivado=[sys.executable, str(FAKES / "vivado.py")],
        source="fake",
        launcher=[sys.executable],
        suffix=".py",
    )


@pytest.fixture
def fake_tc() -> Toolchain:
    return fake_toolchain()


@pytest.fixture(autouse=True)
def _isolated_work(tmp_path, monkeypatch):
    monkeypatch.setenv("VIVADO_MCP_WORK", str(tmp_path / "work"))
    monkeypatch.delenv("VIVADO_MCP_PART", raising=False)
