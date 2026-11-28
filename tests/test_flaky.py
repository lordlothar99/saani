"""saani/flaky.py and core.landing_tests: a red landing run is rerun once on its failed tests alone; flaky tests are recorded; the
waiting for test runs outside the queue."""
import sys

import pytest

from saani import core, flaky

REAL_WAIT = core.wait_outside_runs                 # tests/conftest.py replaces it by a no-op for every test
CART = "tests/test_cart.py::test_total"
PAY = "tests/test_pay.py::test_card"


def out(*lines):
    return [line + "\n" for line in lines]


def test_the_failed_tests_and_their_first_error_line_are_read_from_the_output():
    failed, problem, reran = flaky.read_run(out("....F", f"FAILED {CART} - AssertionError: 3 != 4", f"FAILED {PAY}", "1 failed"))
    assert failed == {CART: "AssertionError: 3 != 4", PAY: "(no message)"} and not problem and reran == {}


def test_only_a_plain_list_of_failed_tests_is_rerun():
    ok = {CART: "boom"}
    assert flaky.plan(ok, False, {}) == ("rerun", [CART])
    assert flaky.plan(ok, True, {})[0] == "stop"                                        # a collection or setup error
    assert flaky.plan({}, False, {})[0] == "stop"                                       # a crash, a timeout of the whole stage
    many = {f"tests/t.py::t{i}": "x" for i in range(flaky.MAX_RERUN + 1)}
    assert flaky.plan(many, False, {})[0] == "stop"                                     # something real broke
    assert flaky.plan({f"tests/t.py::t{i}": "x" for i in range(flaky.MAX_RERUN)}, False, {})[0] == "rerun"


def test_a_rerun_the_projects_runner_already_made_is_read_not_made_twice():
    assert flaky.plan({CART: "boom"}, False, {CART: "failed"})[0] == "stop"             # failed alone already: real
    assert flaky.plan({CART: "boom", PAY: "x"}, False, {CART: "passed"}) == ("rerun", [PAY])
    assert flaky.plan({CART: "boom"}, False, {CART: "passed"})[0] == "stop"             # nothing left to rerun
    assert flaky.flaky_records({CART: "boom"}, {CART: "passed"}) == [{"test": CART, "stage": flaky.STAGE, "error": "boom"}]


class FakeTier1:
    """A queued_run that fails the first `fails` times with `lines` of output, then passes; keeps every command it was given."""

    def __init__(self, monkeypatch, fails, first_lines, second_lines=()):
        self.commands, self.fails, self.lines = [], fails, [first_lines, second_lines]
        monkeypatch.setattr(core, "queued_run", self)

    def __call__(self, kind, command, cwd, fresh=False):
        n = len(self.commands)
        self.commands.append((kind, list(command), fresh))
        flaky.last_output[:] = self.lines[min(n, 1)] if n < self.fails else []
        return 1 if n < self.fails else 0


def test_a_tier_1_failing_once_then_passing_lands_and_the_flaky_test_is_recorded(monkeypatch, tmp_path, capsys):
    fake = FakeTier1(monkeypatch, 1, out(f"FAILED {CART} - AssertionError: 3 != 4", "1 failed"))
    row = {}
    assert core.landing_tests(tmp_path, ["pytest", "-q"], row) == (True, "")
    assert fake.commands == [("land", ["pytest", "-q"], False), ("land", ["pytest", "-q", CART], True)]     # one rerun, the ids alone
    assert row["flaky"] == [{"test": CART, "stage": flaky.STAGE, "error": "AssertionError: 3 != 4"}]
    assert "flaky, recorded" in capsys.readouterr().out
    assert CART in core.landing_fields({**row, "head": "abc1234", "seconds": 5})["Tests"]                  # the landing comment says it


def test_a_tier_1_failing_twice_stops_with_both_runs_errors_and_records_nothing(monkeypatch, tmp_path):
    fake = FakeTier1(monkeypatch, 2, out(f"FAILED {CART} - AssertionError: first"), out(f"FAILED {CART} - AssertionError: second"))
    row = {}
    ok, why = core.landing_tests(tmp_path, ["pytest", "-q"], row)
    assert not ok and len(fake.commands) == 2 and "flaky" not in row                                       # never a second rerun
    assert "AssertionError: first" in why and "AssertionError: second" in why


@pytest.mark.parametrize("lines", [out("ERROR tests/test_cart.py - ImportError"), out("Fatal Python error: crash"),
                                   out(*[f"FAILED tests/t.py::t{i} - x" for i in range(flaky.MAX_RERUN + 1)])])
def test_a_failure_that_is_not_a_few_failed_tests_is_not_rerun(monkeypatch, tmp_path, lines):
    fake = FakeTier1(monkeypatch, 9, lines)
    ok, why = core.landing_tests(tmp_path, ["pytest", "-q"], {})
    assert not ok and "red" in why and len(fake.commands) == 1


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
    assert code == 3 and sorted(flaky.last_output) == ["FAILED a::b - x\n", "one\n"]
    assert "one" in capfd.readouterr().out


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
