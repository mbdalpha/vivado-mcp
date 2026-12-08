import pytest
from conftest import FIXTURES

from vivado_mcp import timing, waves
from vivado_mcp.timing import TimingError


def test_combinational_delays_from_real_trace():
    trace = waves.parse_vcd(FIXTURES / "traces/mux4_tb.vcd")
    result = timing.analyse(trace, [trace.find("d_tb"), trace.find("sel_tb")], [trace.find("y_tb")], runtime_ns=80)
    assert {(r.input, r.output, r.ns) for r in result.responses} == {("sel_tb", "y_tb", 3.0)}
    assert result.settle_ns == 3
    assert [s.label for s in result.samples] == ["T1", "T2", "T3", "T4"]
    assert [s.values["y_tb"] for s in result.samples] == ["0", "1", "0", "1"]
    text = timing.report(result)
    assert "sel_tb -> y_tb: 3 response(s), min 3 ns" in text
    assert "not settled" not in text


def test_trace_end_is_not_mistaken_for_unsettled_output():
    trace = waves.parse_vcd(FIXTURES / "traces/mux4_tb.vcd")  # VCD ends at the last change, 63 ns
    result = timing.analyse(trace, [trace.find("sel_tb")], [trace.find("y_tb")])
    assert "not settled" in timing.report(result)  # without the real runtime the last case looks cut short


def test_clocked_design_samples_after_capture_edges():
    trace = waves.parse_vcd(FIXTURES / "traces/counter_tb.vcd")
    ins = [trace.find(n) for n in ("clk", "rst", "enable")]
    result = timing.analyse(trace, ins, [trace.find("count")], {"clk": "rising_edge"}, runtime_ns=105)
    assert {(r.input, r.ns) for r in result.responses} == {("clk", 1.0)}
    assert [int(s.values["count"], 2) for s in result.samples] == [0, 1, 6]
    report = timing.report(result, "unsigned")
    assert "Clocks: clk (rising_edge)" in report
    assert "inputs at the capture edge" in report


def test_explicit_cases_and_errors():
    trace = waves.parse_vcd(FIXTURES / "traces/mux4_tb.vcd")
    sel, y = trace.find("sel_tb"), trace.find("y_tb")
    result = timing.analyse(trace, [sel], [y], cases=[("A", 0), ("B", 20)], runtime_ns=80)
    assert [s.label for s in result.samples] == ["A", "B"]
    with pytest.raises(TimingError):
        timing.analyse(trace, [], [y])
    with pytest.raises(TimingError):
        timing.analyse(trace, [sel], [y], runtime_ns=0)


def test_no_attributable_response():
    trace = waves.parse_vcd(FIXTURES / "traces/mux4_tb.vcd")
    result = timing.analyse(trace, [trace.find("d_tb")], [trace.find("y_tb")], runtime_ns=80)
    assert not result.responses
    assert "no delay could be attributed" in timing.report(result)
