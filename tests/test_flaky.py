"""saani/flaky.py and core.landing_tests: a red landing run is rerun once on its failed tests alone; flaky tests are recorded; the
waiting for test runs outside the queue. Safety: a red run is rerun only when every failure was read."""
import sys
import time

import pytest

from saani import core, flaky

REAL_WAIT = core.wait_outside_runs                 # tests/conftest.py replaces it by a no-op for every test
CART = "tests/test_cart.py::test_total"
PAY = "tests/test_pay.py::test_card"


def out(*lines):
    return [line + "\n" for line in lines]


def plan_of(lines, code=1):
    failed, problem, reran, count = flaky.read_run(lines)
    return flaky.plan(failed, problem, reran, code, count)


def test_the_failed_tests_and_their_first_error_line_are_read_from_the_output():
    failed, problem, reran, count = flaky.read_run(
        out("....F", f"FAILED {CART} - AssertionError: 3 != 4", f"FAILED {PAY}", "2 failed, 5 passed in 1.20s"))
    assert failed == {CART: "AssertionError: 3 != 4", PAY: "(no message)"} and not problem and reran == {} and count == 2


def test_a_test_id_with_spaces_is_read_whole():
    failed = flaky.read_run(out("FAILED tests/test_x.py::test_x[a b] - boom", "1 failed in 0.1s"))[0]
    assert failed == {"tests/test_x.py::test_x[a b]": "boom"}


def test_only_a_plain_list_of_failed_tests_read_in_full_is_rerun():
    assert plan_of(out(f"FAILED {CART} - boom", "1 failed in 1s")) == ("rerun", [CART])
    assert plan_of(out("ERROR tests/test_cart.py - ImportError", f"FAILED {CART} - boom", "1 failed, 1 error in 1s"))[0] == "stop"
    assert plan_of(out("1 failed in 1s"))[0] == "stop"                                  # no id read at all
    many = [f"FAILED tests/t.py::t{i} - x" for i in range(flaky.MAX_RERUN + 1)]
    assert plan_of(out(*many, f"{len(many)} failed in 1s"))[0] == "stop"                # something real broke
    few = [f"FAILED tests/t.py::t{i} - x" for i in range(flaky.MAX_RERUN)]
    assert plan_of(out(*few, f"{len(few)} failed in 1s"))[0] == "rerun"


def test_a_run_stopped_early_or_with_another_exit_code_or_an_unread_failure_is_never_rerun():
    base = [f"FAILED {CART} - boom", "1 failed in 1s"]
    assert plan_of(out(*base)) == ("rerun", [CART])
    assert "exit code" in plan_of(out(*base), code=2)[1] and "exit code" in plan_of(out(*base), code=-9)[1]   # interrupted, crashed, timeout
    assert plan_of(out(f"FAILED {CART} - boom", "!!!! stopping after 1 failures !!!!", "1 failed in 1s"))[0] == "stop"     # -x, --maxfail
    assert plan_of(out(f"FAILED {CART} - boom", "!!!! KeyboardInterrupt !!!!", "1 failed in 1s"))[0] == "stop"
    assert plan_of(out(f"FAILED {CART} - boom", "Interrupted: 1 error during collection", "1 failed in 1s"))[0] == "stop"
    assert plan_of(out(f"FAILED {CART} - boom", "Fatal Python error: Segmentation fault", "1 failed in 1s"))[0] == "stop"   # crash beside FAILED
    assert plan_of(out("FAILED", f"FAILED {CART} - boom", "2 failed in 1s"))[0] == "stop"       # a FAILED line that does not parse
    assert "does not parse" in plan_of(out("FAILED", f"FAILED {CART} - boom", "2 failed in 1s"))[1]
    assert plan_of(out(f"FAILED {CART} - boom", "2 failed in 1s"))[0] == "stop"                 # the count says more failed than were read
    assert plan_of(out(f"FAILED {CART} - boom"))[0] == "stop"                                   # no summary count: not every failure is known


def test_a_rerun_the_projects_runner_already_made_is_read_not_made_twice():
    summary = "1 failed in 1s"
    assert plan_of(out(f"FAILED {CART} - boom", summary, "saani-reran: failed " + CART))[0] == "stop"     # failed alone already: real
    assert plan_of(out(f"FAILED {CART} - boom", f"FAILED {PAY} - x", "2 failed in 1s", "saani-reran: passed " + CART)) == ("rerun", [PAY])
    why = plan_of(out(f"FAILED {CART} - boom", summary, "saani-reran: passed " + CART))[1]
    assert "already passed alone" in why and "crash" not in why                                          # not a crash
    assert flaky.flaky_records({CART: "boom"}, {CART: "passed"}) == [{"test": CART, "stage": flaky.STAGE, "error": "boom"}]


class FakeLanding:
    """A queued_run that fails the first `fails` times with an output per run, then passes; keeps every command it was given."""

    def __init__(self, monkeypatch, fails, first_lines, second_lines=(), code=1):
        self.commands, self.fails, self.lines, self.code = [], fails, [first_lines, second_lines], code
        monkeypatch.setattr(core, "queued_run", self)

    def __call__(self, kind, command, cwd, fresh=False):
        n = len(self.commands)
        self.commands.append((kind, list(command), fresh))
        flaky.last_output[:] = self.lines[min(n, 1)] if n < self.fails else []
        return self.code if n < self.fails else 0


def test_a_landing_run_failing_once_then_passing_lands_and_the_flaky_test_is_recorded(monkeypatch, tmp_path, capsys):
    fake = FakeLanding(monkeypatch, 1, out(f"FAILED {CART} - AssertionError: 3 != 4", "1 failed in 1s"))
    row = {}
    assert core.landing_tests(tmp_path, ["pytest", "-q"], row) == (True, "")
    assert fake.commands == [("land", ["pytest", "-q"], False), ("land", ["pytest", "-q", CART], True)]     # one rerun, the ids added
    assert row["flaky"] == [{"test": CART, "stage": flaky.STAGE, "error": "AssertionError: 3 != 4"}]
    assert "flaky, recorded" in capsys.readouterr().out
    assert CART in core.landing_fields({**row, "head": "abc1234", "seconds": 5})["Tests"]                  # the landing comment says it


def test_a_landing_run_failing_twice_stops_with_both_runs_errors_and_records_nothing(monkeypatch, tmp_path):
    fake = FakeLanding(monkeypatch, 2, out(f"FAILED {CART} - AssertionError: first", "1 failed in 1s"),
                       out(f"FAILED {CART} - AssertionError: second", "1 failed in 1s"))
    row = {}
    ok, why = core.landing_tests(tmp_path, ["pytest", "-q"], row)
    assert not ok and len(fake.commands) == 2 and "flaky" not in row                                       # never a second rerun
    assert "AssertionError: first" in why and "AssertionError: second" in why


@pytest.mark.parametrize("lines,code", [
    (out("ERROR tests/test_cart.py - ImportError", "1 error in 1s"), 1),
    (out("Fatal Python error: crash"), 1),
    (out(*[f"FAILED tests/t.py::t{i} - x" for i in range(flaky.MAX_RERUN + 1)], f"{flaky.MAX_RERUN + 1} failed in 1s"), 1),
    (out(f"FAILED {CART} - boom", "!!!! stopping after 1 failures !!!!", "1 failed in 1s"), 1),          # -x or --maxfail: the rest never ran
    (out("FAILED", "1 failed in 1s"), 1),                                                                   # an id that cannot be read
    (out(f"FAILED {CART} - boom", "3 failed, 1 passed in 1s"), 1),                                          # the count does not match
    (out(f"FAILED {CART} - boom", "1 failed in 1s"), 2),                                                    # interrupted: exit code 2
])
def test_a_failure_that_is_not_a_few_failed_tests_read_in_full_is_not_rerun_and_says_why(monkeypatch, tmp_path, lines, code):
    fake = FakeLanding(monkeypatch, 9, lines, code=code)
    row = {}
    ok, why = core.landing_tests(tmp_path, ["pytest", "-q"], row)       # `why` is what `stop` puts in the landing row
    assert not ok and "red" in why and "not rerun" in why and len(fake.commands) == 1 and "flaky" not in row


def test_a_green_run_where_the_projects_runner_reran_a_test_alone_records_it_without_a_rerun(monkeypatch, tmp_path):
    calls = []

    def green(kind, command, cwd, fresh=False):
        calls.append(command)
        flaky.last_output[:] = out(f"saani-reran: passed {CART}")
        return 0
    monkeypatch.setattr(core, "queued_run", green)
    row = {}
    assert core.landing_tests(tmp_path, ["pytest"], row)[0] and [f["test"] for f in row["flaky"]] == [CART] and len(calls) == 1


def test_tee_runner_passes_the_output_through_and_keeps_its_lines(capfd):
    code = flaky.tee_runner([sys.executable, "-c", "import sys; print('one'); print('FAILED a::b - x', file=sys.stderr); sys.exit(3)"])
    assert code == 3 and sorted(flaky.last_output[:]) == ["FAILED a::b - x\n", "one\n"]
    assert "one" in capfd.readouterr().out


def test_tee_runner_does_not_wait_for_a_background_process_that_holds_the_output(monkeypatch):
    """A child left running with the inherited pipe keeps it open after the command exits: the run still ends."""
    monkeypatch.setattr(flaky, "DRAIN_SECONDS", 0.5)
    # the grandchild is given the command's own stdout and stderr (the pipe) and keeps them on Windows too (close_fds=False)
    script = ("import subprocess, sys; print('done', flush=True); "
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], stdout=sys.stdout, stderr=sys.stdout, "
              "close_fds=False); sys.exit(0)")
    started = time.time()
    assert flaky.tee_runner([sys.executable, "-c", script]) == 0
    assert time.time() - started < 6 and "done\n" in flaky.last_output


def test_tee_runner_keeps_draining_and_collecting_when_the_console_refuses_a_write(monkeypatch):
    """A reader that stopped on a failed write would leave the command blocked on a full pipe."""
    class Broken:
        def write(self, text):
            raise OSError("console gone")

        def flush(self):
            raise OSError("console gone")
    monkeypatch.setattr(sys, "stdout", Broken())
    code = flaky.tee_runner([sys.executable, "-c", "for i in range(20000): print('x' * 60)"])
    assert code == 0 and len(flaky.last_output) == 20000


def test_each_run_has_its_own_output_list_so_a_late_thread_cannot_write_into_the_next_run():
    flaky.tee_runner([sys.executable, "-c", "print('first')"])
    first = flaky.last_output
    flaky.tee_runner([sys.executable, "-c", "print('second')"])
    assert flaky.last_output is not first and first == ["first\n"] and flaky.last_output == ["second\n"]


def test_a_forged_reran_line_in_a_failing_tests_captured_output_forgives_nothing():
    lines = out(f"saani-reran: passed {CART}", "captured stdout of a failing test", f"FAILED {CART} - boom", f"FAILED {PAY} - x",
                "2 failed in 1s")
    assert plan_of(lines) == ("rerun", [CART, PAY])                                      # before the FAILED lines: not trusted
    forged_id = out(f"FAILED {CART} - boom", "1 failed in 1s", f"saani-reran: passed {PAY}")
    failed, problem, reran, count = flaky.read_run(forged_id)
    assert flaky.plan(failed, problem, reran, 1, count) == ("rerun", [CART])
    assert flaky.flaky_records(failed, reran, [CART]) == [{"test": CART, "stage": flaky.STAGE, "error": "boom"}]  # PAY is no FAILED id
    assert plan_of(out(f"FAILED {CART} - boom", "1 failed in 1s", f"  saani-reran: passed {CART}")) == ("rerun", [CART])   # not column 0


def test_a_push_retry_records_a_flaky_test_once(monkeypatch, tmp_path):
    FakeLanding(monkeypatch, 1, out(f"FAILED {CART} - boom", "1 failed in 1s"))
    row = {}
    assert core.landing_tests(tmp_path, ["pytest"], row)[0]
    FakeLanding(monkeypatch, 1, out(f"FAILED {CART} - boom", "1 failed in 1s"))             # the landing tests run again after a refused push
    assert core.landing_tests(tmp_path, ["pytest"], row)[0] and [f["test"] for f in row["flaky"]] == [CART]


def test_a_test_run_outside_the_queue_is_waited_for_up_to_the_limit_then_the_landing_goes_on(monkeypatch, tmp_path, capsys):
    from saani import activity
    monkeypatch.setattr(core, "lock_path", lambda cwd=None: tmp_path / "saani-landing.lock")
    procs = [{"pid": 9001, "ppid": 1, "since": None, "cmd": "python -m pytest tests"}]
    monkeypatch.setattr(activity, "processes", lambda: procs)
    clock, slept = [0.0], []
    sleep = lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s))
    assert REAL_WAIT(None, minutes=1, poll=15, sleep=sleep, now=lambda: clock[0]) is False
    shown = capsys.readouterr().out
    assert "waiting up to 1 min" in shown and "going on with the landing tests" in shown and sum(slept) == 60
    procs.clear()                                                                       # nothing outside: no wait
    slept.clear()
    assert REAL_WAIT(None, minutes=1, poll=15, sleep=sleep, now=lambda: clock[0]) is True and not slept
