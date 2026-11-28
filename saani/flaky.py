"""A failed landing test run is rerun ONCE on the failed tests alone before `saani land` stops (docs/SAANI.md, "Flaky tests"). Standard
library only; pure functions first (tests/test_flaky.py).

Project-neutral: Saani reads the failed test ids from the run's output, in the form pytest's short summary prints and any runner can print:

    FAILED <test id> - <first line of the error>        (the ` - <error>` part is optional)

and reruns `<landing command> <test id>...` (the ids as extra arguments: the form pytest takes) inside the test queue. A run that is
not a plain list of failed tests is never rerun: an `ERROR ...` line (a collection error, a setup error), no failed id at all (a crash, a
whole-stage timeout), or more than MAX_RERUN failed ids (something real broke). A project's runner that already reran a test alone says
so with one line per test, and Saani reads that outcome instead of rerunning twice:

    saani-reran: passed <test id>        (it failed in the run, passed alone: flaky, recorded)
    saani-reran: failed <test id>        (it failed alone too: a real failure, no second rerun)

A test that failed and then passed is recorded as flaky: {"test", "stage", "error"} (the test id, the stage that ran it, the first error line
of the failure that was forgiven), in the landing's row of build/saani-landings.jsonl, in the landing comment and in `saani kpis`.
"""
import re
import subprocess
import sys

MAX_RERUN = 5                        # more failed tests than this: no rerun (something real broke)
STAGE = "landing tests"             # the stage Saani itself runs; a project's runner is one command, so one stage
FAILED = re.compile(r"^FAILED\s+(\S+)(?:\s+-\s+(.*))?$")
ERRORED = re.compile(r"^ERROR\b")
RERAN = re.compile(r"^saani-reran:\s+(passed|failed)\s+(\S+)\s*$")
KEEP_LINES = 20000                   # the newest lines of a run kept for reading

last_output = []                     # the lines of the last run of `tee_runner`


# ---------------------------------------------------------------- pure functions

def read_run(lines):
    """(failed, problem, reran) from a run's output lines: `failed` {test id: first error line} in order; `problem` True when the run
    shows a failure that is not a failed test (an ERROR line); `reran` {test id: "passed" | "failed"} for the runner's own reruns."""
    failed, reran, problem = {}, {}, False
    for line in lines:
        line = line.rstrip()
        m = RERAN.match(line)
        if m:
            reran[m.group(2)] = m.group(1)
        elif ERRORED.match(line):
            problem = True
        else:
            m = FAILED.match(line)
            if m:
                failed[m.group(1)] = (m.group(2) or "").strip() or "(no message)"
    return failed, problem, reran


def plan(failed, problem, reran):
    """What to do with a red run: ("rerun", ids), or ("stop", why). The arguments come from read_run."""
    if problem:
        return "stop", "the run has an error that is not a failed test (collection, setup): not rerun"
    ids = [t for t in failed if reran.get(t) != "passed"]
    if not ids:
        return "stop", "no failed test id found in the output (a crash or a timeout of the whole stage): not rerun"
    if any(reran.get(t) == "failed" for t in ids):
        return "stop", "the project's own runner already reran a failed test alone and it failed again: not rerun"
    if len(ids) > MAX_RERUN:
        return "stop", f"{len(ids)} tests failed (more than {MAX_RERUN}): something real broke, not rerun"
    return "rerun", ids


def flaky_records(first, reran, rerun_ids=()):
    """The flaky record: tests that failed and then passed alone. `first`: {id: error} of the first run; `reran`: the runner's own
    `saani-reran` lines of the first run; `rerun_ids`: the ids Saani reran, all passed (call it only for a green rerun)."""
    ids = list(rerun_ids) + [t for t, v in reran.items() if v == "passed" and t not in rerun_ids]
    return [{"test": t, "stage": STAGE, "error": first.get(t, "(no message)")} for t in ids]


def errors_text(failed):
    return "; ".join(f"{t} - {e}" for t, e in failed.items()) or "(none found)"


def comment_text(flaky):
    """The flaky tests for the landing comment: one line, a table cell (no `|`), each error cut short."""
    return "; ".join(f"{f['test']} ({f['stage']}: {f['error'][:120]})" for f in flaky).replace("|", "/")


# ---------------------------------------------------------------- the run

def tee_runner(command, cwd=None):
    """Run `command` like subprocess.call, passing its output through unchanged while keeping the newest lines in `last_output`; the exit
    code. A line that cannot be decoded is shown with a replacement character."""
    del last_output[:]
    proc = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", bufsize=1)
    try:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            last_output.append(line)
            if len(last_output) > KEEP_LINES:
                del last_output[:KEEP_LINES // 10]
    except BaseException:
        proc.kill()
        raise
    finally:
        proc.stdout.close()
    return proc.wait()
