"""Stand-in for xelab."""

import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = Path(args[args.index("--log") + 1])
snapshot = args[args.index("--snapshot") + 1]
if os.environ.get("FAKE_XELAB_FAIL"):
    text = "ERROR: [XSIM 43-3225] Cannot find design unit xil_defaultlib.nothing in library work.\n"
    log.write_text(text)
    print(text, end="")
    sys.exit(1)
text = f"INFO: [XSIM 43-3431] env noise\nBuilt simulation snapshot {snapshot}\n"
log.write_text(text)
print(text, end="")
