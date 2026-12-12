"""Saani's hybrid CI (docs/SAANI.md, "CI within the free minutes"): GitHub Actions as much as the free minutes allow, the owner's PC for the
rest, decided job by job. Standard library only; pure functions first (tests/test_ci.py).

  saani ci status          the month's Actions minutes, the reserve, and where each job would run now
  saani ci sync            switch the small automatic workflows (`[ci] jobs` with a `workflow`) on or off by budget
  saani ci pr [--head B]   the CI of the open integration -> production pull request: on GitHub (workflow_dispatch of `[ci] workflow`)
                           or on the PC (`[tests] check` then `[tests] full` in a temporary worktree at the pull request's head, the full
                           run through the test queue); either way the result is the commit status `[ci] status_context`. A head
                           whose status a GitHub run left pending (the command was stopped before the run ended) gets that run's
                           result, or the run is watched if still going: no new run
  saani ci finish <sha>    started detached by `ci pr` after its dispatch: posts the run's result if `ci pr` ended before the run did
  saani ci merged <PR>     after a merge into production: the relabel ran on GitHub, or `[ci] relabel`, or gh here; the finished auto runs are removed
  saani ci place <job>     print github or pc for one job, and why
  --dry-run                print every write (dispatch, status, enable/disable) instead of doing it

The rule (`[ci] where`, `cloud` by default or `local`):
- `local`: every job runs on the PC, `saani ci sync` switches the small workflows off, the billing API is never called;
- `cloud`: GitHub, with the PC as the fallback. A public repository (read with `gh api repos/<repo>`; a failure to read counts as
  private) skips the budget below and goes to GitHub; a private one follows it. A job GitHub refuses falls back to the PC in both.
- the minutes used this month come from the billing API (`gh api users/<account>/settings/billing/usage`), every repo of the account (the
  free minutes are one pool); `free_minutes` a month (GitHub Free: 2,000 for private repos, Linux);
- a heavy job runs on GitHub only if `reserve_minutes` stay after it and the month is not spending faster than it passes (`pace_slack`);
  otherwise on the PC;
- a small job runs on GitHub while any minute is left;
- a job GitHub refuses (no step ran: quota out or billing) falls back to the PC by itself, and the month is then treated as spent;
- every decision is appended to build/saani-ci.json of the main checkout (job, place, why, minutes before, the run or the PC's time).
"""
import argparse
import datetime
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

from . import comments, config, core, profile, stagelog, status

LOG_NAME = "saani-ci.json"
FINISH_LOG = "saani-ci-finish.log"
GITHUB_PENDING = "running on GitHub Actions"     # the pending status of a GitHub run: the one a resume and the finisher look for
FINISH_GRACE = 90                                # seconds the finisher leaves `ci pr` to post the result itself
WATCH_HOURS = 6                                  # the longest a run is waited for (GitHub stops a job after 6 hours)
RESUMABLE = ("success", "failure")               # the conclusions of a finished run whose result a resume posts
FAILED_READS = 10                                # failed reads in a row after which a watch stops with gh's error


def cfg():
    return config.current()


# ---------------------------------------------------------------- pure functions

def month_used(usage_items, today):
    """Actions minutes billed in today's billing month, every repo of the account."""
    month = today.strftime("%Y-%m")
    return sum(float(i.get("quantity") or 0) for i in usage_items or []
               if i.get("product") == "actions" and str(i.get("date", "")).startswith(month) and i.get("unitType", "Minutes") == "Minutes")


def budget(used, today, free=None):
    """The month's state: minutes used and left, the share of the month passed, and whether spending is ahead of the month."""
    free = cfg().ci_free_minutes if free is None else free
    first = today.replace(day=1)
    nxt = (first + datetime.timedelta(days=32)).replace(day=1)
    days = (nxt - first).days
    passed = (today - first).days + 1
    left = max(0.0, free - used)
    return {"used": round(used), "free": free, "left": round(left), "days_left": days - passed,
            "share_passed": round(passed / days, 3), "share_used": round(min(used, free) / free, 3)}


def place(job, b, refused=False):
    """('github' or 'pc', why) for one job and the month's budget `b` (None for a public repository: no budget applies). `refused`: GitHub
    refused a job this month. `[ci] where = "local"` always gives the PC."""
    c = cfg()
    spec = c.ci_jobs[job]
    cost = spec["minutes"]
    if c.ci_where == "local":
        return "pc", "[ci] where is local: the PC runs it"
    if refused:
        return "pc", "GitHub refuses jobs this month (free minutes used up or billing): the PC runs it"
    if b is None:
        return "github", "a public repository: GitHub Actions is free, no budget applies"
    if b["left"] <= 0:
        return "pc", "GitHub refuses jobs this month (free minutes used up or billing): the PC runs it"
    if b["left"] - cost < 0:
        return "pc", f"only {b['left']} minutes left, the job takes about {cost}"
    if spec.get("heavy"):
        if b["left"] - cost < c.ci_reserve_minutes:
            return "pc", f"{b['left']} minutes left: after this job ({cost}) less than the reserve of {c.ci_reserve_minutes} would stay"
        if b["share_used"] > b["share_passed"] + c.ci_pace_slack:
            return "pc", (f"the month is spending ahead of time ({b['share_used']:.0%} of the minutes used, {b['share_passed']:.0%} of the "
                          f"month passed): saved for later")
    return "github", f"{b['left']} minutes left, the job takes about {cost}"


def wanted_workflows(b, refused=False):
    """{workflow name: True to enable, False to disable} for the small workflows that start by themselves. `b` None: a public repository
    (no budget), they stay on unless GitHub refused; `[ci] where = "local"` switches them all off."""
    if cfg().ci_where == "local":
        on = False
    else:
        on = not refused and (b is None or b["left"] >= 10)
    return {spec["workflow"]: on for spec in cfg().ci_jobs.values() if "workflow" in spec}


def refused_run(jobs):
    """True when GitHub refused the run: it ended without any job running a step (quota out or billing). A run that ran and failed is a
    real failure, not a refusal."""
    if not jobs:
        return True
    return all(j.get("conclusion") in ("failure", "cancelled", "startup_failure") and not j.get("steps") for j in jobs)


def pick_run(runs, sha, since):
    """The workflow_dispatch run on commit `sha` created at or after `since` (ISO time), newest first; None if not there yet."""
    for r in sorted(runs or [], key=lambda r: r.get("createdAt", ""), reverse=True):
        if r.get("headSha") == sha and r.get("event") == "workflow_dispatch" and r.get("createdAt", "") >= since:
            return r
    return None


def resumable_run(runs, sha):
    """The newest workflow_dispatch run on commit `sha`, whatever its time, when it is still going or ended in success or failure: the run a
    `ci pr` that ended early started (the commit pins the code, so its result is the result for that head). None when there is none, or
    when the newest was cancelled or ended any other way: then a fresh run."""
    found = pick_run(runs, sha, "")
    if found and (found.get("status") != "completed" or found.get("conclusion") in RESUMABLE):
        return found
    return None


def run_minutes(created, updated):
    """The minutes a run took, from its ISO times; None when either is missing or unreadable."""
    try:
        parse = lambda t: datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
        return max(0, math.ceil((parse(updated) - parse(created)).total_seconds() / 60))
    except (AttributeError, TypeError, ValueError):
        return None


def status_of(combined):
    """(state, description) of `[ci] status_context` in a commit's combined status (`gh api repos/<repo>/commits/<sha>/status`), or
    (None, "") when it has none."""
    mine = [s for s in (combined or {}).get("statuses", []) if s.get("context") == cfg().ci_status_context]
    return (mine[0].get("state"), mine[0].get("description") or "") if mine else (None, "")


def left_pending(combined):
    """True when `[ci] status_context` is still the pending status of a GitHub run: the process that was to post the result is gone, or has
    not posted it yet."""
    state, text = status_of(combined)
    return state == "pending" and text.startswith(GITHUB_PENDING)


def ci_folder(main, sha):
    """The temporary worktree of the PC's CI for commit `sha`, beside the workers' worktrees."""
    return cfg().wt_dir / f"ci-{sha[:12]}"


# ---------------------------------------------------------------- git and gh

class Run:
    def __init__(self, dry):
        self.dry = dry

    def read(self, *cmd, check=True):
        r = subprocess.run(cmd, cwd=cfg().root, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
        if check and r.returncode:
            raise SystemExit(f"failed: {' '.join(cmd)}\n{r.stderr.strip()}")
        return r.stdout.strip()

    def ok(self, *cmd):
        """True when the command succeeds (a read: it runs in a dry run too)."""
        return subprocess.run(cmd, cwd=cfg().root, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL).returncode == 0

    def json(self, *cmd):
        out = self.read(*cmd)
        return json.loads(out) if out else None

    def write(self, *cmd):
        if self.dry:
            print("dry-run: " + " ".join(cmd))
            return ""
        return self.read(*cmd)


def account():
    return cfg().repo.split("/")[0]


def current_budget(run, today=None):
    today = today or datetime.date.today()
    data = run.json("gh", "api", f"users/{account()}/settings/billing/usage") or {}
    return budget(month_used(data.get("usageItems"), today), today)


def is_public(run):
    """True when the repository is public (a read-only `gh api repos/<repo>`); a failure to read it counts as private."""
    try:
        return (run.json("gh", "api", f"repos/{cfg().repo}") or {}).get("private") is False
    except (SystemExit, ValueError, AttributeError):
        return False


def budget_or_none(run):
    """The month's budget, or None when no budget applies: `[ci] where = "local"` (no billing call) or a public repository."""
    if cfg().ci_where == "local" or is_public(run):
        return None
    return current_budget(run)


def workflow_exists(run):
    """True when GitHub knows the CI workflow file (`[ci] workflow`): a project without it yet gets a 404 from every `gh run` call on it."""
    c = cfg()
    return run.ok("gh", "api", f"repos/{c.repo}/actions/workflows/{c.ci_workflow}", "--silent")


def refused_this_month(run, today=None):
    """True when the newest CI workflow run of this month was refused (no step ran)."""
    c = cfg()
    today = today or datetime.date.today()
    runs = run.json("gh", "run", "list", "--repo", c.repo, "--workflow", c.ci_workflow, "--limit", "1", "--json", "databaseId,createdAt") or []
    if not runs or not runs[0]["createdAt"].startswith(today.strftime("%Y-%m")):
        return False
    jobs = (run.json("gh", "run", "view", str(runs[0]["databaseId"]), "--repo", c.repo, "--json", "jobs") or {}).get("jobs", [])
    return refused_run(jobs)


def log(entry):
    path = cfg().root / "build" / LOG_NAME
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rows = []
    rows.append({"date": datetime.datetime.now().isoformat(timespec="seconds"), **entry})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows[-500:], indent=1), encoding="utf-8")


def set_status(run, sha, state, description, url=None):
    """Post `[ci] status_context` on `sha`. None when posted; the error when GitHub refused it, logged in build/saani-ci.json and printed:
    never silent (#176)."""
    c = cfg()
    args = ["gh", "api", "-X", "POST", f"repos/{c.repo}/statuses/{sha}", "-f", f"state={state}", "-f", f"context={c.ci_status_context}",
            "-f", f"description={description[:139]}"]
    if url:
        args += ["-f", f"target_url={url}"]
    try:
        run.write(*args)
        return None
    except SystemExit as e:
        error = str(e) or "gh failed"
        log({"job": "status", "sha": sha, "state": state, "error": error})
        print(f"could not post {c.ci_status_context}={state} on {sha[:7]}: {error}", file=sys.stderr, flush=True)
        return error


def combined_status(run, sha):
    """The commit's combined status; None when it cannot be read (then nothing is resumed: a fresh run is the safe side)."""
    try:
        return run.json("gh", "api", f"repos/{cfg().repo}/commits/{sha}/status")
    except (SystemExit, ValueError):
        return None


def list_runs(run, limit=20):
    c = cfg()
    return run.json("gh", "run", "list", "--repo", c.repo, "--workflow", c.ci_workflow, "--limit", str(limit),
                    "--json", "databaseId,headSha,event,createdAt,url,status,conclusion") or []


def find_run(run, sha, since, tries=60, pause=5):
    """The workflow_dispatch run on `sha` created at or after `since`: it appears within seconds; waits at most `tries` x `pause` seconds.
    None when GitHub listed the runs and it is not there (refused); SystemExit with gh's error when the last read failed (not a refusal:
    the run may be going)."""
    error = None
    for _ in range(tries):
        time.sleep(pause)
        try:
            found = pick_run(list_runs(run, 10), sha, since)
        except (SystemExit, ValueError) as e:                # one failed read is not the end: the next poll asks again
            error = str(e) or "gh failed"
            print(f"reading the runs failed ({error}): asking again", flush=True)
            continue
        error = None
        if found:
            return found
    if error:
        raise SystemExit(f"the runs of {cfg().ci_workflow} could not be read: {error}")
    return None


def watch(run, found, pause=30, hours=WATCH_HOURS, clock=time.monotonic):
    """Wait for the run `found` to end. Returns ('passed'|'failed'|'cancelled'|'refused'|'unfinished', url, minutes). A result only for a
    run GitHub says is completed: `gh run watch` can stop early (a network drop, an expired token) and a read can fail, so both are asked
    again after `pause` seconds; 'unfinished' when the run has not ended after `hours` (then nothing is posted: the status stays pending).
    `FAILED_READS` failed reads in a row stop it with gh's error (a deleted run, a lost login), logged. 'cancelled': a run cancelled or
    timed out, not the commit's result."""
    c = cfg()
    start = clock()
    view, done, failed = {}, found.get("status") == "completed", 0
    while True:
        if not done:
            subprocess.run(["gh", "run", "watch", str(found["databaseId"]), "--repo", c.repo, "--interval", "30"], cwd=c.root,
                           stdin=subprocess.DEVNULL)
        try:
            view = run.json("gh", "run", "view", str(found["databaseId"]), "--repo", c.repo,
                            "--json", "status,conclusion,jobs,createdAt,updatedAt") or {}
        except (SystemExit, ValueError) as e:
            failed += 1
            if failed >= FAILED_READS:
                log({"job": "watch", "run": found.get("databaseId"), "error": f"{failed} reads failed in a row: {e}"})
                raise SystemExit(f"run {found['databaseId']} could not be read {failed} times in a row: {e}\n"
                                 f"{c.ci_status_context} stays pending; once gh reads it again, saani ci pr posts its result")
            print(f"reading run {found['databaseId']} failed ({e}): asking again", flush=True)
            view = {}
        else:
            failed = 0
        if view.get("status") == "completed":
            break
        done = False
        if clock() - start > hours * 3600:
            log({"job": "watch", "run": found.get("databaseId"), "error": f"the run has not ended after {hours} hours"})
            return "unfinished", found.get("url"), math.ceil((clock() - start) / 60)
        time.sleep(pause)
    minutes = run_minutes(view.get("createdAt"), view.get("updatedAt"))
    if minutes is None:
        minutes = math.ceil((clock() - start) / 60)
    if refused_run(view.get("jobs")):
        return "refused", found.get("url"), minutes
    conclusion = view.get("conclusion")
    result = "passed" if conclusion == "success" else "failed" if conclusion == "failure" else "cancelled"
    return result, found.get("url"), minutes


def finisher_argv(sha, since, number, head, why, launch=True):
    """The finisher's command; with `launch`, the launcher's: it starts the finisher and exits at once."""
    saani_py = pathlib.Path(__file__).resolve().parent.parent / "saani.py"
    return ([sys.executable, "-I", str(saani_py), "ci", "finish", sha, "--since", since, "--pr", str(number), "--head", head, "--why", why]
            + (["--launch"] if launch else []))


def detach(argv, log_path, popen=subprocess.Popen, windows=None):
    """Start `argv` out of the starting process's group, session and (when the job allows it) job, with no window, its output appended
    to `log_path`. The process id."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as out:
        common = {"cwd": str(cfg().root), "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
        if not (os.name == "nt" if windows is None else windows):
            return popen(argv, start_new_session=True, **common).pid
        flags = 0x08000000 | 0x00000200                      # CREATE_NO_WINDOW (gh's consoles stay hidden too), CREATE_NEW_PROCESS_GROUP
        try:
            return popen(argv, creationflags=flags | 0x01000000, **common).pid   # CREATE_BREAKAWAY_FROM_JOB
        except OSError:                                      # the job allows no breakaway: start it inside
            return popen(argv, creationflags=flags, **common).pid


def start_finisher(sha, since, number, head, why, popen=subprocess.Popen):
    """Start `saani ci finish` so it outlives `ci pr` and the session that ran it (an away run's session, a Bash call stopped at its time
    limit), and posts the run's result if `ci pr` did not (#176). It goes through a launcher that exits at once: the finisher's parent is
    then gone, so a kill of `ci pr`'s process tree does not reach it. A failure to start it is said, not fatal: `ci pr` still posts the
    result."""
    try:
        return detach(finisher_argv(sha, since, number, head, why), cfg().root / "build" / FINISH_LOG, popen)
    except OSError as e:
        print(f"could not start the finisher ({e}): if this command is stopped before the run ends, run saani ci pr again", flush=True)
        return None


def launch_finisher(sha, since, number, head, why, popen=subprocess.Popen):
    """The launcher: start the finisher detached, then exit. A failure to start it is logged in build/saani-ci.json."""
    try:
        pid = detach(finisher_argv(sha, since, number, head, why, launch=False), cfg().root / "build" / FINISH_LOG, popen)
    except OSError as e:
        log({"job": pr_job(), "pr": number, "sha": sha, "by": "ci finish", "error": f"the launcher could not start the finisher: {e}"})
        print(f"launch: could not start the finisher: {e}", flush=True)
        return 1
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} launch: finisher {pid} for {sha[:7]}", flush=True)
    return 0


def on_github(run, sha, ref, number=None, why=""):
    """Start the CI workflow on `ref`, start the finisher, and wait for the run. Returns ('passed'|'failed'|'refused', url, minutes)."""
    c = cfg()
    since = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    run.write("gh", "workflow", "run", c.ci_workflow, "--repo", c.repo, "--ref", ref)
    if run.dry:
        return "passed", None, 0
    if number is not None:
        start_finisher(sha, since, number, ref, why)
    found = find_run(run, sha, since)
    if not found:
        return "refused", None, 0
    return watch(run, found)


def on_pc(sha):
    """The checks, then the full run, on commit `sha` itself: a detached temporary worktree, removed after (the checkout the command runs
    from may hold another branch, so it is never the one tested). The full run waits for its turn in the test queue as kind `full`.
    Returns ('passed'|'failed', minutes)."""
    c = cfg()
    if not c.full:
        raise SystemExit("no [tests] full command in saani.toml: the PC cannot run the CI")
    start = time.monotonic()
    folder = ci_folder(core.main_checkout(), sha)
    if folder.exists():
        core.git("worktree", "remove", "--force", str(folder), check=False)
    folder.parent.mkdir(parents=True, exist_ok=True)
    core.git("worktree", "add", "--detach", str(folder), sha)
    try:
        (folder / "build").mkdir(exist_ok=True)
        report = core.latest_timing_report()
        if report:
            shutil.copy2(report, folder / "build" / report.name)
        print(f"testing {sha[:7]} in {folder}", flush=True)
        failed = core.run_setup(folder, say=lambda line: print(line, flush=True))     # [worktrees] setup (#181): a fresh worktree has no installs
        if failed:
            print(f"setup failed: `{subprocess.list2cmdline(failed[0])}` exited {failed[1]}: no check, no full run", flush=True)
            return "failed", math.ceil((time.monotonic() - start) / 60)
        ok = subprocess.run(c.command("check"), cwd=folder).returncode == 0 if c.check else True
        ok = ok and core.queued_run("full", c.command("full"), folder, fresh=True) == 0   # the CI always runs (#58)
        return ("passed" if ok else "failed"), math.ceil((time.monotonic() - start) / 60)
    finally:
        core.git("worktree", "remove", "--force", str(folder), check=False)


def cmd_status(run):
    c = cfg()
    b = budget_or_none(run)
    refused = c.ci_where != "local" and refused_this_month(run)
    if c.ci_where == "local":
        print("[ci] where = local: the CI always runs on the PC, no billing is read")
    elif b is None:
        print("public repository: GitHub Actions is free, no budget applies" + ("; GitHub refused the last CI run" if refused else ""))
    else:
        print(f"Actions minutes this month: {b['used']} used of {b['free']} free, {b['left']} left, {b['days_left']} days left "
              f"({b['share_used']:.0%} used, {b['share_passed']:.0%} of the month passed); reserve {c.ci_reserve_minutes}"
              + ("; GitHub refused the last CI run" if refused else ""))
    for job, spec in c.ci_jobs.items():
        where, why = place(job, b, refused)
        print(f"  {job:14s} {spec['minutes']:3d} min  -> {where:6s}  {why}")
    return 0


def cmd_sync(run):
    c = cfg()
    b = budget_or_none(run)
    refused = c.ci_where != "local" and refused_this_month(run)
    states = {w["name"]: w["state"] for w in run.json("gh", "workflow", "list", "--repo", c.repo, "--all", "--json", "name,state") or []}
    for name, on in wanted_workflows(b, refused).items():
        now_on = states.get(name) == "active"
        if on != now_on:
            run.write("gh", "workflow", "enable" if on else "disable", name, "--repo", c.repo)
            log({"job": "sync", "workflow": name, "enabled": on, "minutes_left": b["left"] if b else None})
        print(f"{name}: {'on' if on else 'off'}" + (" (changed)" if on != now_on else ""))
    return 0


def cmd_pr(run, head=None, force_pc=False):
    """The CI of the open `head` -> production pull request: the integration branch, or a hotfix branch, same rule and same status."""
    c = cfg()
    head = head or c.integration
    prs = run.json("gh", "pr", "list", "--repo", c.repo, "--base", c.production, "--head", head, "--state", "open",
                   "--json", "number,headRefOid,url") or []
    if not prs:
        raise SystemExit(f"no open {head} -> {c.production} pull request")
    number, sha = prs[0]["number"], prs[0]["headRefOid"]
    if run.read("git", "rev-parse", f"origin/{head}", check=False) != sha:
        run.read("git", "fetch", "--quiet", "origin")
    pc_only = force_pc or c.ci_where == "local"          # nothing to read from GitHub: no billing call, no workflow check
    b = None if pc_only else budget_or_none(run)
    missing = not pc_only and not workflow_exists(run)
    refused = False if pc_only or missing else refused_this_month(run)
    job = pr_job()
    where, why = place(job, b, refused)                  # `local` answers the PC here
    if force_pc:
        where, why = "pc", "forced with --pc"
    elif missing:
        where, why = "pc", f"the workflow {c.ci_workflow} is not on {c.repo}'s default branch: GitHub cannot run it"
    if not (pc_only or missing or run.dry):               # a run already on this head costs nothing more, wherever a new one would go
        resumed = resume(run, sha)
        if resumed:
            print(f"pull request #{number} at {sha[:7]}: {c.ci_status_context} was left pending; the GitHub run on this head "
                  f"({resumed.get('url')}) is {'finished' if resumed.get('status') == 'completed' else 'still running'}: "
                  "its result is posted, no new run", flush=True)
            if resumed.get("status") != "completed":        # this command may be stopped too: the finisher posts the result then
                start_finisher(sha, resumed.get("createdAt", ""), number, head, why)
            result, url, minutes = watch(run, resumed)
            if result != "refused":
                return finish_pr(run, prs[0], job, "github", f"{why}; resumed", result, url, minutes, b)
            print("GitHub refused that run: a new one is started", flush=True)
    print(f"pull request #{number} at {sha[:7]}: {where} ({why})", flush=True)
    url, minutes = None, 0
    if where == "github":
        pending(run, sha, GITHUB_PENDING)
        result, url, minutes = on_github(run, sha, head, number, why)
        if result == "refused":
            print("GitHub refused the run: the PC runs it", flush=True)
            where, why = "pc", "GitHub refused the run (fallback)"
    if where == "pc":
        pending(run, sha, "running on the owner's PC")
        result, minutes = ("passed", 0) if run.dry else on_pc(sha)
    return finish_pr(run, prs[0], job, where, why, result, url, minutes, b)


def pr_job():
    """The `[ci] jobs` entry of the pull request CI."""
    c = cfg()
    return "pr-ci" if "pr-ci" in c.ci_jobs else next(iter(c.ci_jobs))


def pending(run, sha, text):
    """Post the pending status before a run, or stop: a run whose result could not be posted would be spent for nothing, and the finisher
    reads this status to know whether `ci pr` is still at work."""
    error = set_status(run, sha, "pending", text)
    if error:
        raise SystemExit(f"{cfg().ci_status_context} could not be set pending on {sha[:7]}: {error}\nno run was started: check that gh "
                         "may write commit statuses on the repository, then run saani ci pr again")


def resume(run, sha):
    """The GitHub run to take over on `sha` instead of starting one: `[ci] status_context` is still the pending status of a GitHub run and
    a workflow_dispatch run of the CI workflow exists on that exact head (finished, or still running). None otherwise (#176)."""
    if not left_pending(combined_status(run, sha)):
        return None
    try:
        return resumable_run(list_runs(run), sha)
    except (SystemExit, ValueError):
        return None


def finish_pr(run, pr, job, where, why, result, url, minutes, b=None, by="ci pr"):
    """Post the result as `[ci] status_context` on the pull request's head, log it, comment `In PR`. A status GitHub refused stops the
    command with what to do: nothing else would post it."""
    c = cfg()
    number, sha = pr["number"], pr["headRefOid"]
    if result == "unfinished":
        log({"job": job, "pr": number, "sha": sha, "place": where, "why": why, "result": result, "minutes": minutes, "by": by})
        raise SystemExit(f"the GitHub run on {sha[:7]} has not ended after {WATCH_HOURS} hours ({url}): {c.ci_status_context} stays "
                         "pending; once it ends, saani ci pr posts its result")
    state = "success" if result == "passed" else "failure"
    place_text = "GitHub Actions" if where == "github" else "the PC"
    text = (f"the run on {place_text} was cancelled or timed out after {minutes} min: run saani ci pr again ({why})"
            if result == "cancelled" else f"{result} on {place_text} in {minutes} min ({why})")
    error = set_status(run, sha, state, text, url)
    log({"job": job, "pr": number, "sha": sha, "place": where, "why": why, "result": result, "minutes": minutes,
         "minutes_left_before": b["left"] if b else None, "by": by, **({"status_error": error} if error else {})})
    if error:
        again = ("run saani ci pr again: it posts this finished run's result without a new run" if where == "github"
                 else "run saani ci pr again (the PC runs it again)")
        raise SystemExit(f"the CI {result} on {place_text} for {sha[:7]}, but {c.ci_status_context} could not be posted: {error}\n{again}")
    print(f"{c.ci_status_context} on {sha[:7]}: {state}")
    comment_in_pr(run, number, pr.get("url"))
    return 0 if state == "success" else 1


def cmd_finish(run, sha, since, number, head, why, grace=FINISH_GRACE, tries=10, pause=30):
    """`saani ci finish`, started detached by `ci pr` right after its dispatch (or its resume): finds the run on `sha`, waits for it to end,
    leaves `ci pr` `grace` seconds, then posts the result only if `[ci] status_context` is still the pending status of a GitHub run (`ci pr`
    ended early). A run GitHub refused: the status says so and the next `saani ci pr` starts a new run. A failed read is asked again;
    whatever it does or gives up on is in build/saani-ci.json."""
    c = cfg()
    job = pr_job()
    entry = {"job": job, "pr": number, "sha": sha, "place": "github", "why": why, "by": "ci finish"}
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} finish: #{number} at {sha[:7]}, run since {since}", flush=True)
    try:
        found = find_run(run, sha, since)
        result, url, minutes = watch(run, found) if found else ("refused", None, 0)
        if result == "unfinished":
            log({**entry, "result": result, "error": f"the run has not ended after {WATCH_HOURS} hours: the status stays pending"})
            return 2
        time.sleep(grace)
        combined = None
        for i in range(tries):
            combined = combined_status(run, sha)
            if combined is not None:
                break
            time.sleep(pause if i < tries - 1 else 0)
        if combined is None:
            log({**entry, "result": result, "error": f"the status of {sha[:7]} could not be read: nothing posted"})
            print(f"finish: the status of {sha[:7]} could not be read: nothing posted; saani ci pr posts the run's result", flush=True)
            return 2
        if not left_pending(combined):
            print(f"finish: {c.ci_status_context} on {sha[:7]} is already posted: nothing to do", flush=True)
            return 0
        if result == "refused":
            error = set_status(run, sha, "failure", "GitHub refused the run and ci pr ended before the PC took it: run saani ci pr", url)
            log({**entry, "result": "refused", **({"status_error": error} if error else {})})
            return 1
        print(f"finish: ci pr ended before the run did; posting the result ({result})", flush=True)
        return finish_pr(run, {"number": number, "headRefOid": sha, "url": None}, job, "github", why, result, url, minutes,
                         by="ci finish")
    except SystemExit as e:
        log({**entry, "error": str(e) or "stopped"})
        print(f"finish: {e}", flush=True)
        return 2


def cmd_merged(run, number, cmd="ci merged"):
    """After a merge: the relabel (GitHub's workflow when it is on (sync); otherwise, or when it was refused, `[ci] relabel` or gh here) and the
    removal of the auto runs that are finished. `cmd`: the command the stage line of the comments names (`saani merge` passes its own)."""
    c = cfg()
    pr = run.json("gh", "pr", "view", str(number), "--repo", c.repo, "--json", "state,mergedAt,title,body,commits,mergeCommit") or {}
    if pr.get("state") != "MERGED":
        print(f"pull request #{number} is not merged: nothing to relabel")
        return 1
    print_closing(pr, number, run=run)
    relabel = c.ci_jobs.get("relabel", {})
    states = {w["name"]: w["state"] for w in run.json("gh", "workflow", "list", "--repo", c.repo, "--all", "--json", "name,state") or []}
    if relabel.get("workflow") and states.get(relabel["workflow"]) == "active":
        ok = relabel_run_after_merge(run, relabel["workflow"], pr.get("mergedAt"))
        if ok:
            print(f"the relabel ran on GitHub (run {ok[0]['databaseId']}): nothing to do here")
            log({"job": "relabel", "pr": number, "place": "github", "result": "passed"})
            comment_on_main(run, number, pr, cmd)
            drop_in_main_from_closed(run, number, pr)
            core.remove_auto_runs(core.finished_auto_runs(before=merged_at(pr)), run.dry)
            return 0
    if c.relabel:
        print("the relabel did not run on GitHub: running it here", flush=True)
        command = [*c.command("relabel"), str(number)]
        if run.dry:
            print("dry-run: " + " ".join(command))
            code = 0
        else:
            token = run.read("gh", "auth", "token")
            code = subprocess.run(command, cwd=c.root, env={**os.environ, "GH_TOKEN": token}).returncode
            log({"job": "relabel", "pr": number, "place": "pc", "result": "passed" if code == 0 else "failed"})
    else:
        code = relabel_issues(run, number, pr)
    if code == 0:
        comment_on_main(run, number, pr, cmd)
        if c.relabel:
            drop_in_main_from_closed(run, number, pr)
    core.remove_auto_runs(core.finished_auto_runs(before=merged_at(pr)), run.dry)
    return code


def relabel_run_after_merge(run, workflow, merged, tries=12, pause=5):
    """The successful relabel run of `workflow` created at or after the merge (`merged`, ISO time), or []: an older run belongs to an earlier
    merge. Right after a merge the run is not there yet, so it is polled for about a minute (`tries` x `pause` seconds); never in a dry run."""
    for attempt in range(tries):
        runs = run.json("gh", "run", "list", "--repo", cfg().repo, "--workflow", workflow, "--limit", "5",
                        "--json", "databaseId,conclusion,displayTitle,createdAt") or []
        ok = [r for r in runs if r.get("conclusion") == "success" and merged and r.get("createdAt", "") >= merged]
        if ok or run.dry or not merged:
            return ok
        if attempt + 1 < tries:
            time.sleep(pause)
    return []


def merged_at(pr):
    """When the pull request merged, as a naive local time (an auto run that began before it is over); None if unknown."""
    try:
        return datetime.datetime.fromisoformat(pr["mergedAt"].replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except (KeyError, TypeError, ValueError):
        return None


NAMING_FORM = re.compile(r"\b(?:refs?|close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(#\d+(?:\s*(?:,|and|&)\s*#\d+)*)", re.I)


def issues_named(pr):
    """The issue numbers a pull request names on purpose, in its title, body and commits: only after `refs`, `Closes`, `Fixes` or `Resolves`
    (any case; `refs #12, #13` names both). Free text (release notes, a quoted title or Result) names nothing, even with a `#n` in it."""
    texts = [pr.get("title") or "", pr.get("body") or ""]
    for commit in pr.get("commits") or []:
        texts.append(core.commit_message(commit))         # a headline GitHub cut is joined back first (#198)
    found = set()
    for group in NAMING_FORM.findall("\n".join(texts)):
        found.update(int(n) for n in re.findall(r"#(\d+)", group))
    return sorted(found)


CLOSING_KEYWORD = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)", re.I)


def closes_by_commit(pr):
    """{issue: short sha} for the issues a commit of the pull request closes by a keyword: GitHub closes them too once the commit reaches the
    default branch, even with the keyword and the number on two lines (#182). The first commit that closes an issue is named."""
    found = {}
    for commit in pr.get("commits") or []:
        text = core.commit_message(commit)
        for n in CLOSING_KEYWORD.findall(text):
            found.setdefault(int(n), (commit.get("oid") or "")[:7])
    return found


def closes_named(pr):
    """The issue numbers a pull request closes by GitHub's keywords (`Closes #n`): in its description (GitHub does not link keywords from the
    title) and in its commits' messages (#182). GitHub closes them at the merge into the default branch (what `saani release pr` writes for an
    issue whose Auto row is yes). The others it names (`refs #n`) stay open."""
    return sorted({int(n) for n in CLOSING_KEYWORD.findall(pr.get("body") or "")} | set(closes_by_commit(pr)))


def drop_in_main_from_closed(run, number, pr):
    """A project without a `[deploy] command`: the merge's close is the end, so in-main comes off the issues the merge closed, after a relabel
    that ran outside this code (the GitHub workflow, `[ci] relabel`) set it on them."""
    c = cfg()
    if c.deploy_command:
        return
    _, remove = profile.arrival("citadel")                  # the merge's close is the end: the Citadel's profile has no stage label
    for n in closes_named(pr):
        if n == number:
            continue
        info = run.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "labels") or {}
        have = [x["name"] for x in info.get("labels", [])]
        gone = [c.labels[k] for k in remove if c.labels[k] in have]
        if gone:
            print(f"#{n}: {', '.join(gone)} removed (closed by the merge, nothing to deploy)")
            try:
                run.write("gh", "issue", "edit", str(n), "--repo", c.repo, *[x for label in gone for x in ("--remove-label", label)])
            except SystemExit as e:
                print(e)


def closing_summary(pr, number):
    """(closed, open) numbers among the issues a pull request names: closed by GitHub at the merge, and left open for the owner (`refs`)."""
    closes = closes_named(pr)
    named = [n for n in issues_named(pr) if n != number]
    return [n for n in named if n in closes], [n for n in named if n not in closes]


def work_left(run, n):
    """"done" when nothing is left for the owner on issue `n` (what `notes.closes` says: Auto yes, or Auto no and Needs the owner No, and no
    open sub-issue), "left" when work is (Partly, an owner part, an open sub-issue, no At a glance), "missing" for a number gh cannot find
    (a typo in a commit) and "unreadable" for any other failure to read it (an outage). The last two print a warning and never stop the caller."""
    from . import milestones, notes
    try:
        body = (run.json("gh", "issue", "view", str(n), "--repo", cfg().repo, "--json", "body") or {}).get("body")
        summary = run.json("gh", "api", f"repos/{cfg().repo}/issues/{n}", "--jq", ".sub_issues_summary") or {}
    except (SystemExit, ValueError) as e:
        text = str(e).strip().splitlines()[-1] if str(e).strip() else type(e).__name__
        if isinstance(e, SystemExit) and milestones.MISSING.search(str(e)):
            print(f"warning: #{n} skipped, it cannot be found ({text})")
            return "missing"
        print(f"warning: could not read #{n} ({text}): it is kept open")
        return "unreadable"
    open_sub = (summary.get("total") or 0) > (summary.get("completed") or 0)
    return "left" if not notes.closes(body, open_sub) else "done"


def release_due(pr):
    """True when `[release] close_on_release` applies (no `[deploy] command`) and the merge of `pr` will make a release: `version_file` is set
    and the version in it changes (`pr` merged: its merge commit against its first parent; not yet: the integration branch against
    production) and has no release yet. A read that fails says no: the output then stays the unchanged one."""
    c = cfg()
    if not c.close_on_release or c.deploy_command or not c.version_file:
        return False
    from . import notes
    try:
        oid = (pr.get("mergeCommit") or {}).get("oid")
        base, new = (notes.gh("api", f"repos/{c.repo}/commits/{oid}", "--jq", ".parents[0].sha").strip(), oid) if oid else (c.production, c.integration)
        return notes.release_due(base, new)
    except (SystemExit, Exception):
        return False


def released_split(run, kept, pr):
    """(closed by the release, left open) among the `refs` issues `kept`, when the release will close them (`release_due`): it closes the ones
    with nothing left (`work_left`) and leaves the others open; a number gh cannot find is dropped (warned), one it cannot read stays open.
    Otherwise ([], kept). The third value is each issue's verdict ({} when no release is due), so a caller reads each issue once."""
    if run is None or not kept or not release_due(pr):
        return [], list(kept), {}
    state = {n: work_left(run, n) for n in kept}
    return [n for n in kept if state[n] == "done"], [n for n in kept if state[n] in ("left", "unreadable")], state


def print_closing(pr, number, dry=False, run=None):
    """Prints what the merge closes and what stays open; returns the verdict of each refs issue the release decides on (`released_split`).
    After a merge of a version that already has a release (`ci merged` by hand), the summary is stale: no release is due."""
    closed, kept = closing_summary(pr, number)
    released, kept, verdicts = released_split(run, kept, pr)
    prefix = "dry-run: " if dry else ""
    if released:
        print(f"{prefix}closed by the release (refs, nothing left, close_on_release): " + ", ".join(f"#{n}" for n in released))
    if closed:
        print(f"{prefix}closed by GitHub at the merge (Closes): " + ", ".join(f"#{n}" for n in closed) + "; Saani does not close them by hand")
    described = {int(n) for n in CLOSING_KEYWORD.findall(pr.get("body") or "")}
    by_commit = {n: sha for n, sha in closes_by_commit(pr).items() if n != number and n not in described}
    if by_commit:                                          # a keyword quoted in a commit message closes an issue too: say it before the merge
        print(f"{prefix}of those, closed only by a commit message's keyword, not the description: "
              + ", ".join(f"#{n} ({sha})" for n, sha in sorted(by_commit.items())) + "; check the commit means it")
    if kept:
        print(f"{prefix}stay open for the owner (refs): " + ", ".join(f"#{n}" for n in kept))
    return verdicts


def comment_in_pr(run, number, url=None):
    """`In PR` on each named issue that carries the in-dev label, once per pull request and issue. A gh failure only warns."""
    c = cfg()
    try:
        pr = run.json("gh", "pr", "view", str(number), "--repo", c.repo, "--json", "title,body,commits") or {}
    except (SystemExit, OSError, ValueError) as e:
        print(f"could not read pull request #{number} to comment its issues: {e}")
        return
    fields = {"PR": f"#{number}", **({"URL": url} if url else {})}
    for n in issues_named(pr):
        if n != number:
            comments.try_post(n, "in-pr", fields, io=run, once=f"#{number}", needs={c.labels["in_dev"]})


def merge_stage(n, pr):
    """The stage change `On main` reports on issue `n` when it differs from the default (the Launch Pad): an issue the merge closes in a
    project without a deploy ends in the Citadel, with no stage label (its profile); None otherwise."""
    c = cfg()
    if c.deploy_command or n not in closes_named(pr):
        return None
    _, remove = profile.arrival("citadel")
    return {"to": "citadel", "labels": stagelog.signed(None, [c.labels[k] for k in remove])}


def comment_on_main(run, number, pr, cmd="ci merged"):
    """`On main` on each named issue that carries in-main or in-dev, once per pull request: after the merge is confirmed, whoever did the
    relabel (this is also the retry of a run that stopped halfway). A gh failure only warns. It ends with the stage line, `cmd` its command."""
    c = cfg()
    oid = (pr.get("mergeCommit") or {}).get("oid")
    fields = {"PR": f"#{number}", **({"Merge commit": oid[:7]} if oid else {})}
    for n in issues_named(pr):
        if n != number:
            # an issue the merge ends (the Citadel) has lost in-dev by now, in the relabel that ran just before: it is said all the same
            needs = None if merge_stage(n, pr) else {c.labels["in_main"], c.labels["in_dev"]}
            comments.try_post(n, "on-main", fields, io=run, labels=False, once=f"#{number}", needs=needs, stage=merge_stage(n, pr), cmd=cmd)


def relabel_issues(run, number, pr):
    """The relabel done here, with gh: each issue the pull request names that carries the in-dev label swaps it for in-main. An issue the
    merge closes (`Closes #n`) gets in-main only when the project has a deploy (`[deploy] command`): the board shows it as To deploy until
    `saani deploy` removes the label; without a deploy the close is the end, and in-dev is only removed."""
    c = cfg()
    dev, main = c.labels["in_dev"], c.labels["in_main"]
    closes = set(closes_named(pr))
    failed = 0
    for n in issues_named(pr):
        info = run.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "labels,state") or {}
        have = [x["name"] for x in info.get("labels", [])]
        if dev not in have:
            continue
        # where the merge takes it: the Citadel (closed, no deploy) or the Launch Pad; the labels are that place's arrival (saani/profile.py)
        target = "citadel" if n in closes and not c.deploy_command else "pad"
        add, remove = profile.arrival(target)
        gone = [c.labels[k] for k in remove if c.labels[k] in have]
        changes = [x for label in gone for x in ("--remove-label", label)]
        changes += ["--add-label", c.labels[add]] if add else []
        print(f"#{n}: {', '.join(gone)} removed (closed by the merge, nothing to deploy)" if target == "citadel"
              else f"#{n}: {', '.join(gone)} -> {main}")
        try:
            run.write("gh", "issue", "edit", str(n), "--repo", c.repo, *changes)
        except SystemExit as e:
            print(e)
            failed += 1
            continue
    if not run.dry:
        log({"job": "relabel", "pr": number, "place": "pc", "result": "failed" if failed else "passed"})
    return 1 if failed else 0


def close_released(run, number, tag):
    """`[release] close_on_release`, a project without a `[deploy] command`: the release `tag` that `saani merge` just made is its deploy, so the
    open issues it carries with nothing left for the owner are finished. The candidates are the open issues the pull request names (`refs #n`)
    and the open ones labelled in-main (left by an earlier merge), each still carrying a stage label. One with nothing left (`work_left`) is
    closed as completed, loses in-dev and in-main, and gets a comment with the version; one with work left (Auto Partly, an owner part, an
    open sub-issue) stays open and loses in-dev only: it keeps in-main (its profile is the Launch Pad), and a later release checks it
    again and closes it once its work is done. A number gh
    cannot find, or one it cannot read, is warned and left alone. One whose write fails is printed and skipped: the merge and the release
    stand. Returns the numbers it closed (they go into the release's milestone, saani/milestones.py)."""
    c = cfg()
    done = []
    if not c.close_on_release or c.deploy_command:
        return done
    dev, main = c.labels["in_dev"], c.labels["in_main"]
    pr = run.json("gh", "pr", "view", str(number), "--repo", c.repo, "--json", "title,body,commits") or {}
    carried = set(issues_named(pr))
    listed = run.json("gh", "issue", "list", "--repo", c.repo, "--state", "open", "--label", main, "--json", "number", "--limit", "200") or []
    carried |= {i["number"] for i in listed}
    carried.discard(number)
    by_github = set(closes_named(pr))
    for n in sorted(carried):
        verdict = "done" if n in by_github else work_left(run, n)
        if verdict in ("missing", "unreadable"):              # warned by work_left: never closed, and the others go on
            continue
        try:
            info = run.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "labels,state") or {}
        except (SystemExit, ValueError) as e:
            print(f"warning: could not read #{n} ({str(e).strip().splitlines()[-1] if str(e).strip() else type(e).__name__}): it is kept open")
            continue
        have = [x["name"] for x in info.get("labels", [])]
        if info.get("state") != "OPEN" or not {dev, main} & set(have):
            continue
        gone = [label for label in (dev, main) if label in have]
        if verdict == "left":                                 # work left for the owner: it stays open, on main, not deployed: in-main stays (Launch Pad)
            print(f"#{n}: left open (work left for the owner)" + (f", {dev} removed" if dev in have else "") + (f", stays {main}" if main in have else ""))
            if dev in have:
                try:
                    run.write("gh", "issue", "edit", str(n), "--repo", c.repo, "--remove-label", dev)
                except SystemExit as e:
                    print(e)
            continue
        print(f"#{n}: closed as completed, {', '.join(gone)} removed (released in {tag}, nothing to deploy)")
        try:
            run.write("gh", "issue", "comment", str(n), "--repo", c.repo, "--body", f"Released in {tag} (pull request #{number}). The release is this project's deploy, so the issue is closed.")
            run.write("gh", "issue", "edit", str(n), "--repo", c.repo, *[x for label in gone for x in ("--remove-label", label)])
            run.write("gh", "issue", "close", str(n), "--repo", c.repo, "--reason", "completed")
        except SystemExit as e:
            print(e)
            continue
        done.append(n)
    return done


def preview_status(run, number):
    """A dry run of the merge: what GitHub closes and what stays open, the label change of each issue the pull request names, and the status
    each one that stays open would get (a closed issue is Done: GitHub sets it)."""
    c = cfg()
    pr = run.json("gh", "pr", "view", str(number), "--repo", c.repo, "--json", "title,body,commits") or {}
    verdicts = print_closing(pr, number, dry=True, run=run) or {}          # each refs issue's verdict, read once
    closes = set(closes_named(pr))
    dev, main = c.labels["in_dev"], c.labels["in_main"]
    for n in issues_named(pr):
        if n == number:
            continue
        if verdicts.get(n) == "unreadable":                         # warned once by print_closing
            print(f"dry-run: #{n}: could not read, left as is")
            continue
        info = run.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "labels") or {}
        have = {x["name"] for x in info.get("labels", [])}
        if not have & {dev, main} and not merge_stage(n, pr):         # no comment would be posted on it
            continue
        if n in closes:
            if dev in have:
                print(f"dry-run: #{n}: {dev} " + (f"-> {main}" if c.deploy_command else "removed (nothing to deploy)"))
        else:
            if dev in have:
                print(f"dry-run: #{n}: {dev} -> {main}")
            if verdicts.get(n) == "left" and have & {dev, main}:
                print(f"dry-run: #{n}: left open (work left for the owner), stays {main}")
            status.advance(n, "review", run)
        mark = comments.machine_line("on-main", merge_stage(n, pr), "merge", n, run)
        if mark:
            print(f"dry-run: #{n}: the comment ends with {mark}")


def run_command(args):
    run = Run(args.dry_run)
    c = cfg()
    if args.what == "merged":
        if not (args.job or "").isdigit():
            raise SystemExit("merged needs the pull request number")
        return cmd_merged(run, int(args.job))
    if args.what == "place":
        if args.job not in c.ci_jobs:
            raise SystemExit("place needs a job: " + ", ".join(c.ci_jobs))
        local = c.ci_where == "local"
        where, why = place(args.job, budget_or_none(run), not local and refused_this_month(run))
        print(f"{where}: {why}")
        return 0
    if args.what == "pr":
        return cmd_pr(run, args.head, args.pc)
    if args.what == "finish":
        if not re.fullmatch(r"[0-9a-f]{7,40}", args.job or "") or not args.since or not (args.pr or "").isdigit() or not args.head:
            raise SystemExit("finish needs the commit, --since, --pr and --head (ci pr starts it)")
        if args.launch:
            return launch_finisher(args.job, args.since, int(args.pr), args.head, args.why or "")
        return cmd_finish(run, args.job, args.since, int(args.pr), args.head, args.why or "")
    return {"status": cmd_status, "sync": cmd_sync}[args.what](run)


def add_parsers(sub):
    p = sub.add_parser("ci", help="CI where [ci] where says: cloud (GitHub Actions, the PC as fallback; a private repo within its free minutes) or local (always the PC)")
    p.add_argument("what", choices=["status", "sync", "pr", "place", "merged", "finish"])
    p.add_argument("job", nargs="?", help="the job for place, the pull request number for merged, the commit for finish")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--head", help="pr: the pull request's branch (default: the integration branch; a hotfix branch)")
    p.add_argument("--pc", action="store_true", help="pr: run the CI on the PC whatever the budget says")
    p.add_argument("--since", help="finish: the dispatch time (ci pr starts finish detached, after its dispatch)")
    p.add_argument("--pr", help="finish: the pull request number")
    p.add_argument("--why", help="finish: why the run went to GitHub, for the status")
    p.add_argument("--launch", action="store_true", help="finish: start the finisher detached and exit (ci pr starts it so)")
    p.set_defaults(run=run_command)
