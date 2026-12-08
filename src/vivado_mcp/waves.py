"""Read VCD traces and summarise them as text an agent can reason about."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

from .hdl import TIME_TO_NS, fmt_ns


class WaveError(ValueError):
    pass


@dataclass
class Signal:
    path: str  # /tb/uut/count
    width: int
    kind: str = "wire"
    changes: list[tuple[float, str]] = field(default_factory=list)  # (ns, value), value MSB first

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    def value_at(self, time_ns: float) -> str:
        index = bisect_right(self._times(), time_ns) - 1
        return self.changes[index][1] if index >= 0 else "x" * self.width

    def _times(self) -> list[float]:
        if getattr(self, "_cache_len", -1) != len(self.changes):
            self._cache = [t for t, _ in self.changes]
            self._cache_len = len(self.changes)
        return self._cache

    def transitions(self):
        """(time, old, new) for every real change, so repeated assignments vanish."""
        previous = None
        for time, value in self.changes:
            if value != previous:
                yield time, previous, value
            previous = value


@dataclass
class Trace:
    signals: dict[str, Signal]  # by full path
    end_ns: float
    timescale_ns: float

    def find(self, name: str) -> Signal:
        """Look a signal up by full path, path suffix, or unique short name (case-insensitive)."""
        key = name.strip().lower().replace(".", "/")
        key_suffix = key if key.startswith("/") else "/" + key
        exact = [s for p, s in self.signals.items() if p.lower() == key_suffix]
        if exact:
            return exact[0]
        matches = [s for p, s in self.signals.items() if p.lower().endswith(key_suffix)]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise WaveError(f"No signal named {name!r}. Try list mode to see the signals in the trace.")
        # Prefer the shallowest match: the testbench's own signal over the DUT port of the same name.
        depth = min(m.path.count("/") for m in matches)
        shallow = [m for m in matches if m.path.count("/") == depth]
        if len(shallow) == 1:
            return shallow[0]
        raise WaveError(f"{name!r} is ambiguous: {', '.join(m.path for m in matches[:8])}. Use a full path.")

    def top_level(self) -> list[Signal]:
        if not self.signals:
            return []
        depth = min(s.path.count("/") for s in self.signals.values())
        return [s for s in self.signals.values() if s.path.count("/") == depth]

    def scopes(self) -> list[str]:
        return sorted({s.path.rsplit("/", 1)[0] or "/" for s in self.signals.values()})


def parse_vcd(path: Path) -> Trace:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise WaveError(f"Cannot read {path}: {exc}") from exc
    tokens = iter(text.split())
    scope: list[str] = []
    by_id: dict[str, list[Signal]] = {}
    signals: dict[str, Signal] = {}
    scale = 1e-3
    now = 0.0
    end = 0.0
    in_header = True
    for token in tokens:
        if in_header:
            if token == "$timescale":
                spec = ""
                for part in tokens:
                    if part == "$end":
                        break
                    spec += part
                match = re.fullmatch(r"(\d+)(fs|ps|ns|us|ms|s)", spec, re.I)
                if not match:
                    raise WaveError(f"Unsupported VCD timescale {spec!r}")
                scale = int(match.group(1)) * TIME_TO_NS[match.group(2).lower()]
            elif token == "$scope":
                _kind, name = next(tokens), next(tokens)
                scope.append(name)
                _skip_to_end(tokens)
            elif token == "$upscope":
                if scope:
                    scope.pop()
                _skip_to_end(tokens)
            elif token == "$var":
                parts = []
                for part in tokens:
                    if part == "$end":
                        break
                    parts.append(part)
                if len(parts) < 4:
                    continue
                kind, width, ident, ref = parts[0], int(parts[1]), parts[2], parts[3]
                full = "/" + "/".join([*scope, ref])
                if full in signals:  # the same net listed twice
                    by_id.setdefault(ident, []).append(signals[full])
                    continue
                signal = Signal(full, width, kind)
                signals[full] = signal
                by_id.setdefault(ident, []).append(signal)
            elif token == "$enddefinitions":
                in_header = False
                _skip_to_end(tokens)
            elif token in ("$date", "$version", "$comment"):
                _skip_to_end(tokens)
            continue
        if token.startswith("#"):
            try:
                now = int(token[1:]) * scale
            except ValueError:
                continue
            end = max(end, now)
        elif token[0] in "bBrR":
            ident = next(tokens, None)
            value = token[1:].lower()
            for signal in by_id.get(ident, []):
                if token[0] in "bB":
                    fill = value[0] if value[:1] in ("x", "z") else "0"
                    value_out = value.rjust(signal.width, fill)
                else:
                    value_out = value
                signal.changes.append((now, value_out))
        elif token[0] in "01xXzZuUwWlLhH-":
            ident = token[1:]
            for signal in by_id.get(ident, []):
                signal.changes.append((now, token[0].lower()))
        # $dumpvars, $dumpon, $end and friends carry no values themselves
    if not signals:
        raise WaveError(f"No signals in {path}")
    return Trace(signals, end, scale)


def _skip_to_end(tokens) -> None:
    for part in tokens:
        if part == "$end":
            return


# ---------------------------------------------------------------------------
# Formatting


def format_value(value: str, radix: str, width: int) -> str:
    if radix == "bin" or width == 1 or value.startswith(("r",)) or not set(value) <= {"0", "1"}:
        if width > 1 and radix == "hex" and set(value) - {"0", "1"}:
            # Show unknowns per nibble, like Vivado does.
            padded = value.rjust((len(value) + 3) // 4 * 4, value[0])
            nibbles = [padded[i : i + 4] for i in range(0, len(padded), 4)]
            return "".join(
                f"{int(n, 2):x}" if set(n) <= {"0", "1"} else ("x" if "x" in n or "u" in n else n[0]) for n in nibbles
            )
        return value
    number = int(value, 2)
    if radix == "hex":
        return f"{number:0{(width + 3) // 4}x}"
    if radix == "unsigned":
        return str(number)
    if radix == "signed":
        return str(number - (1 << width) if value[0] == "1" else number)
    return value


def signal_list(trace: Trace, limit: int = 400) -> str:
    lines = [f"{len(trace.signals)} signal(s), trace ends at {fmt_ns(trace.end_ns)}:"]
    for signal in list(trace.signals.values())[:limit]:
        width = f"[{signal.width}]" if signal.width > 1 else ""
        lines.append(f"- {signal.path}{width}  {len(list(signal.transitions()))} change(s)")
    if len(trace.signals) > limit:
        lines.append(f"... {len(trace.signals) - limit} more; pass a scope to narrow the list")
    return "\n".join(lines)


def change_table(
    trace: Trace,
    signals: list[Signal],
    start_ns: float,
    end_ns: float,
    radix: str = "bin",
    max_rows: int = 200,
) -> str:
    """One row per time at which any selected signal changes, with every value at that time."""
    times = sorted({t for s in signals for t, _, _ in s.transitions() if start_ns <= t <= end_ns})
    if not times or times[0] > start_ns:
        times.insert(0, start_ns)
    header = ["time"] + [s.path if len({x.name for x in signals}) < len(signals) else s.name for s in signals]
    rows = []
    for time in times:
        rows.append([fmt_ns(time)] + [format_value(s.value_at(time), radix, s.width) for s in signals])
    truncated = len(rows) > max_rows
    if truncated:
        head = max_rows // 2
        rows = rows[:head] + [["..."] * len(header)] + rows[-(max_rows - head) :]
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    lines = [" | ".join(str(c).ljust(w) for c, w in zip(header, widths, strict=True))]
    lines.append("-+-".join("-" * w for w in widths))
    lines += [" | ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=True)) for row in rows]
    note = f"{len(times)} change time(s) from {fmt_ns(start_ns)} to {fmt_ns(end_ns)}, radix {radix}"
    if truncated:
        note += f"; showing first and last {max_rows} rows, narrow the window to see the rest"
    return note + "\n" + "\n".join(lines)


def values_at(trace: Trace, signals: list[Signal], times: list[float], radix: str = "bin") -> str:
    lines = []
    for time in times:
        values = ", ".join(f"{s.name}={format_value(s.value_at(time), radix, s.width)}" for s in signals)
        lines.append(f"@ {fmt_ns(time)}: {values}")
    return "\n".join(lines)
