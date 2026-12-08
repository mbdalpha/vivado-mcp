"""Process-group helpers.

Vivado's launchers (the vendor `loader` script, the NixOS FHS wrapper) may exit
while the real Vivado keeps running, so a session is tracked by its process
group, not by the PID that was started.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

POSIX = sys.platform != "win32"


def popen_group_kwargs() -> dict:
    if POSIX:
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}


def group_alive(proc: subprocess.Popen | None) -> bool:
    """True while any process of the group `proc` leads still exists."""
    if proc is None:
        return False
    running = proc.poll() is None  # also reaps a finished leader so it stops counting
    if not POSIX:
        return running
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_group(proc: subprocess.Popen, timeout: float) -> bool:
    """Wait for the whole group to exit. Returns True if it did."""
    deadline = time.monotonic() + timeout
    while group_alive(proc):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def kill_tree(proc: subprocess.Popen | None, grace: float = 3) -> None:
    """SIGTERM the process group, then SIGKILL whatever is left."""
    if proc is None:
        return
    if not POSIX:
        if proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        return
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        if wait_group(proc, wait):
            break
    proc.poll()
