"""saani deploy [--dry-run] [--skip-ci WHY]: the deployer (docs/SAANI.md, "Deploy"). Standard library only.

Steps, each printed, the first failure stops with what to do next:
  1. the production branch's head has the `[ci] status_context` status `success` and no failed or pending check run; a head not green
     on itself yet (no status, or a run still pending: what `saani merge` leaves) counts when its tree equals a green parent's; a red
     status or a failed check run on the head always refuses; a check run GitHub never started (merge.never_started) is not run: named, neither passed nor failed;
  2. no issue in production since the prod tag has an At a glance "Deploy" row that says not to deploy;
  3. the key in the SSH agent when a command uses {key} (saani/keyload.py), the `[deploy] checks`, then the `[deploy] dry_run` command;
  4. no two deploys at once: a deploy job of the project's own CI (`[deploy] ci_deploy_jobs`) running or about to run on the commit is
     waited for (wait_for_deploys; never skipped by --skip-ci); then production fetched again (it must still be the commit checked), then the `[deploy] command` with a timeout, its output shown as it
     comes and kept in build/saani-deploy-<UTC>.log of the main checkout; a success is exit 0 and, when `log_ok` is set, a match of that
     regex in the output;
  5. the prod tag moved to the deployed commit and pushed (the one force push Saani does: the moving tag, nothing else), `### ✔ Deployed`
     on each issue in the range (open or closed, once per commit) with the in_main / in_dev labels removed, and a GitHub Deployment
     (REST deployments + a `success` status, environment `[deploy] environment`). No issue is closed here: the merge of the release
     pull request closed them (`Closes #n`, docs/SAANI.md).
`--skip-ci "<why>"` (the owner's, typed by hand; never an auto run's) skips step 1 only, when GitHub will not run the CI: it prints what the
gate said and the reason, writes both into the deploy log, and every other step runs as usual.
`--dry-run` stops after step 3 (and says what step 4 would wait for) and prints the deploy command. The key's path is only passed through: it is printed as `<key>`, the key's
content is never read. `saani merge --deploy` calls `run(args)` after the merge.
"""
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time

from . import ci, comments, config, glance, keyload, kpis, merge, stagelog


class Stop(Exception):
    """A step failed: the message says what and what to do next."""


class CiRefused(Stop):
    """Step 1 refused: the only refusal --skip-ci skips."""


AUTO_VAR = "SAANI_AUTO_WATCH"        # auto.WATCH_VAR: in the environment of a headless auto run, where --skip-ci is refused


def cfg():
    return config.current()


# ---------------------------------------------------------------- pure functions

def expand(command, show_key=False, sha=""):
    """A command list from the settings with `{python}`, `{sha}` (the commit to deploy), `{root}`, `{deploy_dir}` and `{key}` replaced. `show_key`: `{key}` becomes
    `<key>` (for printing)."""
    c = cfg()
    if any("{key}" in part for part in command) and not c.deploy_key:
        raise Stop("a [deploy] command uses {key} but [deploy] key is empty: set the path of the deploy key in saani.toml")
    key = "<key>" if show_key else c.deploy_key
    return [c.expand_text(part.replace("{python}", sys.executable).replace("{sha}", sha).replace("{key}", key)) for part in command]


def issues_in(log):
    """The issue numbers the commit messages of `log` (separated by a record separator, \\x1e) name with `refs #n`, also `refs #12, #13 and
    #14`, once each."""
    found = []
    for message in (log or "").split("\x1e"):
        found += [n for n in kpis.issues_in(message) if n not in found]
    return found


def says_do_not_deploy(body):
    """The text of the At a glance Deploy row when it says not to deploy (glance.deploy_blocked), else None."""
    return glance.deploy_blocked(body)


def same_tree_parents(parents, tree, trees):
    """The parents (shas) whose tree is `tree`, given {sha: tree}."""
    return [p for p in parents if trees.get(p) == tree]


def succeeded(code, output, log_ok):
    """A deploy succeeded when it exited 0 and, if `log_ok` is set, its output matches it."""
    return code == 0 and (not log_ok or re.search(log_ok, output or "") is not None)


def outcome(code):
    return "timed out" if code is None else f"exit {code}"


# ---------------------------------------------------------------- the steps

def execute(command, timeout=None, echo=True, sink=None):
    """(exit code, output) of a command run in the main checkout, stdout and stderr together. The output is shown as it comes (`echo`: an SSH
    agent's prompt to confirm presence must reach the owner) and written to `sink` (an open file) as it comes. Code None on a timeout: the
    process is killed and the output so far is kept."""
    lines = []
    try:
        proc = subprocess.Popen(command, cwd=cfg().root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as e:
        return 127, f"could not start {command[0]}: {e}\n"

    def read():
        for line in proc.stdout:
            lines.append(line)
            if echo:
                print("  | " + line.rstrip("\n"), flush=True)
            if sink:
                sink.write(line)
                sink.flush()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = None
    reader.join(5)
    return code, "".join(lines)


def tree_of(gh, rev):
    return gh.read("git", "rev-parse", f"{rev}^{{tree}}")


def ci_of(gh, sha):
    """(state, checks, skipped) of a commit: its `[ci] status_context` state (None: no status), its check runs (`gh api .../check-runs`) and
    the ids of those GitHub never started (merge.not_run)."""
    c = cfg()
    status = gh.json("gh", "api", f"repos/{c.repo}/commits/{sha}/status")
    checks = gh.json("gh", "api", f"repos/{c.repo}/commits/{sha}/check-runs?per_page=100", "--paginate")
    return merge.ci_state(status), checks, merge.not_run(gh, checks)


def green_on_itself(gh, sha):
    """(state, problem, note) of a commit: its `[ci] status_context` state (None: no status), what its check runs forbid (None: nothing) and
    the line naming those GitHub never started (None: none). A run never started is "not run": it neither passes nor fails."""
    state, checks, skipped = ci_of(gh, sha)
    return state, merge.check_runs_problem(checks, sha[:7], skipped), merge.not_run_note(checks, skipped, sha[:7])


def counted_runs(checks, skipped=()):
    """The check runs of `checks` that count: those GitHub never started (`skipped`) left out."""
    return [r for r in (checks or {}).get("check_runs", []) if r.get("id") is None or r.get("id") not in skipped]


def failed_runs(runs):
    return [r for r in runs if r.get("status") == "completed" and r.get("conclusion") not in merge.PASSED_CHECKS]


def pending_runs(runs):
    return [r for r in runs if r.get("status") != "completed"]


def deploy_jobs(runs, pattern):
    """The runs whose name matches `pattern` (case ignored): the deploy jobs of the project's own CI. An empty pattern: every run may
    deploy."""
    return [r for r in runs if not pattern or re.search(pattern, str(r.get("name") or ""), re.I)]


def names(runs):
    return ", ".join(str(r.get("name")) for r in runs)


def minutes_between(start, end):
    """Minutes from one ISO time (GitHub's `2026-12-05T10:00:00Z`) to another, or None."""
    try:
        a, b = (datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00")) for t in (start, end))
    except ValueError:
        return None
    return (b - a).total_seconds() / 60


def usual_minutes(workflow_runs):
    """The median length in whole minutes (rounded up, at least 1) of past runs (`run_started_at` to `updated_at`), or None when none can
    be timed."""
    spans = sorted(m for m in (minutes_between(r.get("run_started_at"), r.get("updated_at")) for r in workflow_runs or ()) if m is not None and m >= 0)
    if not spans:
        return None
    middle = spans[len(spans) // 2] if len(spans) % 2 else (spans[len(spans) // 2 - 1] + spans[len(spans) // 2]) / 2
    return max(1, -int(-middle // 1))


def run_words(run):
    """`the run <name> (usually about N min)` for (name, minutes) from usual_run; `a run of the project's CI` when unknown."""
    if not run or not run[0]:
        return "a run of the project's CI"
    return f"the run {run[0]}" + (f" (usually about {run[1]} min)" if run[1] else " (no past run to time it)")


def usual_of_workflow(gh, workflow_id):
    """The usual length in minutes of a workflow's last successful runs, or None. Best effort."""
    try:
        past = gh.json("gh", "api", f"repos/{cfg().repo}/actions/workflows/{workflow_id}/runs?status=success&per_page=10") or {}
        return usual_minutes(past.get("workflow_runs"))
    except (SystemExit, ValueError, AttributeError):
        return None


def usual_run(gh, runs):
    """(workflow run name, usual minutes or None) of the GitHub Actions run behind the first of `runs` that is an Actions job, or None.
    Best effort: a read that fails gives None (the message then says less)."""
    repo = cfg().repo
    for r in runs:
        if r.get("id") is None or (r.get("app") or {}).get("slug") != "github-actions":
            continue
        try:
            job = gh.json("gh", "api", f"repos/{repo}/actions/jobs/{r['id']}") or {}
            run = gh.json("gh", "api", f"repos/{repo}/actions/runs/{job['run_id']}") or {}
        except (SystemExit, ValueError, KeyError, TypeError):
            return None
        return run.get("name") or job.get("workflow_name"), (usual_of_workflow(gh, run["workflow_id"]) if run.get("workflow_id") else None)
    return None


def same_tree_twins(gh, sha):
    """The parents of `sha` with its tree, each as (parent, state, problem, note) (green_on_itself), and whether `sha` is a merge commit."""
    parents = gh.read("git", "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if not parents:
        return [], False
    tree = tree_of(gh, sha)
    return [(p, *green_on_itself(gh, p)) for p in same_tree_parents(parents, tree, {p: tree_of(gh, p) for p in parents})], len(parents) > 1


def twin_words(sha, twins, merged):
    """Why the head's tree proves nothing: its tree equals no parent's (production had moved), or the parent with its tree is not green."""
    c = cfg()
    if not twins:
        return (f"its tree equals no parent's ({c.production} had moved: a hotfix, a direct commit), so no green {c.ci_status_context} "
                f"covers this content" if merged else f"it is not a merge commit, so no other commit's {c.ci_status_context} covers it")
    p, state, problem, _ = twins[0]
    why = problem or (f"{c.ci_status_context} is {state}" if state else f"it has no {c.ci_status_context} status")
    return f"its tree equals that of {p[:7]}, but {p[:7]} is not green ({why})"


POLL_SECONDS = 20
GRACE_SECONDS = 90          # how long a fresh head is given for the push run its production branch usually gets to appear
FRESH_MINUTES = 10          # a head committed this recently may still get its push run


def sleep(seconds):
    time.sleep(seconds)


def actions_list(gh, path, key):
    """The list under `key` of an Actions API answer (`repos/<repo>/<path>`), or None when it cannot be read."""
    try:
        answer = gh.json("gh", "api", f"repos/{cfg().repo}/{path}")
        return (answer or {}).get(key) or []
    except (SystemExit, ValueError, AttributeError):
        return None


def deploying_workflows(gh, sha):
    """{workflow id: name} of the workflows whose last completed push run on production (on another commit than `sha`) had a job named
    like a deploy job (`[deploy] ci_deploy_jobs`) that was not skipped: the project's own CI deploys on a push. {} when none, or when
    Actions cannot be read (said in one line: only the check runs are then looked at)."""
    c = cfg()
    found, seen = {}, set()
    past = actions_list(gh, f"actions/runs?branch={c.production}&event=push&status=completed&per_page=20", "workflow_runs")
    if past is None:
        print("4. the Actions runs could not be read: only the commit's check runs are looked at for a deploy of the project's own CI")
    for r in past or []:
        wid = r.get("workflow_id")
        if wid in seen or r.get("head_sha") == sha or r.get("id") is None:
            continue
        seen.add(wid)
        jobs = deploy_jobs(actions_list(gh, f"actions/runs/{r['id']}/jobs?per_page=100", "jobs") or [], c.deploy_ci_jobs)
        if any(j.get("conclusion") != "skipped" for j in jobs):          # a deploy job always skipped on production pushes deploys nothing
            found[wid] = r.get("name") or str(wid)
    return found


def deploys_on(gh, sha, habits):
    """What of the project's own CI deploys `sha` now or is about to: (words, what to time, missing) where `words` names the deploy
    jobs not finished (check runs, Actions jobs, or a run whose deploy job is not created yet) and `missing` the workflows of `habits`
    (deploying_workflows) with no run on `sha` yet; what to time is a workflow id, else the deploy check runs not finished. Raises Stop
    when a deploy job of it failed: no deploy over a failed one."""
    c = cfg()
    _, checks, skipped = ci_of(gh, sha)
    runs = deploy_jobs(counted_runs(checks, skipped), c.deploy_ci_jobs)
    failed = [str(r.get("name")) for r in failed_runs(runs)]
    words = [str(r.get("name")) for r in pending_runs(runs)]
    timed = None
    head_runs = actions_list(gh, f"actions/runs?head_sha={sha}&per_page=100", "workflow_runs")
    for r in head_runs or []:
        if r.get("status") == "completed" or r.get("id") is None:
            continue
        jobs = deploy_jobs(actions_list(gh, f"actions/runs/{r['id']}/jobs?per_page=100", "jobs") or [], c.deploy_ci_jobs)
        failed += [str(j.get("name")) for j in failed_runs(jobs) if str(j.get("name")) not in failed]
        open_jobs = [str(j.get("name")) for j in pending_runs(jobs)]
        if open_jobs or (not jobs and r.get("workflow_id") in habits):
            timed = timed or r.get("workflow_id")
        words += [n for n in open_jobs if n not in words]
        if not jobs and r.get("workflow_id") in habits:
            words.append(f"{r.get('name') or habits[r['workflow_id']]} (its deploy job is not created yet)")
    if failed:
        raise Stop(f"the deploy job {', '.join(failed)} of the project's own CI did not pass on {sha[:7]}: read its log, fix or re-run "
                   f"it on GitHub, then saani deploy again")
    present = {r.get("workflow_id") for r in head_runs or []}
    missing = [] if head_runs is None else [w for w in habits if w not in present]
    return words, timed or [r for r in pending_runs(runs)], missing


def fresh(gh, sha):
    """True when `sha` was committed less than FRESH_MINUTES ago (its push run may not have appeared yet)."""
    try:
        when = int(gh.read("git", "log", "-1", "--format=%ct", sha, check=False) or "")
    except (ValueError, SystemExit):
        return False
    return datetime.datetime.now(datetime.timezone.utc).timestamp() - when < FRESH_MINUTES * 60


def wait_for_deploys(gh, sha, dry=False):
    """No two deploys at once: while the project's own CI deploys `sha` or is about to (deploys_on), wait for it, up to the deploy timeout.
    A fresh head is given GRACE_SECONDS for the push run its production branch usually gets. Raises Stop (never skipped by --skip-ci) on a
    failed deploy job or the timeout. A dry run says what it would wait for and waits for nothing."""
    c = cfg()
    habits = deploying_workflows(gh, sha)
    young = bool(habits) and fresh(gh, sha)
    start = time.monotonic()
    said = gave_up = False
    while True:
        words, timed, missing = deploys_on(gh, sha, habits)
        if missing and (gave_up or not young or time.monotonic() - start > GRACE_SECONDS):
            if young and not gave_up:
                print(f"4. no run of {', '.join(habits[w] for w in missing)} appeared on {sha[:7]} within {GRACE_SECONDS} s: going on")
            gave_up, missing = young, []
        todo = words + [f"{habits[w]} (its run has not started yet)" for w in missing]
        if not todo:
            if said:
                print(f"4. the project's own CI no longer deploys {sha[:7]}: going on")
            return
        if not said:
            if isinstance(timed, list):
                usual = (usual_run(gh, timed) or (None, None))[1] if timed else (usual_of_workflow(gh, missing[0]) if missing else None)
            else:
                usual = usual_of_workflow(gh, timed)
            print(f"4. {'the deploy would wait' if dry else 'waiting'} for {', '.join(todo)} on {sha[:7]}: the project's own CI deploying it"
                  + (f" (usually about {usual} min)" if usual else "") + "; no two deploys at once", flush=True)
            said = True
            if dry:
                return
        if time.monotonic() - start > c.deploy_timeout_minutes * 60:
            raise Stop(f"{', '.join(todo)} still running on {sha[:7]} after {c.deploy_timeout_minutes:g} minutes: the project's own CI is "
                       f"deploying; wait for it, then saani deploy again")
        sleep(POLL_SECONDS)


def production_head(gh):
    """Production and the prod tag fetched; the production head's sha."""
    c = cfg()
    gh.read("git", "fetch", "-q", "origin", c.production)
    gh.read("git", "fetch", "-q", "--force", "origin", f"refs/tags/{c.prod_tag}:refs/tags/{c.prod_tag}", check=False)
    return gh.read("git", "rev-parse", f"origin/{c.production}")


def step_ci(gh, sha):
    """Step 1: the CI of the production head `sha`. Raises CiRefused when it is not green, on itself or through a parent with its tree."""
    c = cfg()
    state, checks, skipped = ci_of(gh, sha)
    note = merge.not_run_note(checks, skipped, sha[:7])
    if note:
        print("1. " + note)
    if state not in (None, "success", "pending"):
        raise CiRefused(f"{c.ci_status_context} is {state} on {sha[:7]}, the head of {c.production}: wait for it or fix it, then saani deploy again")
    runs = counted_runs(checks, skipped)
    if failed_runs(runs):    # the head's own check runs (e.g. workflows on the push to production) count, status or not
        raise CiRefused(merge.check_runs_problem(checks, sha[:7], skipped) + " (then saani deploy again)")
    pending = pending_runs(runs)
    if state == "success" and not pending:
        print(f"1. CI: {c.ci_status_context} is success on {sha[:7]} (origin/{c.production})")
        return sha
    # Not green on itself yet: a commit with the same tree (what `gh pr merge --merge` leaves when production had not moved) whose CI is
    # green proves the same content; the push run on the head re-checks identical files, only its deploy job is waited for.
    twins, merged = same_tree_twins(gh, sha)
    green = [t for t in twins if t[1] == "success" and not t[2]]
    if green:
        parent, _, _, pnote = green[0]
        if pnote:
            print("1. " + pnote)
        print(f"1. CI: {sha[:7]} is a {'merge ' if merged else ''}commit with the tree of {parent[:7]}, where {c.ci_status_context} is "
              f"success and no check run failed or is pending: the same content, already proven"
              + (f"; still running on {sha[:7]}: {names(pending)} (not waited for; a deploy job of it is, before the deploy)" if pending else ""))
        return sha
    why = twin_words(sha, twins, merged)
    if pending or state == "pending":
        running = (f"{names(pending)}: a check run has not finished; {run_words(usual_run(gh, pending))}" if pending
                   else f"{c.ci_status_context} is pending")
        raise CiRefused(f"CI still running on {sha[:7]}, the head of {c.production} ({running}), and {why}: wait for it, then saani deploy "
                        f"again")
    raise CiRefused(f"no {c.ci_status_context} status on {sha[:7]}, the head of {c.production}, and it is not a merge of a green commit with the "
                    f"same content ({why}): production holds something CI has not seen. Open a new {c.integration} -> {c.production} pull "
                    f"request (saani ci pr), merge it (saani merge), then saani deploy again")


class Labels(list):
    """The label names of an issue of the range, with its `state` (OPEN or CLOSED) when the read gave it: still a plain list for callers."""
    state = None

    def __init__(self, names, state=None):
        super().__init__(names)
        self.state = state


def deployed_stage(labels):
    """The `stage` of the `Deployed` comment of an issue with these labels: it leaves the Launch Pad (when it carried in-main) for the place
    the profile gives it without the labels the deploy removes: the Citadel when it is closed, else (an open `refs` issue waits for the
    owner) the place its other signals say, never the Citadel."""
    from . import profile
    c = cfg()
    drop = labels_to_drop(labels)
    left = [x for x in labels if x not in drop]
    found = profile.resolve(profile.read({"labels": left, "state": getattr(labels, "state", None) or "OPEN"}, git="production", statuses_on=False))
    return {"from": "pad" if c.labels["in_main"] in labels else stagelog.UNKNOWN, "to": found.place if found else stagelog.UNKNOWN,
            "labels": stagelog.signed(None, drop)}


def step_issues(gh, sha):
    """Step 2: the issues in production since the prod tag. Returns [(number, label names)] of the range."""
    c = cfg()
    found, blocked = [], []
    if not gh.ok("git", "rev-parse", "-q", "--verify", f"refs/tags/{c.prod_tag}"):
        # A first deploy: there is no range, so the issues merged and not yet deployed are those labelled in_main, open or closed (the merge
        # of the release pull request closed most of them).
        print(f"2. no {c.prod_tag} tag: a first deploy; the {c.labels['in_main']} issues (open or closed) are read for the marker and recorded")
        for issue in gh.json("gh", "issue", "list", "--repo", c.repo, "--label", c.labels["in_main"], "--state", "all", "--limit", "200",
                             "--json", "number,body,labels,state") or []:
            text = says_do_not_deploy(issue.get("body"))
            if text:
                blocked.append((issue["number"], text))
            found.append((issue["number"], Labels([lab.get("name") for lab in issue.get("labels", [])], issue.get("state"))))
    else:
        for n in issues_in(gh.read("git", "log", "--format=%B%x1e", f"{c.prod_tag}..{sha}")):
            issue = gh.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "number,body,labels,state") or {}
            text = says_do_not_deploy(issue.get("body"))
            if text:
                blocked.append((n, text))
            found.append((n, Labels([lab.get("name") for lab in issue.get("labels", [])], issue.get("state"))))
    if blocked:
        listing = "\n".join(f"   #{n}: Deploy: {t}" for n, t in blocked)
        raise Stop(f"issues in {c.production} say not to deploy:\n{listing}\n"
                   f"   Fix the issue or revert its commits (or correct its At a glance Deploy row if it is wrong), then saani deploy again")
    if found:
        listed = ", ".join("#" + str(n) for n, _ in found)
        print(f"2. issues since {c.prod_tag}: {listed}; none says not to deploy")
    return found


def uses_key(dry=False):
    """True when a [deploy] check, the dry run or (not in a dry run, which never runs it) the deploy uses `{key}`: the key must then be in the
    SSH agent."""
    c = cfg()
    commands = [*c.deploy_checks, c.deploy_dry_run] + ([] if dry else [c.deploy_command])
    return bool(c.deploy_key) and any("{key}" in part for command in commands for part in command)


def key_seconds():
    """How long the key may stay in the agent: the run only (every command that may use it and the wait for the project's own CI deploy,
    each up to the timeout, and a margin)."""
    c = cfg()
    commands = len(c.deploy_checks) + (1 if c.deploy_dry_run else 0) + 1 + 1
    return int(c.deploy_timeout_minutes * 60 * commands) + 600


def step_key(dry=False):
    """Step 3, before the checks: the deploy key in the SSH agent (docs/SAANI.md, "The key"). Returns True when Saani loaded it (the run
    removes it at the end), False when it was there already or no command uses it. The passphrase is typed into a dialog or a terminal and goes
    to ssh-add only."""
    c = cfg()
    if not uses_key(dry):
        return False
    try:
        how = keyload.ensure(c.deploy_key, c.deploy_key_prompt, key_seconds())
    except keyload.NoKey as e:
        raise Stop(f"the deploy key is not loaded: {e}")
    if how == "present":
        print("3. the deploy key is in the SSH agent: no prompt")
        return False
    print(f"3. the deploy key is loaded for this run (through the {how}); it is removed from the agent at the end")
    return True


def step_checks(sha):
    """Step 3: the checks, then the dry run."""
    c = cfg()
    seconds = c.deploy_timeout_minutes * 60
    for i, command in enumerate(c.deploy_checks, 1):
        shown = " ".join(expand(command, True, sha))
        code, out = execute(expand(command, sha=sha), seconds)
        if code != 0:
            raise Stop(f"check {i} failed ({shown}: {outcome(code)}): fix what it names, then saani deploy again")
        print(f"3. check {i} ok: {shown}")
    if not c.deploy_checks:
        print("3. no [deploy] checks")
    if not c.deploy_dry_run:
        print("3. no [deploy] dry_run: skipped")
        return
    shown = " ".join(expand(c.deploy_dry_run, True, sha))
    code, out = execute(expand(c.deploy_dry_run, sha=sha), seconds)
    if code != 0:
        raise Stop(f"the dry run failed ({shown}: {outcome(code)}): read its output above, fix, then saani deploy again")
    print(f"3. dry run ok: {shown}")


def step_deploy(gh, sha, skipped=None):
    """Step 4: production fetched again, then the deploy; its output into the log as it comes. Returns the log's file name. `skipped`:
    (the owner's reason, what the CI gate said) when --skip-ci skipped it, written at the top of the log."""
    c = cfg()
    gh.read("git", "fetch", "-q", "origin", c.production)
    now = gh.read("git", "rev-parse", f"origin/{c.production}")
    if now != sha:
        raise Stop(f"origin/{c.production} moved from {sha[:7]} to {now[:7]} while the checks ran: that commit has not been checked. "
                   f"Nothing was deployed; run saani deploy again")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = c.root / "build" / f"saani-deploy-{stamp}.log"
    shown = " ".join(expand(c.deploy_command, True, sha))
    print(f"4. deploying {sha[:7]}: {shown} (timeout {c.deploy_timeout_minutes:g} minutes; a command that uses the key may ask for its tap)",
          flush=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as sink:
        sink.write(f"# saani deploy {sha}\n# {shown}\n")
        if skipped:
            why, said = (" ".join(str(x).split()) for x in skipped)
            sink.write(f"# CI gate skipped (--skip-ci, the owner's): {why}\n# the gate said: {said}\n")
        code, out = execute(expand(c.deploy_command, sha=sha), c.deploy_timeout_minutes * 60, sink=sink)
        sink.write(f"# exit: {outcome(code)}\n")
    if code is None:
        raise Stop(f"the deploy timed out after {c.deploy_timeout_minutes:g} minutes and was stopped; the log is {log}. The server may be "
                   f"half-done: look at it before running saani deploy again. The prod tag was not moved, no issue commented")
    if not succeeded(code, out, c.deploy_log_ok):
        why = f"exit {code}" if code != 0 else f"the output does not match log_ok ({c.deploy_log_ok})"
        raise Stop(f"the deploy failed ({why}); the log is {log}. The prod tag was not moved, no issue commented: read the log, fix, "
                   f"and run saani deploy again (the deployer agent reads a log and says what it means)")
    print(f"4. deploy ok (exit 0{', log_ok matched' if c.deploy_log_ok else ''}); log: {log.name}")
    return log.name


def step_after(gh, sha, found, log_name):
    """Step 5: the prod tag, then `✔ Deployed` and the label removal on each issue of the range, then the GitHub Deployment. Returns 0 or 1."""
    c = cfg()
    code = 0
    try:
        gh.read("git", "tag", "-f", c.prod_tag, sha)
        gh.read("git", "push", "origin", f"refs/tags/{c.prod_tag}", "--force")      # the only force push Saani does: the moving tag
        print(f"5. {c.prod_tag} tag moved to {sha[:7]} and pushed")
    except SystemExit as e:
        print(f"5. the deploy is done but the {c.prod_tag} tag was not moved: {e}\n   Move it by hand: git tag -f {c.prod_tag} {sha}, "
              f"then git push origin refs/tags/{c.prod_tag} --force")
        code = 1
    for n, labels in found:                       # open or closed: the merge closed them, the deploy only records itself
        drop = labels_to_drop(labels)
        try:
            posted = comments.try_post(n, "deployed", {"Commit": sha[:7], "Log": log_name}, io=gh, labels=False, once=sha[:7],
                                   stage=deployed_stage(labels))
            if drop:
                gh.write("gh", "issue", "edit", str(n), "--repo", c.repo, *[x for label in drop for x in ("--remove-label", label)])
            print(f"   #{n}: " + ("commented ✔ Deployed" if posted else "already commented (or the comment failed)")
                  + (f"; removed {', '.join(drop)}" if drop else ""))
        except SystemExit as e:
            print(f"   #{n}: could not comment or remove the label ({e}): do it by hand")
            code = 1
    return code | record_deployment(gh, sha, log_name)


def labels_to_drop(labels):
    """The in_main / in_dev label names among `labels`: what a deploy takes off an issue (in this order)."""
    c = cfg()
    return [c.labels[k] for k in ("in_main", "in_dev") if c.labels[k] in (labels or [])]


def deployment_payload(sha, log_name=""):
    """The body of the REST call that creates the GitHub Deployment: no required contexts (the deployer's own step 1 judged the CI, and
    --skip-ci may have skipped it), no auto merge."""
    c = cfg()
    return {"ref": sha, "environment": c.deploy_environment, "auto_merge": False, "required_contexts": [],
            "production_environment": c.deploy_environment == "production", "transient_environment": False,
            "description": f"saani deploy {sha[:7]}" + (f" ({log_name})" if log_name else "")}


def record_deployment(gh, sha, log_name):
    """A GitHub Deployment on the deployed commit (REST `deployments`) and its `success` status. Returns 0, or 1 when it could not be
    recorded (the deploy itself is done: it says so and what to do)."""
    c = cfg()
    body = c.root / "build" / (log_name.rsplit(".", 1)[0] + "-deployment.json")
    try:
        body.parent.mkdir(parents=True, exist_ok=True)
        body.write_text(json.dumps(deployment_payload(sha, log_name)), encoding="utf-8")
        made = json.loads(gh.write("gh", "api", f"repos/{c.repo}/deployments", "--method", "POST", "--input", str(body)) or "{}")
        number = made.get("id")
        if not number:
            raise SystemExit("GitHub gave no deployment id")
        gh.write("gh", "api", f"repos/{c.repo}/deployments/{number}/statuses", "--method", "POST",
                 "-f", "state=success", "-f", f"environment={c.deploy_environment}", "-f", f"description=deployed {sha[:7]}")
    except (SystemExit, OSError, ValueError) as e:
        print(f"5. the deploy is done but the GitHub Deployment was not recorded: {e}\n   Record it by hand if you want it on the repository's Deployments")
        return 1
    print(f"5. GitHub Deployment recorded: {sha[:7]} to {c.deploy_environment}, status success")
    return 0


def preview(found, sha):
    """The dry run's lines for step 5: the comments, the label changes and the Deployment (nothing is written)."""
    c = cfg()
    for n, labels in found:
        drop = labels_to_drop(labels)
        print(f"dry-run: #{n}: comment ### ✔ Deployed ({sha[:7]})" + (f"; remove {', '.join(drop)}" if drop else "") + "; the issue is not closed here")
        mark = comments.machine_line("deployed", deployed_stage(labels), "deploy", n)
        if mark:
            print(f"dry-run: #{n}: the comment ends with {mark}")
    print(f"dry-run: GitHub Deployment of {sha[:7]} to {c.deploy_environment}, then its success status")


def run(args):
    """`saani deploy` and the deploy step of `saani merge --deploy`: 0 deployed (or the dry run passed), 1 refused or failed."""
    c = cfg()
    if not c.deploy_command:
        print("refused: no [deploy] command in saani.toml (docs/CONFIG.md, [deploy])")
        return 1
    try:
        re.compile(c.deploy_log_ok)
    except re.error as e:
        print(f"refused: [deploy] log_ok is not a valid regex ({e}): fix saani.toml")
        return 1
    try:
        re.compile(c.deploy_ci_jobs)
    except re.error as e:
        print(f"refused: [deploy] ci_deploy_jobs is not a valid regex ({e}): fix saani.toml")
        return 1
    why = getattr(args, "skip_ci", None)
    if why is not None:
        why = " ".join(why.split())
        if not why:
            print('refused: --skip-ci needs the reason, in words: saani deploy --skip-ci "<why the CI gate cannot pass>"')
            return 1
        if os.environ.get(AUTO_VAR):
            print("refused: --skip-ci in an auto run: only the owner skips the CI gate, from their own terminal or session")
            return 1
    gh = ci.Run(False)
    loaded = False
    try:
        sha = production_head(gh)
        skipped = None
        try:
            step_ci(gh, sha)
            if why is not None:
                print("1. --skip-ci not needed: the CI gate passed, nothing was skipped")
        except CiRefused as e:
            if why is None:
                raise
            skipped = (why, str(e))
            print(f"1. CI gate SKIPPED (--skip-ci): {why}\n   the gate said: {e}\n   the issues, the checks, the dry run and the deploy still run")
        found = step_issues(gh, sha)
        loaded = step_key(getattr(args, "dry_run", False))
        step_checks(sha)
        wait_for_deploys(gh, sha, getattr(args, "dry_run", False))
        if getattr(args, "dry_run", False):
            print("dry-run: would deploy with: " + " ".join(expand(c.deploy_command, True, sha))
                  + (" (CI gate skipped: --skip-ci)" if skipped else ""))
            preview(found, sha)
            return 0
        log_name = step_deploy(gh, sha, skipped)
        code = step_after(gh, sha, found, log_name)
        if skipped:
            print(f"deployed {sha[:7]} without the CI gate (--skip-ci: {why}); the reason is in {log_name}")
        return code
    except json.JSONDecodeError as e:
        print(f"stopped: gh gave an answer that is not JSON ({e}): nothing was deployed; try again")
        return 1
    except (Stop, SystemExit) as e:
        print(f"stopped: {e}")
        return 1
    finally:
        if loaded:
            print("the deploy key " + ("was removed from the SSH agent" if keyload.remove(c.deploy_key)
                                       else "could not be removed from the SSH agent (it expires on its own): ssh-add -d " + c.deploy_key))


def add_parsers(sub):
    p = sub.add_parser("deploy", help="deploy production: CI green, no issue says do not deploy, checks, dry run, deploy, log, prod tag, comment the issues, record a GitHub Deployment")
    p.add_argument("--dry-run", action="store_true", help="steps 1 to 3 only (and what step 4 would wait for), then print the deploy command (the key shown as <key>)")
    p.add_argument("--skip-ci", metavar="WHY", help="skip step 1, the CI gate, for this reason (printed and written into the deploy log); "
                   "the owner's, never an auto run's")
    p.set_defaults(run=run)
