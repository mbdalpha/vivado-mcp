"""Stand-in for xsim: replays a real XSim log and VCD captured from Vivado 2026.1.

The trace is picked from the snapshot name. FAKE_XSIM_LOG replaces the log.
"""

import os
import re
import shutil
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
args = sys.argv[1:]
snapshot = args[0]
tcl = Path(args[args.index("-tclbatch") + 1]).read_text()
log = Path(args[args.index("-log") + 1])
wdb = Path(args[args.index("-wdb") + 1])
name = {"mux4_tb_snap": "mux", "counter_tb_snap": "counter", "adder_tb_snap": "verilog"}.get(snapshot, "mux")
trace = {"mux": "mux4_tb.vcd", "counter": "counter_tb.vcd", "verilog": "adder_tb.vcd"}[name]
vcd = re.search(r"open_vcd \{(.+?)\}", tcl)
if vcd:
    shutil.copy(FIXTURES / "traces" / trace, vcd.group(1))
wdb.write_text("fake wdb")
text = Path(os.environ.get("FAKE_XSIM_LOG") or FIXTURES / "logs" / f"simulate_{name}.log").read_text()
run = re.search(r"^(run .+)$", tcl, re.M).group(1)
text = re.sub(r"^## run .*$", "## " + run, text, flags=re.M)
log.write_text(text)
print(text, end="")
