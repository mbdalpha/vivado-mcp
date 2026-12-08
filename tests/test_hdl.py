from pathlib import Path

import pytest
from conftest import FIXTURES

from vivado_mcp import hdl
from vivado_mcp.hdl import Catalog, HdlError


def test_parse_time_units_and_constants():
    assert hdl.parse_time("2 us") == 2000
    assert hdl.parse_time("10ns") == 10
    assert hdl.parse_time("1.5 ns") == 1.5
    assert hdl.parse_time("500 ps") == 0.5
    assert hdl.parse_time(42) == 42
    assert hdl.parse_time("period / 2", {"period": 10.0}) == 5
    assert hdl.parse_time("2 * period", {"period": 10.0}) == 20
    for bad in ("", "abc", "__import__('os')", "1 ns; rm"):
        with pytest.raises(HdlError):
            hdl.parse_time(bad)


def test_fmt_ns():
    assert hdl.fmt_ns(80.0) == "80 ns"
    assert hdl.fmt_ns(1.25) == "1.25 ns"


def test_language_by_extension():
    assert hdl.language(Path("a.vhd")) == "vhdl"
    assert hdl.language(Path("a.VHDL")) == "vhdl"
    assert hdl.language(Path("a.v")) == "verilog"
    assert hdl.language(Path("a.sv")) == "sv"
    with pytest.raises(HdlError):
        hdl.language(Path("a.txt"))


def test_vhdl_ports_with_generics():
    text = (FIXTURES / "counter/counter.vhd").read_text()
    ports = {p.name: p for p in hdl.vhdl_ports(text, "counter")}
    assert ports["clk"].direction == "in" and ports["clk"].width == 1
    assert ports["count"].direction == "out" and ports["count"].width == 4  # WIDTH defaults to 4
    assert ports["count"].type == "std_logic_vector"


def test_testbench_has_no_ports():
    assert hdl.vhdl_ports((FIXTURES / "mux/mux4_tb.vhd").read_text(), "mux4_tb") == []


def test_vhdl_ports_errors():
    with pytest.raises(HdlError):
        hdl.vhdl_ports("entity a is end;", "missing")


def test_vhdl_instances_direct_and_component():
    insts = hdl.vhdl_instances((FIXTURES / "mux/mux4_tb.vhd").read_text())
    assert [(i.label, i.unit) for i in insts] == [("uut", "mux4")]
    assert insts[0].port_map == {"d": "d_tb", "sel": "sel_tb", "y": "y_tb"}
    text = """
    architecture a of top is
      component inv port (a : in bit; y : out bit); end component;
    begin
      -- u0 : commented out port map (a => x);
      u1 : inv port map (a => x, y => open);
      u2 : entity work.counter generic map (WIDTH => 8) port map (clk => c, count => q(7 downto 0));
      u3 : inv port map (x, y);
    end;"""
    insts = hdl.vhdl_instances(text)
    assert [(i.label, i.unit) for i in insts] == [("u1", "inv"), ("u2", "counter"), ("u3", "inv")]
    assert insts[1].port_map["count"] == "q(7 downto 0)"
    assert insts[2].positional


def test_verilog_ports_and_instances():
    text = (FIXTURES / "verilog/adder.v").read_text()
    ports = {p.name: p for p in hdl.verilog_ports(text, "adder")}
    assert ports["a"].direction == "in" and ports["a"].width == 8
    assert ports["sum"].direction == "out" and ports["sum"].width == 9
    insts = hdl.verilog_instances((FIXTURES / "verilog/adder_tb.v").read_text())
    assert [(i.label, i.unit) for i in insts] == [("dut", "adder")]
    assert insts[0].port_map == {"a": "a", "b": "b", "sum": "sum"}


def test_verilog_non_ansi_ports():
    text = """
    module old_style(a, b, y);
      input [3:0] a, b;
      output reg y;
      always @* y = a == b;
    endmodule"""
    ports = {p.name: p for p in hdl.verilog_ports(text, "old_style")}
    assert ports["a"].width == 4 and ports["a"].direction == "in"
    assert ports["y"].direction == "out" and ports["y"].width == 1


def test_scan_and_compile_order_puts_packages_first():
    catalog = Catalog.from_paths(hdl.discover(FIXTURES / "counter"))
    order = [p.name for p in catalog.order()]
    assert order.index("counter_pkg.vhd") < order.index("counter.vhd") < order.index("counter_tb.vhd")
    assert catalog.tops() == ["counter_tb"]
    assert catalog.is_testbench("counter_tb")
    assert not catalog.is_testbench("counter")


def test_closure_only_takes_what_top_needs(tmp_path):
    for name in ("mux", "counter"):
        for f in (FIXTURES / name).glob("*.vhd"):
            (tmp_path / f.name).write_text(f.read_text())
    catalog = Catalog.from_paths(hdl.discover(tmp_path))
    assert [p.name for p in catalog.closure("mux4_tb")] == ["mux4.vhd", "mux4_tb.vhd"]
    assert [p.name for p in catalog.closure("counter")] == ["counter_pkg.vhd", "counter.vhd"]
    assert sorted(catalog.tops()) == ["counter_tb", "mux4_tb"]
    with pytest.raises(HdlError, match="No source declares"):
        catalog.file_for("nothing")


def test_duplicate_units_are_reported(tmp_path):
    (tmp_path / "a.vhd").write_text("entity same is end;")
    (tmp_path / "b.vhd").write_text("entity same is end;")
    assert Catalog.from_paths(hdl.discover(tmp_path)).duplicates


def test_expand_sources(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.vhd").write_text("entity x is end;")
    (tmp_path / "y.v").write_text("module y; endmodule")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / ".Xil").mkdir()
    (tmp_path / ".Xil" / "junk.vhd").write_text("")
    assert {p.name for p in hdl.expand_sources([str(tmp_path)])} == {"x.vhd", "y.v"}
    monkeypatch.chdir(tmp_path)
    assert [p.name for p in hdl.expand_sources(["sub/*.vhd"])] == ["x.vhd"]
    assert [p.name for p in hdl.expand_sources(["y.v"])] == ["y.v"]
    with pytest.raises(HdlError):
        hdl.expand_sources(["missing.vhd"])
    with pytest.raises(HdlError):
        hdl.expand_sources(["*.sv"])


def test_infer_runtime():
    assert hdl.infer_runtime((FIXTURES / "mux/mux4_tb.vhd").read_text()) == 80
    # counter: 20 + edge(25) + 50 + 20 = 95, plus half a clock period
    assert hdl.infer_runtime((FIXTURES / "counter/counter_tb.vhd").read_text()) == 100
    looping = "process begin for i in 0 to 3 loop a <= '1'; wait for 10 ns; end loop; wait; end process;"
    assert hdl.infer_runtime(looping) is None
    assert hdl.infer_runtime("entity x is end;") is None


def test_comments_are_ignored():
    text = "-- entity fake is\nentity real_one is end; /* entity block is */"
    assert hdl.scan_file  # smoke
    assert hdl.strip_comments(text).count("entity") == 1
