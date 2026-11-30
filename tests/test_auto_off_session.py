"""`saani auto off` stops an away run's headless session and its tree before it removes the guard's entries (#164)."""
import subprocess
import sys
import threading

import pytest

from saani import auto, guard

from test_auto_run import args, record, world   # noqa: F401  (the fixture and helpers of the auto tests)


def fake_session():
    """A live process standing in for the headless session; a thread reaps it so a Unix zombie does not look alive."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


@pytest.fixture
def run_on(world, monkeypatch):
    record(world)
    guard.turn_on("sess-1", "r1", world.root, world.wt, folder=world.run)
    ends = []
    monkeypatch.setattr(auto, "fallback_report", lambda rec, what: ends.append(("report", what)))
    monkeypatch.setattr(auto, "park_cut_off", lambda rec, what: ends.append(("park", what)))
    monkeypatch.setattr(auto, "STOP_WAIT", 1.0)
    return type("Run", (), {"world": world, "ends": ends})


def test_a_live_session_is_stopped_before_the_guard_entries_go(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        auto.pid_path("r1").write_text(str(proc.pid), encoding="utf-8")
        monkeypatch.setattr(auto, "process_name", lambda pid: "claude")
        seen = []
        real = auto.kill_tree
        monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False: (seen.append(guard.state("sess-1") is not None), real(pid, force)))
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert seen and seen[0] is True                       # the entry was still there when the session was stopped
        assert proc.wait(timeout=10) is not None
        assert guard.state("sess-1") is None and auto.read_record() is None
        out = capsys.readouterr().out
        assert f"stopped the session (process {proc.pid})" in out and "worktrees and their uncommitted work" in out
        assert [k for k, _ in run_on.ends] == ["report", "park"]      # the watcher's end, done by off, the record being gone
    finally:
        proc.kill()


def test_a_stale_pid_is_not_touched(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        auto.pid_path("r1").write_text(str(proc.pid), encoding="utf-8")
        monkeypatch.setattr(auto, "process_name", lambda pid: "someeditor")          # the id was reused by another program
        monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False: pytest.fail("a process that is not the session was stopped"))
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert proc.poll() is None and guard.state("sess-1") is None
        assert "not the run's session" in capsys.readouterr().out and run_on.ends == []
    finally:
        proc.kill()


def test_a_pid_that_has_ended_is_left_alone(run_on, monkeypatch, capsys):
    proc = fake_session()
    proc.kill()
    proc.wait()
    auto.pid_path("r1").write_text(str(proc.pid), encoding="utf-8")
    monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False: pytest.fail("stopped"))
    assert auto.cmd_off(args(run_id="r1")) == 0
    assert "had already ended" in capsys.readouterr().out


def test_no_pid_file_keeps_todays_behaviour(run_on, monkeypatch, capsys):
    monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False: pytest.fail("stopped"))
    assert auto.cmd_off(args(run_id="r1")) == 0
    out = capsys.readouterr().out
    assert "no session was stopped" in out and "is off (1 guard entry removed" in out
    assert guard.state("sess-1") is None and auto.read_record() is None and run_on.ends == []


def test_a_session_that_will_not_stop_is_reported_and_the_guard_entries_still_go(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        auto.pid_path("r1").write_text(str(proc.pid), encoding="utf-8")
        monkeypatch.setattr(auto, "process_name", lambda pid: "claude")
        monkeypatch.setattr(auto, "STOP_WAIT", 0.3)
        monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False: None)       # it ignores everything
        assert auto.cmd_off(args(run_id="r1")) == 0
        out = capsys.readouterr().out
        assert f"process {proc.pid}) would not stop" in out and "by hand" in out
        assert guard.state("sess-1") is None and auto.read_record() is None
    finally:
        proc.kill()


def test_process_name_of_this_process_is_python():
    import os
    assert "python" in (auto.process_name(os.getpid()) or "python")
