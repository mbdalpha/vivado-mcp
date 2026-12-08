"""Observed timing from simulation traces (ported from auto_vivado's wave_evidence).

Delays here are what the simulation showed between an input change and the
response on an output. They come from `after` clauses and gate models in the
testbench run, not from post-route static timing analysis.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass

from .hdl import fmt_ns
from .waves import Signal, Trace, format_value


class TimingError(ValueError):
    pass


def known(value: str) -> bool:
    return bool(value) and set(value.lower()) <= {"0", "1"}


@dataclass
class Response:
    input: str
    output: str
    start_ns: float
    end_ns: float

    @property
    def ns(self) -> float:
        return self.end_ns - self.start_ns


@dataclass
class Sample:
    label: str
    applied_ns: float
    trigger_ns: float
    settled_ns: float
    sample_ns: float
    deadline_ns: float
    values: dict[str, str]


@dataclass
class Analysis:
    responses: list[Response]
    ambiguous: int  # output changes after several inputs changed at once
    settle_ns: float  # longest observed response, any cause
    samples: list[Sample]
    inputs: list[Signal]
    outputs: list[Signal]
    clocks: dict[str, str]


def _input_events(inputs: list[Signal], until: float) -> dict[float, list[str]]:
    events: dict[float, list[str]] = {}
    for signal in inputs:
        for time, old, new in signal.transitions():
            if 0 < time <= until and old is not None and known(old) and known(new):
                events.setdefault(time, []).append(signal.name)
    return events


def analyse(
    trace: Trace,
    inputs: list[Signal],
    outputs: list[Signal],
    clocks: dict[str, str] | None = None,
    cases: list[tuple[str, float]] | None = None,
    runtime_ns: float | None = None,
) -> Analysis:
    """Measure input-to-output responses and sample each stimulus once outputs settle.

    `clocks` maps clock signal names to 'rising_edge' or 'falling_edge'. Clocked
    designs are sampled after the first capture edge following each stimulus.
    """
    runtime = runtime_ns if runtime_ns is not None else trace.end_ns
    if not math.isfinite(runtime) or runtime <= 0:
        raise TimingError("The trace has no simulated time")
    if not inputs or not outputs:
        raise TimingError("Give at least one input and one output signal")
    clock_modes = {k.lower(): v for k, v in (clocks or {}).items()}
    clock_signals = [s for s in inputs if s.name.lower() in clock_modes]

    events = _input_events(inputs, runtime)
    times = sorted(events)
    responses: list[Response] = []
    ambiguous = 0
    all_delays: list[float] = []
    for out in outputs:
        for time, old, new in out.transitions():
            if old is None or not known(old) or not known(new) or time > runtime:
                continue
            i = bisect_right(times, time) - 1
            if i < 0 or times[i] == time:
                continue
            trigger = times[i]
            all_delays.append(time - trigger)
            causes = events[trigger]
            if len(causes) == 1:
                responses.append(Response(causes[0], out.name, trigger, time))
            else:
                ambiguous += 1
    settle = max(all_delays, default=0.0)

    data = [s for s in inputs if s not in clock_signals]
    data_times = sorted({t for s in data for t, _, _ in s.transitions() if 0 < t < runtime})
    inferred = not cases
    case_list = [(label, t) for label, t in (cases or [])]
    if inferred:
        case_list = [(f"T{i + 1}", t) for i, t in enumerate([0.0, *data_times])]
    edges = {
        s.name: [
            t
            for t, old, new in s.transitions()
            if (old, new) == (("1", "0") if clock_modes[s.name.lower()] == "falling_edge" else ("0", "1"))
        ]
        for s in clock_signals
    }
    all_edges = sorted({t for ts in edges.values() for t in ts})
    samples: list[Sample] = []
    for index, (label, applied) in enumerate(case_list):
        next_case = case_list[index + 1][1] if index + 1 < len(case_list) else runtime
        if clock_signals:
            next_edges = [next((t for t in ts if applied < t < runtime), None) for ts in edges.values()]
            if any(t is None for t in next_edges):
                if inferred:
                    break
                raise TimingError(f"{label}: the simulation ends before the next capture edge")
            trigger = max(t for t in next_edges if t is not None)
            deadline = min(next((t for t in all_edges if t > trigger), runtime), runtime)
        else:
            trigger = max([applied] + [t for t in data_times if applied <= t < next_case])
            deadline = next_case
        changes = [t for s in outputs for t, _, _ in s.transitions() if trigger <= t < deadline]
        settled = max([trigger + settle, *changes])
        if settled >= deadline:
            # Outputs were still moving when the next stimulus arrived.
            settled = deadline
        sample = (settled + deadline) / 2
        values = {s.name: s.value_at(trigger if clock_signals else sample) for s in inputs}
        values.update({s.name: s.value_at(sample) for s in outputs})
        samples.append(Sample(label, applied, trigger, settled, sample, deadline, values))
    return Analysis(responses, ambiguous, settle, samples, inputs, outputs, clock_modes)


def report(analysis: Analysis, radix: str = "bin", max_rows: int = 100) -> str:
    lines = []
    if analysis.responses:
        pairs: dict[tuple[str, str], list[Response]] = {}
        for r in analysis.responses:
            pairs.setdefault((r.input, r.output), []).append(r)
        lines.append("Observed input -> output responses (single input changed):")
        for (inp, out), items in sorted(pairs.items()):
            worst = max(items, key=lambda r: r.ns)
            best = min(items, key=lambda r: r.ns)
            lines.append(
                f"- {inp} -> {out}: {len(items)} response(s), min {fmt_ns(best.ns)} "
                f"(at {fmt_ns(best.start_ns)}), max {fmt_ns(worst.ns)} (at {fmt_ns(worst.start_ns)})"
            )
        overall = max(analysis.responses, key=lambda r: r.ns)
        lines.append(
            f"Longest single-cause response: {overall.input} -> {overall.output} = {fmt_ns(overall.ns)} "
            f"({fmt_ns(overall.start_ns)} to {fmt_ns(overall.end_ns)})"
        )
    else:
        lines.append("No output changed after a single known input change, so no delay could be attributed.")
    if analysis.ambiguous:
        lines.append(
            f"{analysis.ambiguous} output change(s) followed simultaneous input changes and were not attributed."
        )
    lines.append(f"Longest settling time after any input event: {fmt_ns(analysis.settle_ns)}")
    if analysis.clocks:
        lines.append("Clocks: " + ", ".join(f"{k} ({v})" for k, v in analysis.clocks.items()))

    if analysis.samples:
        names = [s.name for s in analysis.inputs] + [s.name for s in analysis.outputs]
        widths = {s.name: s.width for s in [*analysis.inputs, *analysis.outputs]}
        header = ["case", "applied", "sampled", *names]
        rows = [
            [
                s.label,
                fmt_ns(s.applied_ns),
                fmt_ns(s.sample_ns),
                *(format_value(s.values[n], radix, widths[n]) for n in names),
            ]
            for s in analysis.samples[:max_rows]
        ]
        col = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
        lines.append("")
        lines.append(
            "Settled values per stimulus"
            + (" (inputs at the capture edge, outputs after settling)" if analysis.clocks else "")
            + ":"
        )
        lines.append(" | ".join(h.ljust(w) for h, w in zip(header, col, strict=True)))
        lines.append("-+-".join("-" * w for w in col))
        lines += [" | ".join(str(c).ljust(w) for c, w in zip(r, col, strict=True)) for r in rows]
        if len(analysis.samples) > max_rows:
            lines.append(f"... {len(analysis.samples) - max_rows} more stimulus rows")
        unsettled = [s.label for s in analysis.samples if s.settled_ns >= s.deadline_ns]
        if unsettled:
            lines.append(
                "Warning: outputs had not settled before the next stimulus in "
                + ", ".join(unsettled[:20])
                + ". Lengthen the testbench waits."
            )
    return "\n".join(lines)
