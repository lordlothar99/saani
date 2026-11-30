"""`saani auto off` stops an away run's headless session and its tree before it removes the guard's entries (#164)."""
import os
import subprocess
import sys
import threading
import time

import pytest

from saani import auto, guard

from test_auto_run import args, record, world   # noqa: F401  (the fixture and helpers of the auto tests)


def fake_process():
    """A live process; a thread reaps it so a Unix zombie does not look alive."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


def fake_session(run_id="r1"):
    """A live process standing in for the session, the pid file written right after it started, as the watcher does."""
    proc = fake_process()
    auto.pid_path(run_id).write_text(str(proc.pid), encoding="utf-8")
    return proc


@pytest.fixture
def run_on(world, monkeypatch):
    record(world)
    guard.turn_on("sess-1", "r1", world.root, world.wt, folder=world.run)
    ends = []
    monkeypatch.setattr(auto, "fallback_report", lambda rec, what: ends.append(("report", what)))
    monkeypatch.setattr(auto, "park_cut_off", lambda rec, what: ends.append(("park", what)))
    monkeypatch.setattr(auto, "STOP_WAIT", 1.0)
    monkeypatch.setattr(auto, "FORCE_WAIT", 0.5)
    return type("Run", (), {"world": world, "ends": ends})


def test_a_live_session_is_stopped_before_the_guard_entries_go(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        seen = []
        real = auto.kill_tree
        monkeypatch.setattr(auto, "kill_tree", lambda pid, force=False, below=(): (seen.append(guard.state("sess-1") is not None),
                                                                                  real(pid, force, below)))
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert seen and seen[0] is True                       # the entry was still there when the session was stopped
        assert proc.wait(timeout=10) is not None
        assert guard.state("sess-1") is None and auto.read_record() is None
        out = capsys.readouterr().out
        assert f"stopped the session (process {proc.pid})" in out and "worktrees and their uncommitted work" in out
        assert [k for k, _ in run_on.ends] == ["report", "park"]      # no watcher: the end is done by off
    finally:
        proc.kill()


def test_a_pid_that_started_after_the_pid_file_is_not_touched(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        old = time.time() - 3600
        os.utime(auto.pid_path("r1"), (old, old))                # the file is older than the process: the id was reused since
        monkeypatch.setattr(auto, "kill_tree", lambda *a, **k: pytest.fail("a process that is not the session was stopped"))
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert proc.poll() is None and guard.state("sess-1") is None
        assert "did not start when the run's session did" in capsys.readouterr().out
    finally:
        proc.kill()


def test_nothing_is_stopped_when_the_start_time_cannot_be_read(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        monkeypatch.setattr(auto, "process_started", lambda pid: None)
        monkeypatch.setattr(auto, "kill_tree", lambda *a, **k: pytest.fail("stopped"))
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert proc.poll() is None and "left alone" in capsys.readouterr().out
    finally:
        proc.kill()


def test_a_session_that_had_ended_still_gets_its_end_from_off_when_the_watcher_is_gone(run_on, monkeypatch, capsys):
    proc = fake_process()
    proc.kill()
    proc.wait()
    auto.pid_path("r1").write_text(str(proc.pid), encoding="utf-8")
    monkeypatch.setattr(auto, "kill_tree", lambda *a, **k: pytest.fail("stopped"))
    assert auto.cmd_off(args(run_id="r1")) == 0
    assert "had already ended" in capsys.readouterr().out
    assert [k for k, _ in run_on.ends] == ["report", "park"] and auto.read_record() is None


def test_no_pid_file_keeps_todays_behaviour(run_on, monkeypatch, capsys):
    monkeypatch.setattr(auto, "kill_tree", lambda *a, **k: pytest.fail("stopped"))
    assert auto.cmd_off(args(run_id="r1")) == 0
    out = capsys.readouterr().out
    assert "no session was stopped" in out and "is off (1 guard entry removed" in out
    assert guard.state("sess-1") is None and auto.read_record() is None and run_on.ends == []


def test_a_session_that_will_not_stop_is_reported_and_the_guard_entries_still_go(run_on, monkeypatch, capsys):
    proc = fake_session()
    try:
        monkeypatch.setattr(auto, "STOP_WAIT", 0.3)
        monkeypatch.setattr(auto, "FORCE_WAIT", 0.3)
        monkeypatch.setattr(auto, "kill_tree", lambda *a, **k: None)       # it ignores everything
        assert auto.cmd_off(args(run_id="r1")) == 0
        out = capsys.readouterr().out
        assert f"process {proc.pid}) would not stop" in out and "by hand" in out
        assert guard.state("sess-1") is None and auto.read_record() is None
        assert [k for k, _ in run_on.ends] == ["report", "park"]
    finally:
        proc.kill()


def test_a_live_watcher_is_given_time_and_then_off_does_the_end_itself(run_on, monkeypatch):
    proc, watcher = fake_session(), fake_process()           # a watcher that never finishes
    try:
        auto.watcher_path("r1").write_text(str(watcher.pid), encoding="utf-8")
        monkeypatch.setattr(auto, "WATCHER_WAIT", 0.5)
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert [k for k, _ in run_on.ends] == ["report", "park"] and auto.read_record() is None
    finally:
        proc.kill()
        watcher.kill()


def test_a_live_watcher_proves_the_pid_even_when_the_start_time_cannot_be_read(run_on, monkeypatch, capsys):
    proc, watcher = fake_session(), fake_process()
    try:
        auto.watcher_path("r1").write_text(str(watcher.pid), encoding="utf-8")
        monkeypatch.setattr(auto, "process_started", lambda pid: None)
        monkeypatch.setattr(auto, "WATCHER_WAIT", 0.3)
        assert auto.cmd_off(args(run_id="r1")) == 0
        assert proc.wait(timeout=10) is not None
        assert f"stopped the session (process {proc.pid})" in capsys.readouterr().out
    finally:
        proc.kill()
        watcher.kill()


def test_a_watcher_that_does_its_end_is_not_done_twice(run_on, monkeypatch, world):
    proc = fake_session()
    try:
        def watcher_ends():                                  # the watcher woke, did its end and switched the run off
            (world.git / auto.RECORD).unlink()
        monkeypatch.setattr(auto, "wait_for_watcher", lambda run_id: watcher_ends())
        assert auto.cmd_off(args(run_id="r1")) == 0          # the record is gone when off removes it: not an error
        assert run_on.ends == [] and guard.state("sess-1") is None
    finally:
        proc.kill()


def test_parse_etime():
    assert auto.parse_etime("05:07") == 307 and auto.parse_etime("1:02:03") == 3723 and auto.parse_etime(" 2-00:00:01\n") == 172801
    assert auto.parse_etime("") is None and auto.parse_etime("junk") is None


def test_this_process_started_in_the_past_and_is_not_its_own_watcher(world):
    started = auto.process_started(os.getpid())
    assert started is not None and 0 <= time.time() - started < 7 * 24 * 3600
    auto.watcher_path("r1").write_text(str(os.getpid()), encoding="utf-8")
    assert not auto.watcher_alive("r1")
