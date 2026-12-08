"""The Tcl session protocol, run against a real tclsh standing in for Vivado."""

import os
import subprocess
import sys
import time

import pytest
from conftest import fake_toolchain, needs_tclsh

from vivado_mcp import session as session_mod
from vivado_mcp.procs import group_alive
from vivado_mcp.session import SessionError, SessionTimeout, VivadoSession, clip

pytestmark = needs_tclsh


@pytest.fixture
def vivado():
    s = VivadoSession(fake_toolchain(), "test")
    s.start(timeout=60)
    yield s
    s.stop(timeout=5)
    s.cleanup()


def test_start_reports_version(vivado):
    assert vivado.version == "2099.1"
    assert vivado.alive


def test_result_output_and_state(vivado):
    r = vivado.run('set x 21\nputs "hello $x"\nexpr {$x * 2}')
    assert r.ok and r.code == 0
    assert r.result == "42"
    assert r.output == "hello 21"
    assert vivado.run("set x").result == "21"  # state persists between calls
    assert vivado.commands == 2


def test_unicode_and_multiline_results(vivado):
    r = vivado.run('return "naïve\\nline two"')
    assert r.ok and r.result == "naïve\nline two"


def test_tcl_errors_carry_traceback_and_messages(vivado):
    r = vivado.run("bogus_command 1")
    assert not r.ok and r.code == 1
    assert 'invalid command name "bogus_command"' in r.result
    assert "while executing" in r.error_info
    r = vivado.run("synth_design -top broken_top -part x")
    assert not r.ok
    assert [d.id for d in r.diagnostics] == ["Synth 8-439"]
    assert r.diagnostics[0].file == "/src/broken_top.v" and r.diagnostics[0].line == 3
    text = r.describe()
    assert "Tcl error" in text and "Synth 8-439" in text


def test_timeout_then_recovery(vivado):
    with pytest.raises(SessionTimeout, match="still running"):
        vivado.run("fake_sleep 1500", timeout=0.3)
    # The next call waits for the abandoned command, then runs normally.
    r = vivado.run("expr 1 + 1", timeout=10)
    assert r.result == "2"


def test_timeout_while_previous_still_running(vivado):
    with pytest.raises(SessionTimeout):
        vivado.run("fake_sleep 2000", timeout=0.2)
    with pytest.raises(SessionTimeout, match="earlier command"):
        vivado.run("expr 1", timeout=0.3)
    assert vivado.run("expr 3", timeout=10).result == "3"


def test_stop_ends_the_process(vivado):
    vivado.stop(timeout=5)
    assert not vivado.alive
    with pytest.raises(SessionError, match="not running"):
        vivado.run("expr 1")


def test_crash_is_reported(vivado):
    with pytest.raises(SessionError, match="exited"):
        vivado.run("exit 3", timeout=10)


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_detached_launcher_is_tracked_by_process_group(monkeypatch):
    monkeypatch.setenv("FAKE_VIVADO_DETACH", "1")
    s = VivadoSession(fake_toolchain(), "detached")
    s.start(timeout=60)
    try:
        s.proc.wait(timeout=10)  # the launcher itself has gone
        assert s.alive  # but tclsh is still in the group
        assert s.run("expr 6 * 7").result == "42"
    finally:
        s.stop(timeout=5)
    assert not group_alive(s.proc)


def test_startup_failure_shows_log(monkeypatch):
    monkeypatch.setenv("FAKE_VIVADO_FAIL_START", "1")
    s = VivadoSession(fake_toolchain(), "nolicense")
    with pytest.raises(SessionError, match="valid license"):
        s.start(timeout=30)


def test_orphan_exits_when_heartbeat_goes_stale(monkeypatch):
    monkeypatch.setattr(session_mod, "STALE_SECONDS", 1)
    s = VivadoSession(fake_toolchain(), "orphan")
    s.start(timeout=60)
    s._stop_beat.set()  # the server "dies": no more heartbeats
    old = time.time() - 30
    os.utime(s.dir / "heartbeat", (old, old))
    deadline = time.monotonic() + 15
    while s.alive and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not s.alive
    assert "controlling server went away" in s.log.read_text()


def test_invalid_mode():
    with pytest.raises(SessionError):
        VivadoSession(fake_toolchain(), "x", mode="tcl")


def test_clip():
    assert clip("short", 100) == "short"
    text = clip("a" * 1000 + "b" * 1000, 200)
    assert text.startswith("a") and text.endswith("b") and "characters cut" in text


def test_launch_failure(tmp_path):
    tc = fake_toolchain()
    tc.vivado = [str(tmp_path / "no-such-vivado")]
    with pytest.raises(SessionError, match="Could not start"):
        VivadoSession(tc, "x").start(timeout=5)


def test_tclsh_is_real():
    out = subprocess.run(
        [os.environ.get("VIVADO_MCP_TCLSH") or "tclsh"], input="puts [info patchlevel]", capture_output=True, text=True
    )
    assert out.stdout.startswith("8.") or out.stdout.startswith("9.")
