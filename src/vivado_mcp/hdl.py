"""Light-weight HDL source analysis: design units, ports, instances, compile order.

This is regex-based, like auto_vivado's discovery. It handles ordinary VHDL and
Verilog designs and testbenches; it is not a full parser. Anything it cannot
decide is reported rather than guessed.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

TIME_TO_NS = {"fs": 1e-6, "ps": 1e-3, "ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9, "sec": 1e9}
VHDL_EXT = {".vhd", ".vhdl"}
VERILOG_EXT = {".v", ".vh"}
SV_EXT = {".sv", ".svh"}
HDL_EXT = VHDL_EXT | VERILOG_EXT | SV_EXT
SKIP_DIRS = {".git", ".Xil", "xsim.dir", "__pycache__", ".venv", "node_modules"}


class HdlError(ValueError):
    pass


def language(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in VHDL_EXT:
        return "vhdl"
    if ext in SV_EXT:
        return "sv"
    if ext in VERILOG_EXT:
        return "verilog"
    raise HdlError(f"{path.name}: not an HDL file (expected .vhd, .vhdl, .v or .sv)")


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


def strip_comments(text: str, lang: str = "vhdl") -> str:
    if lang == "vhdl":
        text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)  # VHDL-2008 block comments
        return re.sub(r"--[^\n]*", "", text)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


# ---------------------------------------------------------------------------
# Time expressions


def parse_time(value: str | float | int, constants: dict[str, float] | None = None) -> float:
    """'2 us' -> 2000.0 (ns). Numbers are already ns. Supports + - * / and named constants."""
    if isinstance(value, int | float):
        return float(value)
    constants = constants or {}
    text = value.strip().lower().replace(" ", "")
    for name, number in sorted(constants.items(), key=lambda item: -len(item[0])):
        text = re.sub(rf"\b{re.escape(name)}\b", repr(number), text)
    text = re.sub(
        r"(?<![a-z_])(\d+(?:\.\d+)?(?:e[+-]?\d+)?)(fs|ps|ns|us|ms|sec|s)\b",
        lambda m: repr(float(m.group(1)) * TIME_TO_NS[m.group(2)]),
        text,
    )
    if not text or not re.fullmatch(r"[0-9e.+*/()-]+", text):
        raise HdlError(f"Unsupported time expression: {value!r} (use e.g. '100 ns' or '2 us')")
    try:
        result = eval(text, {"__builtins__": {}}, {})  # only digits and operators reach here
    except Exception as exc:
        raise HdlError(f"Could not evaluate time expression {value!r}") from exc
    return float(result)


def fmt_ns(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value))} ns"
    return f"{value:.3f}".rstrip("0").rstrip(".") + " ns"


# ---------------------------------------------------------------------------
# Units, ports and instances


@dataclass
class Port:
    name: str
    direction: str
    type: str
    width: int | None

    def describe(self) -> str:
        width = "" if self.width in (None, 1) else f"[{self.width}]"
        return f"{self.name}: {self.direction} {self.type}{width}"


@dataclass
class Instance:
    label: str
    unit: str
    port_map: dict[str, str]
    positional: bool = False


@dataclass
class DesignFile:
    path: Path
    lang: str
    entities: list[str] = field(default_factory=list)  # VHDL entities or Verilog modules
    packages: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)  # units referenced: packages, entities, modules
    instances: list[Instance] = field(default_factory=list)

    @property
    def units(self) -> list[str]:
        return [*self.packages, *self.entities]


def _balanced(text: str, open_index: int) -> tuple[str, int]:
    depth = 0
    for index in range(open_index, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1 : index], index
    raise HdlError("Unbalanced parentheses")


def _split_top(text: str, delimiter: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == delimiter and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def _range_width(type_text: str, generics: dict[str, int] | None = None) -> int | None:
    match = re.search(r"\(\s*(.+?)\s+(?:down)?to\s+(.+?)\s*\)", type_text, re.I)
    if not match:
        return 1 if re.fullmatch(r"\s*(std_u?logic|bit|boolean)\s*", type_text, re.I) else None
    try:
        hi, lo = (_int_expr(group, generics or {}) for group in match.groups())
    except HdlError:
        return None
    return abs(hi - lo) + 1


def _int_expr(text: str, names: dict[str, int]) -> int:
    expr = text.strip().lower()
    for name, value in sorted(names.items(), key=lambda item: -len(item[0])):
        expr = re.sub(rf"\b{re.escape(name.lower())}\b", str(value), expr)
    if not re.fullmatch(r"[0-9+*/() -]+", expr):
        raise HdlError(f"Not a constant: {text}")
    return int(eval(expr.replace("/", "//"), {"__builtins__": {}}, {}))


def vhdl_generics(text: str, entity: str) -> dict[str, int]:
    clean = strip_comments(text)
    match = re.search(rf"\bentity\s+{re.escape(entity)}\s+is\b(.*?)\bend\b", clean, re.I | re.S)
    if not match:
        return {}
    generic = re.search(r"\bgeneric\s*\(", match.group(1), re.I)
    if not generic:
        return {}
    body, _ = _balanced(match.group(1), generic.end() - 1)
    values = {}
    for decl in _split_top(body, ";"):
        found = re.match(r"\s*([\w\s,]+?)\s*:\s*\w+[^:=]*:=\s*(\d+)\s*$", decl, re.S)
        if found:
            for name in found.group(1).split(","):
                values[name.strip()] = int(found.group(2))
    return values


def vhdl_ports(text: str, entity: str | None = None) -> list[Port]:
    clean = strip_comments(text)
    if entity:
        match = re.search(rf"\bentity\s+{re.escape(entity)}\s+is\b", clean, re.I)
        if not match:
            raise HdlError(f"Entity {entity} is not declared here")
        clean = clean[match.end() :]
        end = re.search(r"\bend\b", clean, re.I)
        clean = clean[: end.start()] if end else clean  # the entity header only
    match = re.search(r"\bport\s*\(", clean, re.I)
    if not match:
        return []
    body, _ = _balanced(clean, match.end() - 1)
    generics = vhdl_generics(text, entity) if entity else {}
    ports = []
    for decl in _split_top(body, ";"):
        decl = decl.strip()
        if not decl:
            continue
        found = re.match(r"(.+?)\s*:\s*(in|out|inout|buffer|linkage)\s+(.+?)(?:\s*:=.*)?$", decl, re.I | re.S)
        if not found:
            raise HdlError(f"Could not parse port declaration: {decl!r}")
        names, direction, type_text = found.groups()
        type_text = " ".join(type_text.split())
        base = re.split(r"[\s(]", type_text, maxsplit=1)[0]
        width = _range_width(type_text, generics)
        for name in names.split(","):
            ports.append(Port(name.strip(), direction.lower(), base, width))
    return ports


def verilog_ports(text: str, module: str) -> list[Port]:
    clean = strip_comments(text, "verilog")
    match = re.search(rf"\bmodule\s+{re.escape(module)}\b", clean)
    if not match:
        raise HdlError(f"Module {module} is not declared here")
    rest = clean[match.end() :]
    params = {}
    pos = 0
    hash_params = re.match(r"\s*#\s*\(", rest)
    if hash_params:
        body, close = _balanced(rest, hash_params.end() - 1)
        for name, value in re.findall(r"\b(\w+)\s*=\s*(\d+)", body):
            params[name] = int(value)
        pos = close + 1
    header = re.match(r"\s*\(", rest[pos:])
    ports: list[Port] = []
    direction, kind, width = "inout", "wire", 1
    if header:
        body, _ = _balanced(rest, pos + header.end() - 1)
        for item in _split_top(body, ","):
            item = " ".join(item.split())
            decl = re.match(r"(input|output|inout)?\s*(wire|reg|logic|var)?\s*(signed\s*)?(\[[^\]]+\])?\s*(\w+)$", item)
            if not decl:
                continue
            if decl.group(1):
                direction, kind = decl.group(1), decl.group(2) or "wire"
                width = _verilog_width(decl.group(4), params)
            elif decl.group(4):
                width = _verilog_width(decl.group(4), params)
            ports.append(Port(decl.group(5), {"input": "in", "output": "out"}.get(direction, direction), kind, width))
    body_end = re.search(r"\bendmodule\b", rest)
    body_text = rest[: body_end.start()] if body_end else rest
    for direction_word, kind_word, range_text, names in re.findall(
        r"\b(input|output|inout)\s+(wire|reg|logic)?\s*(?:signed\s*)?(\[[^\]]+\])?\s*([\w\s,]+);", body_text
    ):
        for name in names.split(","):
            name = name.strip()
            if not name:
                continue
            port = Port(
                name, {"input": "in", "output": "out"}.get(direction_word, direction_word), kind_word or "wire", None
            )
            port.width = _verilog_width(range_text, params)
            existing = [p for p in ports if p.name == name]
            if existing:
                existing[0].direction, existing[0].width = port.direction, port.width
            else:
                ports.append(port)
    return ports


def _verilog_width(range_text: str | None, params: dict[str, int]) -> int | None:
    if not range_text:
        return 1
    found = re.match(r"\[\s*(.+?)\s*:\s*(.+?)\s*\]", range_text)
    if not found:
        return None
    try:
        return abs(_int_expr(found.group(1), params) - _int_expr(found.group(2), params)) + 1
    except HdlError:
        return None


VHDL_INSTANCE = re.compile(
    r"\b(?P<label>[A-Za-z]\w*)\s*:\s*"
    r"(?:(?P<kind>entity|component)\s+)?(?:(?P<lib>[A-Za-z]\w*)\.)?"
    r"(?P<unit>[A-Za-z]\w*)"
    r"(?:\s*\(\s*[A-Za-z]\w*\s*\))?\s*"
    r"(?:generic\s+map\s*\((?:[^()]|\([^()]*\))*\)\s*)?"
    r"port\s+map\s*\(",
    re.I | re.S,
)


def vhdl_instances(text: str) -> list[Instance]:
    clean = strip_comments(text)
    instances = []
    for match in VHDL_INSTANCE.finditer(clean):
        body, _ = _balanced(clean, match.end() - 1)
        mapping: dict[str, str] = {}
        positional = False
        for assoc in _split_top(body, ","):
            if "=>" not in assoc:
                positional = positional or bool(assoc.strip())
                continue
            formal, actual = (part.strip() for part in assoc.split("=>", 1))
            if re.fullmatch(r"[A-Za-z]\w*", formal):
                mapping[formal.lower()] = " ".join(actual.split())
        instances.append(Instance(match.group("label"), match.group("unit"), mapping, positional))
    return instances


VERILOG_KEYWORDS = {
    "module",
    "if",
    "else",
    "for",
    "while",
    "case",
    "assign",
    "always",
    "initial",
    "begin",
    "end",
    "function",
    "task",
    "wire",
    "reg",
    "logic",
    "input",
    "output",
    "inout",
    "localparam",
    "parameter",
    "return",
    "repeat",
    "forever",
    "generate",
    "assert",
    "property",
    "sequence",
    "class",
    "import",
    "typedef",
    "struct",
    "enum",
    "always_ff",
    "always_comb",
    "always_latch",
    "integer",
    "genvar",
    "posedge",
    "negedge",
    "or",
    "and",
    "not",
    "buf",
    "xor",
    "nand",
    "nor",
    "xnor",
}


def verilog_instances(text: str) -> list[Instance]:
    clean = strip_comments(text, "verilog")
    clean = re.sub(r'"(?:[^"\\]|\\.)*"', '""', clean)
    found = []
    pattern = re.compile(r"\b([A-Za-z_]\w*)\s*(#\s*\()?")
    pos = 0
    while True:
        match = pattern.search(clean, pos)
        if not match:
            break
        pos = match.end()
        unit = match.group(1)
        if unit in VERILOG_KEYWORDS or unit.startswith("$"):
            continue
        after = match.end()
        if match.group(2):
            try:
                _, close = _balanced(clean, match.end() - 1)
            except HdlError:
                continue
            after = close + 1
        label = re.match(r"\s*([A-Za-z_]\w*)\s*\(", clean[after:])
        if not label or label.group(1) in VERILOG_KEYWORDS:
            continue
        try:
            body, close = _balanced(clean, after + label.end() - 1)
        except HdlError:
            continue
        if not re.match(r"\s*;", clean[close + 1 :]):
            continue
        mapping = {
            m.group(1).lower(): " ".join(m.group(2).split())
            for m in re.finditer(r"\.(\w+)\s*\(((?:[^()]|\([^()]*\))*)\)", body)
        }
        found.append(Instance(label.group(1), unit, mapping, positional=not mapping and bool(body.strip())))
        pos = close + 1
    return found


def scan_file(path: Path) -> DesignFile:
    lang = language(path)
    text = read_text(path)
    info = DesignFile(path.resolve(), lang)
    if lang == "vhdl":
        clean = strip_comments(text)
        info.entities = re.findall(r"\bentity\s+([A-Za-z]\w*)\s+is\b", clean, re.I)
        info.packages = re.findall(r"\bpackage\s+(?!body\b)([A-Za-z]\w*)\s+is\b(?!\s+new\b)", clean, re.I)
        info.uses = re.findall(r"\buse\s+work\.([A-Za-z]\w*)", clean, re.I)
        info.instances = vhdl_instances(text)
        info.uses += [inst.unit for inst in info.instances]
        info.uses += re.findall(r"\bcomponent\s+([A-Za-z]\w*)", clean, re.I)
    else:
        clean = strip_comments(text, "verilog")
        info.entities = re.findall(r"\b(?:module|interface|program)\s+(?:automatic\s+)?([A-Za-z_]\w*)", clean)
        info.packages = re.findall(r"\bpackage\s+([A-Za-z_]\w*)\s*;", clean)
        info.uses = re.findall(r"\b([A-Za-z_]\w*)::", clean)
        info.instances = verilog_instances(text)
        info.uses += [inst.unit for inst in info.instances]
    own = {unit.lower() for unit in info.units}
    info.uses = list(dict.fromkeys(u for u in info.uses if u.lower() not in own))
    return info


def ports_of(info: DesignFile, unit: str) -> list[Port]:
    text = read_text(info.path)
    return vhdl_ports(text, unit) if info.lang == "vhdl" else verilog_ports(text, unit)


# ---------------------------------------------------------------------------
# Projects: many files


@dataclass
class Catalog:
    files: list[DesignFile]
    owner: dict[str, DesignFile]  # lower-case unit name -> file
    duplicates: list[str]

    @classmethod
    def from_paths(cls, paths: list[Path]) -> Catalog:
        files = [scan_file(p) for p in dict.fromkeys(p.resolve() for p in paths)]
        owner: dict[str, DesignFile] = {}
        duplicates = []
        for info in files:
            for unit in info.units:
                key = unit.lower()
                if key in owner and owner[key].path != info.path:
                    duplicates.append(f"{unit} is declared in {owner[key].path} and {info.path}")
                    continue
                owner[key] = info
        return cls(files, owner, duplicates)

    def file_for(self, unit: str) -> DesignFile:
        try:
            return self.owner[unit.lower()]
        except KeyError:
            raise HdlError(
                f"No source declares {unit}. Known units: {', '.join(self.unit_names()) or 'none'}"
            ) from None

    def unit_names(self) -> list[str]:
        return sorted({u for f in self.files for u in f.units}, key=str.lower)

    def dependencies(self, info: DesignFile) -> list[DesignFile]:
        return [
            self.owner[u.lower()] for u in info.uses if u.lower() in self.owner and self.owner[u.lower()] is not info
        ]

    def closure(self, top: str) -> list[Path]:
        """Files needed to elaborate `top`, in compile order."""
        root = self.file_for(top)
        selected: dict[Path, DesignFile] = {}
        pending = [root]
        while pending:
            info = pending.pop()
            if info.path in selected:
                continue
            selected[info.path] = info
            pending.extend(self.dependencies(info))
        return self.order(list(selected.values()))

    def order(self, files: list[DesignFile] | None = None) -> list[Path]:
        """Topological compile order: packages and dependencies before their users."""
        files = files if files is not None else self.files
        remaining = {f.path: f for f in files}
        index = {f.path: i for i, f in enumerate(files)}
        ordered: list[Path] = []
        while remaining:
            ready = [f for f in remaining.values() if not any(dep.path in remaining for dep in self.dependencies(f))]
            if not ready:  # a cycle; fall back to name order for the rest
                ordered.extend(sorted(remaining, key=lambda p: str(p).lower()))
                break
            ready.sort(key=lambda f: (0 if f.packages and not f.entities else 1, index[f.path]))
            for f in ready:
                ordered.append(f.path)
                del remaining[f.path]
        return ordered

    def instantiated(self) -> set[str]:
        return {inst.unit.lower() for f in self.files for inst in f.instances}

    def tops(self) -> list[str]:
        """Entities/modules nothing else instantiates."""
        used = self.instantiated()
        return [u for f in self.files for u in f.entities if u.lower() not in used]

    def is_testbench(self, unit: str) -> bool:
        info = self.file_for(unit)
        if re.search(r"(?:^|_)(?:tb|testbench|test|tests)(?:_|$)|^tb|tb$", unit, re.I) or re.search(
            r"(?:^|_)(?:tb|testbench)(?:_|$)|^tb_|_tb$", info.path.stem, re.I
        ):
            return True
        try:
            ports = ports_of(info, unit)
        except HdlError:
            return False
        text = read_text(info.path)
        return not ports and bool(info.instances) and bool(re.search(r"\b(wait|after|assert|#\d|initial)\b", text))


def discover(directory: Path, exclude: list[Path] | None = None) -> list[Path]:
    excluded = [p.resolve() for p in (exclude or [])]
    found = []
    for path in sorted(directory.rglob("*"), key=lambda p: str(p).lower()):
        if path.suffix.lower() not in HDL_EXT or not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(directory).parts):
            continue
        resolved = path.resolve()
        if any(resolved == e or e in resolved.parents for e in excluded):
            continue
        found.append(resolved)
    return found


def expand_sources(entries: list[str], base: Path | None = None) -> list[Path]:
    """Files, folders (searched recursively) and glob patterns -> HDL file list."""
    paths: list[Path] = []
    for entry in entries:
        path = Path(entry).expanduser()
        if not path.is_absolute() and base is not None:
            path = base / path
        if path.is_dir():
            paths.extend(discover(path))
        elif any(ch in entry for ch in "*?["):
            anchor = Path(path.anchor) if path.is_absolute() else Path(".")
            pattern = str(path.relative_to(anchor)) if path.is_absolute() else str(path)
            matches = [p.resolve() for p in sorted(anchor.glob(pattern)) if p.is_file()]
            if not matches:
                raise HdlError(f"Pattern matched no files: {entry}")
            paths.extend(m for m in matches if m.suffix.lower() in HDL_EXT)
        elif path.is_file():
            paths.append(path.resolve())
        else:
            raise HdlError(f"Source not found: {entry}")
    return list(dict.fromkeys(paths))


# ---------------------------------------------------------------------------
# VHDL testbench timeline (how long to simulate)


def time_constants(text: str) -> dict[str, float]:
    constants: dict[str, float] = {}
    for name, expr in re.findall(r"\bconstant\s+([A-Za-z]\w*)\s*:\s*time\s*:=\s*([^;]+);", strip_comments(text), re.I):
        try:
            constants[name.lower()] = parse_time(expr, constants)
        except HdlError:
            continue
    return constants


def infer_runtime(tb_text: str) -> float | None:
    """Simulated time a VHDL testbench's stimulus takes, or None if it cannot tell.

    Sums `wait for` statements and clock-edge waits per process (the longest
    process wins), then adds one clock half-period so the last edge is seen.
    Loops make the total unknowable statically, so they return None.
    """
    clean = strip_comments(tb_text)
    constants = time_constants(tb_text)
    clocks: dict[str, float] = {}
    for name, expr in re.findall(r"\b([A-Za-z]\w*)\s*<=\s*not\s+\1\s+after\s+([^;]+);", clean, re.I):
        try:
            clocks[name.lower()] = parse_time(expr, constants)
        except HdlError:
            return None
    processes = re.findall(
        r"\bprocess\b(?:\s*\([^)]*\))?(?:\s+is)?.*?\bbegin\b(.*?)\bend\s+process\b", clean, re.I | re.S
    )
    best = 0.0
    for body in processes:
        if re.search(r"\b(loop|while)\b", body, re.I):
            if re.search(r"\bwait\s+for\b", body, re.I) and not clocks:
                return None
            continue  # a clock generator process written as a loop
        if not re.search(r"\bwait\s*;", body, re.I):
            continue  # restarts forever, e.g. a clock process
        now = 0.0
        for statement in body.split(";"):
            statement = " ".join(statement.split())
            wait_for = re.search(r"\bwait\s+for\s+(.+)$", statement, re.I)
            edge = re.search(r"\bwait\s+until\s+(rising_edge|falling_edge)\s*\(\s*(\w+)\s*\)", statement, re.I) or (
                re.search(r"\bwait\s+until\s+(\w+)'event\s+and\s+\1\s*=\s*'([01])'", statement, re.I)
            )
            if wait_for:
                try:
                    now += parse_time(wait_for.group(1), constants)
                except HdlError:
                    return None
            elif edge:
                clock = (edge.group(2) if edge.group(1).lower().endswith("edge") else edge.group(1)).lower()
                half = clocks.get(clock)
                if half is None:
                    return None
                # Assume the clock starts at '0': rising edges at half, 3*half, ...
                rising = (edge.group(1).lower() == "rising_edge") or edge.group(2) == "1"
                first, period = (half if rising else 2 * half), 2 * half
                steps = 0 if now < first - 1e-9 else math.floor((now - first) / period + 1e-9) + 1
                now = first + steps * period
        best = max(best, now)
    if best <= 0:
        return None
    if clocks:
        best += min(statistics.median(clocks.values()), 100.0)
    return best
