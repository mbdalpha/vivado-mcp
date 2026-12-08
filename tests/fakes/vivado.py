"""Stand-in for the vivado launcher: runs the session boot script in a real tclsh.

fake_vivado.tcl stubs the Vivado commands the server uses. FAKE_VIVADO_DETACH=1
makes this launcher exit at once and leave tclsh running in the same process
group, like Vivado's own launchers sometimes do.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
if "-version" in args:
    print("****** Vivado v2099.1 (64-bit)")
    sys.exit(0)
log = args[args.index("-log") + 1]
source = args[args.index("-source") + 1]
mode = args[args.index("-mode") + 1]
tclsh = os.environ.get("VIVADO_MCP_TCLSH") or shutil.which("tclsh") or shutil.which("tclsh8.6")
prelude = Path(__file__).with_name("fake_vivado.tcl")
if os.environ.get("FAKE_VIVADO_FAIL_START"):
    with open(log, "a") as out:
        out.write("ERROR: [Common 17-345] A valid license was not found for feature 'Synthesis'.\n")
    sys.exit(1)
with open(log, "a") as out:
    out.write("****** Vivado v2099.1 (64-bit)\n")
    out.flush()
    proc = subprocess.Popen([tclsh, str(prelude), source, mode], stdout=out, stderr=subprocess.STDOUT)
    if os.environ.get("FAKE_VIVADO_DETACH"):
        sys.exit(0)
    sys.exit(proc.wait())
