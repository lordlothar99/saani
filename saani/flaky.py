"""A failed landing test run is rerun ONCE on the failed tests alone before `saani land` stops (docs/SAANI.md, "Flaky tests"). Standard
library only; pure functions first (tests/test_flaky.py).

Project-neutral: Saani reads the failed test ids from the run's output, in the form pytest's short summary prints and any runner can print:

    FAILED <test id> - <first line of the error>        (the ` - <error>` part is optional)

and reruns `<landing command> <test id>...` (the ids appended to the command, as pytest takes them: a command that already names a path
reruns that path too) inside the test queue. A red run is rerun only when it is exactly a list of failed tests read in full: exit code
exactly 1, every `FAILED` line parsed, the summary's `N failed` equal to the ids read, no `ERROR` line, no stopped-early or crash marker
(`stopping after N failures`, `Interrupted`, `KeyboardInterrupt`, a fatal crash line), and at most MAX_RERUN failed ids (more: something
real broke). Anything else stops the landing as before, and the reason goes to the landing row's `why`.

Assumption: the landing command is ONE pytest-like run. A command that chains stages with their own failure wording (a stage that fails
and prints nothing Saani recognises) is not detected: Saani would read only the stage that prints `FAILED` lines. Such a project should
have its runner print `saani-reran:`-style outcomes for every stage, or stay without the rerun (the runner prints no `FAILED <id>` line,
so Saani never has an id to rerun; there is no setting for it).

A project's runner that already reran a test alone says so with one line per test, at column 0, AFTER its last `FAILED` and summary line
(a failing test's own captured output is never trusted), for a test that is among the `FAILED` ids; Saani reads that outcome instead of
rerunning twice:

    saani-reran: passed <test id>        (it failed in the run, passed alone: flaky, recorded)
    saani-reran: failed <test id>        (it failed alone too: a real failure, no second rerun)

A test that failed and then passed is recorded as flaky: {"test", "stage", "error"} (the test id, the stage that ran it, the first error line
of the failure that was forgiven), in the landing's row of build/saani-landings.jsonl, in the landing comment and in `saani kpis`.
"""
import re
import subprocess
import sys
import threading

DRAIN_SECONDS = 3                    # after the command exits, how long its last output is still read
MAX_RERUN = 5                        # more failed tests than this: no rerun (something real broke)
STAGE = "landing tests"             # the stage Saani itself runs; a project's runner is one command, so one stage
FAILED = re.compile(r"^FAILED\s+(\S.*?)(?:\s+-\s+(.*))?$")          # an id may hold spaces (`test_x[a b]`)
ERRORED = re.compile(r"^ERROR\b")
STOPPED = re.compile(r"stopping after \d+ failure|Interrupted|KeyboardInterrupt|Fatal Python error|Segmentation fault|timed out|"
                     r"Timeout (?:expired|exceeded)", re.IGNORECASE)
COUNT = re.compile(r"\b(\d+) failed\b")
SUMMARY = re.compile(r"\bin \d+(?:\.\d+)?\s*s\b|\bpassed\b|^\s*=*\s*\d+ failed")      # the summary line, not a test's own output
RERAN = re.compile(r"^saani-reran:\s+(passed|failed)\s+(\S+)\s*$")
KEEP_LINES = 20000                   # the newest lines of a run kept for reading

last_output = []                     # the lines of the last run of `tee_runner`


# ---------------------------------------------------------------- pure functions

def read_run(lines):
    """(failed, problem, reran, count) from a run's output lines: `failed` {test id: first error line} in order; `problem` the reason
    (text) when the run shows more than failed tests: an ERROR line, a FAILED line that does not parse, a run stopped early or crashed,
    else ""; `reran` {test id: "passed" | "failed"} for the runner's own reruns; `count` the `N failed` of the summary line, or None."""
    failed, reran, problem, count = {}, {}, "", None
    for line in lines:
        line = line.rstrip()
        m = RERAN.match(line)                               # column 0 only (the pattern is anchored)
        if m:
            reran[m.group(2)] = m.group(1)
        elif line.startswith("FAILED"):
            reran.clear()                                   # a `saani-reran:` line is trusted only after the last FAILED line and
            m = FAILED.match(line)                          # summary line: a failing test's captured output may print anything
            if m:
                failed[m.group(1)] = (m.group(2) or "").strip() or "(no message)"
            else:
                problem = problem or f"a FAILED line that does not parse ({line[:80]})"
        elif ERRORED.match(line):
            problem = problem or "an error that is not a failed test (collection, setup)"
        elif STOPPED.search(line):
            problem = problem or f"the run stopped early or crashed ({line.strip()[:80]})"
        else:
            m = COUNT.search(line)
            if m and SUMMARY.search(line):
                count = int(m.group(1))
                reran.clear()
    return failed, problem, reran, count


def plan(failed, problem, reran, code=1, count=None):
    """What to do with a red run: ("rerun", ids), or ("stop", why). The arguments come from read_run, `code` is the run's exit code. Safety
    first: a red run is rerun only when it is exactly a list of failed tests that was read in full (exit code 1, the summary's count of
    failed tests equals the ids read); anything unclear stops the landing, as it did before the rerun existed."""
    if code != 1:
        return "stop", f"the exit code is {code}, not 1 (a crash, a timeout or an interrupted run): not rerun"
    if problem:
        return "stop", f"{problem}: not rerun"
    reran = {t: v for t, v in reran.items() if t in failed}          # only a test that is among the FAILED ids can be forgiven
    ids = [t for t in failed if reran.get(t) != "passed"]
    if count is None or count != len(failed):
        return "stop", (f"the summary says {'nothing' if count is None else count} failed and {len(failed)} failed test id(s) were read: "
                        f"not every failure was read, not rerun")
    if not ids:
        return "stop", ("every failed test already passed alone in the project's runner, yet the run is red: not rerun" if failed
                        else "no failed test id found in the output: not rerun")
    if any(reran.get(t) == "failed" for t in ids):
        return "stop", "the project's own runner already reran a failed test alone and it failed again: not rerun"
    if len(ids) > MAX_RERUN:
        return "stop", f"{len(ids)} tests failed (more than {MAX_RERUN}): something real broke, not rerun"
    return "rerun", ids


def flaky_records(first, reran, rerun_ids=()):
    """The flaky record: tests that failed and then passed alone. `first`: {id: error} of the first run; `reran`: the runner's own
    `saani-reran` lines of the first run; `rerun_ids`: the ids Saani reran, all passed (call it only for a green rerun)."""
    if rerun_ids:                                       # a red first run: only the FAILED ids can have been forgiven
        reran = {t: v for t, v in reran.items() if t in first}
    ids = list(rerun_ids) + [t for t, v in reran.items() if v == "passed" and t not in rerun_ids]
    return [{"test": t, "stage": STAGE, "error": first.get(t, "(no message)")} for t in ids]


def errors_text(failed):
    return "; ".join(f"{t} - {e}" for t, e in failed.items()) or "(none found)"


def comment_text(flaky):
    """The flaky tests for the landing comment: one line, a table cell (no `|`), each error cut short."""
    return "; ".join(f"{f['test']} ({f['stage']}: {f['error'][:120]})" for f in flaky).replace("|", "/")


# ---------------------------------------------------------------- the run

def tee_runner(command, cwd=None):
    """Run `command` like subprocess.call, passing its output through unchanged while keeping the newest lines in a list of its own, which
    becomes `last_output` (a thread left over from an earlier run keeps writing into the earlier list, never into this one; read a
    copy, `last_output[:]`). The exit code. A line that cannot be decoded is shown with a replacement character. A reader thread takes
    the output, and the run ends when the command's process ends: a background process that inherited the pipe and outlives it holds
    the pipe open, so the thread is given DRAIN_SECONDS after the exit and then left (it is a daemon), never waited for. The thread keeps
    draining and collecting when the console refuses a write: a full pipe would block the command."""
    global last_output
    lines = last_output = []
    proc = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", bufsize=1)

    def read():
        shown = True
        try:
            for line in proc.stdout:
                if shown:
                    try:
                        sys.stdout.write(line)
                        sys.stdout.flush()
                    except (OSError, ValueError):           # the console is gone: go on reading, show no more
                        shown = False
                lines.append(line)
                if len(lines) > KEEP_LINES:
                    del lines[:KEEP_LINES // 10]
        except (OSError, ValueError):                       # the pipe was closed under it
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        code = proc.wait()
    except BaseException:
        proc.kill()
        raise
    reader.join(DRAIN_SECONDS)
    if not reader.is_alive():
        proc.stdout.close()
    return code
