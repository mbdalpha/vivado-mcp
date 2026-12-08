import pytest
from conftest import FIXTURES

from vivado_mcp import waves
from vivado_mcp.waves import WaveError


@pytest.fixture
def mux():
    return waves.parse_vcd(FIXTURES / "traces/mux4_tb.vcd")


def test_parse_real_xsim_vcd(mux):
    assert set(mux.signals) == {
        "/mux4_tb/d_tb",
        "/mux4_tb/sel_tb",
        "/mux4_tb/y_tb",
        "/mux4_tb/uut/d",
        "/mux4_tb/uut/sel",
        "/mux4_tb/uut/y",
    }
    assert mux.end_ns == 63
    y = mux.find("y_tb")
    assert y.value_at(0) == "x" and y.value_at(3) == "0" and y.value_at(23) == "1"
    assert mux.find("sel_tb").width == 2


def test_find_prefers_shallow_and_rejects_unknown(mux):
    assert mux.find("d_tb").path == "/mux4_tb/d_tb"
    assert mux.find("uut/y").path == "/mux4_tb/uut/y"
    assert mux.find("/MUX4_TB/UUT/SEL").path == "/mux4_tb/uut/sel"
    assert mux.find("mux4_tb.uut.d").path == "/mux4_tb/uut/d"
    with pytest.raises(WaveError, match="No signal"):
        mux.find("nope")


def test_ambiguous_names(tmp_path):
    vcd = tmp_path / "a.vcd"
    vcd.write_text(
        "$timescale 1ns $end\n$scope module tb $end\n$scope module a $end\n$var wire 1 ! x $end\n$upscope $end\n"
        "$scope module b $end\n$var wire 1 # x $end\n$upscope $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\n1#\n"
    )
    trace = waves.parse_vcd(vcd)
    with pytest.raises(WaveError, match="ambiguous"):
        trace.find("x")
    assert trace.find("a/x").value_at(0) == "0"


def test_vectors_reals_and_shared_ids(tmp_path):
    vcd = tmp_path / "v.vcd"
    vcd.write_text(
        "$date today $end\n$timescale 10 ps $end\n$scope module top $end\n"
        '$var wire 8 ! bus [7:0] $end\n$var real 64 " r $end\n$var wire 8 ! alias $end\n'
        '$upscope $end\n$enddefinitions $end\n$dumpvars\nbx !\nr0 "\n$end\n#100\nb101 !\nr1.5 "\n#250\nbz !\n'
    )
    trace = waves.parse_vcd(vcd)
    bus = trace.find("bus")
    assert bus.value_at(0) == "xxxxxxxx"
    assert bus.value_at(1) == "00000101"  # 100 * 10 ps = 1 ns
    assert bus.value_at(2.5) == "zzzzzzzz"
    assert trace.find("alias").value_at(1) == "00000101"
    assert trace.find("r").value_at(1) == "1.5"
    assert trace.end_ns == 2.5


def test_bad_vcds(tmp_path):
    (tmp_path / "empty.vcd").write_text("$enddefinitions $end\n")
    with pytest.raises(WaveError):
        waves.parse_vcd(tmp_path / "empty.vcd")
    (tmp_path / "scale.vcd").write_text("$timescale 3 parsecs $end\n")
    with pytest.raises(WaveError):
        waves.parse_vcd(tmp_path / "scale.vcd")
    with pytest.raises(WaveError):
        waves.parse_vcd(tmp_path / "missing.vcd")


def test_format_value():
    assert waves.format_value("1010", "hex", 4) == "a"
    assert waves.format_value("00001010", "hex", 8) == "0a"
    assert waves.format_value("1111", "unsigned", 4) == "15"
    assert waves.format_value("1111", "signed", 4) == "-1"
    assert waves.format_value("0111", "signed", 4) == "7"
    assert waves.format_value("1", "hex", 1) == "1"
    assert waves.format_value("xx01", "unsigned", 4) == "xx01"
    assert waves.format_value("xxxx0001", "hex", 8) == "x1"


def test_change_table(mux):
    table = waves.change_table(mux, mux.top_level(), 0, mux.end_ns)
    lines = table.splitlines()
    assert lines[0].startswith("8 change time(s)")
    assert lines[1].split(" | ")[0].strip() == "time"
    assert "23 ns | 1010 | 01     | 1" in table
    window = waves.change_table(mux, [mux.find("y_tb")], 20, 45)
    times = [line.split(" | ")[0].strip() for line in window.splitlines()[3:]]
    assert times == ["20 ns", "23 ns", "43 ns"]
    short = waves.change_table(mux, mux.top_level(), 0, mux.end_ns, max_rows=4)
    assert "showing first and last 4 rows" in short


def test_values_at_and_list(mux):
    text = waves.values_at(mux, [mux.find("sel_tb"), mux.find("y_tb")], [10, 30], "unsigned")
    assert text.splitlines() == ["@ 10 ns: sel_tb=0, y_tb=0", "@ 30 ns: sel_tb=1, y_tb=1"]
    listing = waves.signal_list(mux)
    assert "6 signal(s)" in listing and "/mux4_tb/uut/sel[2]" in listing
    assert mux.scopes() == ["/mux4_tb", "/mux4_tb/uut"]
