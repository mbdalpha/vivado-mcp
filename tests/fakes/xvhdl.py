"""Stand-in for xvhdl/xvlog: reads the .prj and fails on files mentioning undeclared_signal."""

import re
import sys
from pathlib import Path

args = sys.argv[1:]
prj = Path(args[args.index("--prj") + 1])
log = Path(args[args.index("--log") + 1])
lines, failed = [], False
for entry in prj.read_text().splitlines():
    match = re.match(r'(\w+) (\w+) "(.+)"', entry)
    if not match:
        continue
    path = match.group(3)
    lines.append(f'INFO: [VRFC 10-163] Analyzing {match.group(1).upper()} file "{path}" into library {match.group(2)}')
    text = Path(path).read_text()
    if "undeclared_signal" in text:
        number = next(i for i, line in enumerate(text.splitlines(), 1) if "undeclared_signal" in line)
        lines.append(f"ERROR: [VRFC 10-2989] 'undeclared_signal' is not declared [{path}:{number}]")
        failed = True
output = "\n".join(lines) + "\n"
log.write_text(output)
print(output, end="")
sys.exit(1 if failed else 0)
