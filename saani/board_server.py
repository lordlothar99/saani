"""Saani at a glance: a local status page and the map (docs/SAANI.md). Standard library only; read-only (it starts, stops and writes
nothing); pure functions first (tests/test_board_server.py).

  saani ui                     serve http://127.0.0.1:<port>/ (this PC only), refreshed every 5 s: / is the isometric map (/map, and the old /board, open it too), /kanban the kanban page
  saani ui --open              the same, and open the map in the browser
  saani ui --json              print the state once and exit
  saani ui --profile [json]    print the profile of each place (saani/profile.py) and this project's order of trust, and exit
  saani map / board ...        the same as saani ui (aliases)

The status page answers four questions, in plain words:
1. What waits for me, what is being done, what is ready to ship? One card per issue, in the column of the place the one resolver gives it
   (column_for, saani/profile.py): the resolver weighs the issue's state, worktree, labels, GitHub status, git (commits `refs #n` on
   the integration branch, not yet on production), the release pull request and the deploy, the order of trust deciding when they
   disagree (`[pipeline]`; default: status, then git, then labels). The columns: Waiting for you (your answer or your action), Ready
   (open, nothing blocks it, nobody on it yet), Building (a worktree with work in it), Testing (tests running in its worktree, or the
   final check of `saani land`), Ready to land, Merged on the integration branch, To deploy (an open issue on production with nothing to
   deploy too: the hygiene strip flags it), Live checks
   (the open "Live checks ..." issue of a milestone whose release is merged), Deployed (closed in the last LIVE_DAYS days, folded). Each
   card carries its place and whether it is sure or probable. Issues labelled idea stay off. Each card gives a prompt to paste to Claude Code
   (prompt_for): the owner talks to one agent, Claude Code, which starts the workers.
2. Who works on what? The Claude Code sessions of the project's folders active in the last hours, from the metadata of the session files in
   ~/.claude/projects/ (folder, branch, last activity, model, and the issue numbers of the worktree folders its lines name; only those
   numbers are kept, never message or command text). A session goes on the card its branch names, else the worktree it runs in, else the
   worktree its commands used last (agent_issue).
3. Which subagents exist and what do they do? The roster: the subagents defined in .claude/agents/*.md, Saani's planned roles, and the
   built-in ones Claude Code offers, with the runs seen in the last hours (from the subagents' .meta.json).
4. How busy is this PC? CPU, memory, disk and the heaviest programs (Windows CIM through PowerShell; the disk from Python), as a curve.
Below: the test runs, the landings and where CI would run. The issues come from gh, cached a minute.

/map serves map.html (the isometric map), written without <html>/<head>/<body> because it is also published as an artifact whose
host adds them; here the server adds the same skeleton. It reads /api/state and falls back to /mock-state.json (a synthetic sample).
"""
import collections
import concurrent.futures
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config, core, doctor, glance, native, profile, progress, queue
from . import status as issue_status

HERE = pathlib.Path(__file__).resolve().parent
SAANI_PY = HERE.parent / "saani.py"
PAGE_FILE = HERE / "status.html"
MAP_FILE = HERE / "map.html"
FAVICON_FILE = HERE / "favicon.svg"
MOCK_FILE = HERE / "samples" / "map-sample.json"
CLAUDE_PROJECTS = pathlib.Path.home() / ".claude" / "projects"
SESSION_HOURS = 6                      # sessions touched in the last hours are listed
ACTIVE_SECONDS = 120                   # a file written in the last two minutes: working
IDLE_SECONDS = 30 * 60                 # under thirty minutes: idle; older: asleep
TEST_LIVE_SECONDS = 120                # a test output written in the last two minutes: tests running
TAIL_BYTES = 256 * 1024
LIVE_DAYS = profile.LIVE_DAYS          # the Citadel shows the issues closed in the last days
COLUMNS = [
    ("you", "Waiting for you", "Your answer or your action. Copy the card's prompt and paste it to Claude Code."),
    ("ready", "Ready", "Open, nothing blocks it, nobody on it yet: ready to build. Claude Code can start it. Command: /saani:start <issue>."),
    ("building", "Building", "An agent works on it in its own folder (a worktree). Command: /saani:land when it is committed."),
    ("testing", "Testing", "Tests run in its folder, or the last check before it lands. Command: /saani:test (/saani:progress for a slow run)."),
    ("tested", "Ready to land", "Committed, clean, and its landing tests are green for this very commit: it only waits to land. A new commit sends "
                                "it back to Building. Command: /saani:land."),
    ("dev", "Merged", "Done and merged into the integration branch: goes to production with the next pull request. Command: /saani:ci pr."),
    ("main", "To deploy", "Merged into production: ready to deploy. Goes live with the next deploy. Command: /saani:ci merged <pr>."),
    ("checks", "Live checks", "The checklist of the live system (an open issue titled \"Live checks ...\") of a milestone whose release is merged: every other issue of "
                              "it is closed or on production, and none waits for the deploy. It stays until you close it."),
    ("live", "Deployed", f"Last {LIVE_DAYS} days: deployed and closed. Folded by default."),
]
WORKTREE_IN_TEXT = re.compile(r"[\\/]([^\\/\s\"']+-wt)[\\/]+(\d+)-")
# Saani's roles, until .claude/agents/ (or the plugin) defines them.
PLANNED_ROLES = [
    ("Coder", "Sonnet or Opus", "writes the change for one issue in its own worktree"),
    ("Tester", "Haiku", "runs the tests and says what a failure means"),
    ("Reviewer", "Opus", "reviews the diff with fresh eyes, never the coder's reasoning"),
    ("Planner", "Sonnet", "writes the issue as a target state in GitHub, in the project's own template: body, Type, sub-issues, questions"),
    ("Designer", "Sonnet", "keeps the UI and its Design artifact in step"),
    ("Researcher", "Sonnet", "reads docs and code, brings back the answer"),
    ("Sentinel", "Sonnet", "server diagnostics with a read-only key"),
    ("Deployer", "Sonnet", "deploys production after the owner's tap"),
]
BUILTIN = {
    "Explore": "searches many files and folders, read-only, brings back where things are",
    "general-purpose": "research and multi-step tasks",
    "Plan": "designs an implementation plan, read-only",
    "web-fetch": "reads a web page and answers a question about it",
    "claude-code-guide": "answers questions about Claude Code itself",
    "statusline-setup": "sets up Claude Code's status line",
    "fork": "a copy of the main Claude Code session for a side task",
}
FRIENDLY = {"python": "Python · tests, scripts, this page", "chrome": "Chromium · browser tests", "headless_shell": "Chromium · browser tests",
            "node": "Node · Claude Code", "claude": "Claude Code", "code": "VS Code", "msmpeng": "Windows Defender",
            "docker desktop": "Docker", "vmmem": "WSL / Docker VM", "vmmemwsl": "WSL / Docker VM", "msedge": "Edge", "firefox": "Firefox"}
HISTORY_POINTS = 120                   # the resource curve: 120 samples, about ten minutes
SAMPLE_SECONDS = 5
PS_SAMPLE = ("$o=Get-CimInstance Win32_OperatingSystem;"
             "$c=(Get-CimInstance Win32_Processor|Measure-Object LoadPercentage -Average).Average;"
             "$p=Get-Process|Group-Object ProcessName|ForEach-Object{[pscustomobject]@{n=$_.Name;c=$_.Count;"
             "m=[math]::Round(($_.Group|Measure-Object WorkingSet64 -Sum).Sum/1MB)}}|Sort-Object m -Descending|Select-Object -First 8;"
             "@{cpu=$c;free=$o.FreePhysicalMemory;total=$o.TotalVisibleMemorySize;procs=@($p)}|ConvertTo-Json -Compress -Depth 3")
SKELETON = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<link rel="icon" type="image/svg+xml" href="/favicon.svg"></head><body>')
_cache = {}
STATUSES_SECONDS, FAILED_SECONDS = 300, 60      # how long `saani ui` keeps the repo's statuses, and a failed read of them
_statuses_seen = {}              # repo -> when the server last read the statuses (issue_status._cache is per process, so it never expires alone)
_statuses_failed = {}            # repo -> (when, error) of the last failed read
_heads_cache = {}              # (repo, "refs", git range) -> (branch heads, issue numbers): the git signal, recomputed when a head moves
_lock = threading.Lock()
_resources = {"now": None, "history": collections.deque(maxlen=HISTORY_POINTS)}


def cfg():
    return config.current()


# ---------------------------------------------------------------- the projects the one map can show (a list in the user's home)

_project_lock = threading.RLock()        # the settings are process-wide: one request at a time works inside one project
_loaded = {}                             # project folder -> its settings
_home = None                             # the project `saani ui` was started in: shown until the selector says otherwise


def registry_path():
    return pathlib.Path(os.environ.get("SAANI_HOME") or pathlib.Path.home() / ".saani") / "projects.toml"


def read_registry():
    try:
        rows = tomllib.loads(registry_path().read_text(encoding="utf-8")).get("projects")
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, str)] if isinstance(rows, list) else []


def write_registry(folders):
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# The projects the Saani map offers in its selector (saani projects add / remove)", "projects = ["]
    lines += [f" {json.dumps(f)}," for f in folders]
    path.write_text("\n".join(lines + ["]", ""]), encoding="utf-8")


def register(folder):
    """Add a project's main checkout to the list (once)."""
    folder = str(pathlib.Path(folder))
    rows = read_registry()
    if folder not in rows:
        write_registry(rows + [folder])
    return folder


def load_project(folder):
    """The settings of a registered folder, or None when it is gone or has no saani.toml any more."""
    if folder not in _loaded:
        try:
            _loaded[folder] = config.load(folder)
        except (SystemExit, OSError):
            return None
    return _loaded[folder]


def projects():
    """[(settings)] of the registered projects that still load, the home project first; the same repo only once."""
    found = {}
    for folder in ([str(_home.root)] if _home else []) + read_registry():
        c = load_project(folder)
        if c and c.repo not in found:
            found[c.repo] = c
    return list(found.values())


def slug(repo):
    """owner/name as one word for an address: acme-webshop."""
    return repo.replace("/", "-")


def find_project(key):
    """The listed project whose owner/name or slug is `key`."""
    return next((c for c in projects() if key in (c.repo, slug(c.repo))), None)


def in_project(repo, fn):
    """fn() with the settings of the project `repo` (owner/name or its slug; empty: the home project), or None when no such project is listed."""
    with _project_lock:
        target = find_project(repo) if repo else (_home or config.current())
        if target is None:
            return None
        previous = config.current()
        config.use(target)
        try:
            return fn()
        finally:
            config.use(previous)


def needs():
    """{label: need} for the labels that mean the owner is waited for."""
    lab = cfg().labels
    return {lab.get("answer", "help wanted"): "answer", lab.get("act", "owner-action"): "act"}


# ---------------------------------------------------------------- pure functions

def activity(age_seconds, turn_open=None):
    """working only while a turn is open (the chat is thinking or running a tool); once it has answered, idle then asleep by age. Files
    that do not say (turn_open None) fall back on their age: a chat waiting for the owner never shows as working."""
    if turn_open is None:
        if age_seconds < ACTIVE_SECONDS:
            return "working"
    elif turn_open and age_seconds < IDLE_SECONDS:
        return "working"
    return "idle" if age_seconds < IDLE_SECONDS else "asleep"


def session_meta(lines, wt_name=None):
    """From a session file's last lines (JSON), only: the folder, the branch, the last timestamp, the model, and the issue numbers of the
    worktrees its lines name (the last one is its focus). Message and command text are never kept."""
    cwd = branch = last = model = None
    focus = turn_open = None
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        cwd = row.get("cwd") or cwd
        branch = row.get("gitBranch") or branch
        last = row.get("timestamp") or last
        model = row.get("requestedModel") or model
        if row.get("type") in ("assistant", "user"):
            found = [n for name, n in WORKTREE_IN_TEXT.findall(raw) if wt_name is None or name == wt_name]
            if found:
                focus = int(found[-1])
            turn_open = turn_is_open(row)
    return {"cwd": cwd, "branch": branch, "last": last, "model": model, "focus": focus, "turn_open": turn_open}


def turn_is_open(row):
    """After this message, is the chat still on its turn? An answer that ended (stop_reason end_turn) or an interruption closes it; a tool
    call, a tool result or a new prompt keeps it open."""
    message = row.get("message") or {}
    if row.get("type") == "assistant":
        return message.get("stop_reason") not in ("end_turn", "stop_sequence", "max_tokens", "refusal")
    content = message.get("content")
    text = content if isinstance(content, str) else " ".join(c.get("text", "") for c in content or [] if isinstance(c, dict))
    return not text.startswith("[Request interrupted")


def subagent_row(meta, age_seconds):
    """A subagent's line from its .meta.json: type, short description, model, and whether it still runs."""
    finished = bool(meta.get("finished"))
    return {"type": meta.get("agentType") or "?", "description": (meta.get("description") or "")[:120],
            "model": meta.get("model") or "", "state": "done" if finished else activity(age_seconds)}


def worktree_row(path, branch, ahead, dirty, last_subject, last_time):
    m = cfg().worker_branch.match(branch or "")
    return {"path": str(path), "folder": pathlib.Path(str(path)).name, "branch": branch, "issue": int(m.group(2)) if m else None,
            "ahead": ahead, "dirty": dirty, "last": last_subject, "when": last_time}


def tier1_row(checkout, row):
    """A line of build/tier1-runs.json (written by a project's tier 1 runner, if it keeps one): when, the estimate, the real time,
    green or red."""
    parts = row.get("parts") or []
    return {"checkout": checkout, "time": row.get("date"), "estimate": row.get("estimate"), "seconds": row.get("wall"),
            "result": "passed" if parts and all(p.get("code") == 0 for p in parts) else ("failed" if parts else "")}


def agent_issue(session, worktrees):
    """The issue a session works on: its branch's number, else the worktree it runs in, else the worktree its commands used last."""
    m = cfg().worker_branch.match(session.get("branch") or "")
    if m:
        return int(m.group(2))
    cwd = (session.get("folder") or "").replace("\\", "/").lower().rstrip("/")
    for w in worktrees:
        if w.get("issue") and cwd and cwd == w["path"].replace("\\", "/").lower().rstrip("/"):
            return w["issue"]
    return session.get("focus")


def need_of(labels):
    """What an issue waits for from the owner: 'answer', 'act', or None."""
    for label, need in needs().items():
        if label in (labels or []):
            return need
    return None


not_planned = profile.not_planned          # closed as not planned or as a duplicate (its state reason, or its GitHub status category)


def is_live_checks(issue):
    """True for an issue titled "Live checks ..." (any case) that has a milestone: the checklist of the live system (as `milestones` reads it)."""
    return bool(issue.get("milestone")) and (issue.get("title") or "").lower().startswith("live checks")


def released_milestones(issues):
    """The milestones whose release is merged, from the issues the board holds (every open one, the recently closed ones and, with a
    `[deploy] command`, the closed ones still on in-main) and `issues()`'s `settled` (every closed issue, whenever it closed, of a milestone
    with an open "Live checks" issue): no other issue of the milestone is open without the in-main label, and, with a deploy command, none
    is closed and still waiting for the deploy (in-main, not closed as not planned). The "Live checks" issues themselves do not count, and a
    milestone with no other issue is not released. An open `idea` issue of the milestone holds the release back like any open issue."""
    in_main = cfg().labels.get("in_main", "in-main")
    seen, held = set(), set()
    for i in issues:
        m = i.get("milestone")
        if not m or is_live_checks(i):
            continue
        seen.add(m)
        labelled = in_main in (i.get("labels") or [])
        if i.get("state", "OPEN") == "OPEN":
            if not labelled:
                held.add(m)
        elif labelled and cfg().deploy_command and not not_planned(i):
            held.add(m)
    return seen - held


def git_signal(n, issue, landed, on_main):
    """"integration", "production", "none" or None (not read) for issue `n`. Unread (None) when either branch's refs are unread: never
    "none" on a guess. An in-main issue that no commit names is unread too, not "none": a release merged by hand with a squash commit
    would not name its issues (`saani merge` makes a merge commit, which keeps them)."""
    if landed is None:
        return None
    if n in landed:
        return "integration"
    if on_main is None:
        return None
    if n in on_main:
        return "production"
    return None if cfg().labels.get("in_main", "in-main") in (issue.get("labels") or []) else "none"


def place_of(issue, worktree=None, testing=(), checks=(), carried=(), landed=(), session=False, statuses_on=None, on_main=None):
    """(signals, Result) of an issue: its place from the one resolver (saani/profile.py), with what the board has read. `checks`: the
    milestones whose release is merged (`released_milestones`, #120); `carried`: the issues the release pull request names; `landed`: the
    issues commits `refs #n` name between production and the integration branch (`landed_refs`); `on_main`: the issues commits on
    production name (`main_refs`; None: not read, so the git signal is only "integration" or not read); `session`: a Claude session works
    on it; `statuses_on`: the repo has GitHub statuses (None: the issue's own status says). The Result is None for an idea with no worktree.
    The git signal: integration (a commit waits on the integration branch), else production (all its commits are there), else none."""
    n = issue["number"]
    git = git_signal(n, issue, landed, on_main)
    signals = profile.read(issue, worktree=worktree, testing=n in testing, session=session,
                           checks=issue.get("state", "OPEN") == "OPEN" and is_live_checks(issue) and issue.get("milestone") in checks,
                           carried=n in carried, git=git, statuses_on=statuses_on)
    return signals, profile.resolve(signals)


def column_for(issue, worktree=None, testing=(), checks=(), **more):
    """The status page column of an issue (see the module's docstring), or None when it stays off the map: the column of its place
    (profile.column_of). A closed issue still labelled in-main is To deploy only with a `[deploy] command` (#115): its profile says so."""
    signals, result = place_of(issue, worktree, testing, checks, **more)
    return profile.column_of(result, signals)


def prompt_for(number, column, need=None):
    """The sentence the owner pastes to Claude Code for a card, or None when the card needs nothing from them."""
    if column == "you":
        return (f"#{number} waits for my answer: give me the context, the options and your recommendation, one question at a time."
                if need == "answer" else f"#{number} waits for me to act: tell me exactly what to do, step by step, with ready-to-paste commands.")
    return {"ready": f"Start #{number}: saani start, implement it, test it and land it.",
            "building": f"Where is #{number}? What is done, what is left, and is anything blocked?",
            "testing": f"How are the tests of #{number} going?",
            "tested": f"Land #{number}: its landing tests are green, run saani land from its worktree."}.get(column)


def column_prompt(column, numbers, pr=None):
    """One prompt for a whole column when its action covers every card at once: one pull request takes all of the integration branch to
    production, one deploy takes all of production live. Merged follows the open pull request when there is one."""
    if not numbers:
        return None
    c = cfg()
    carries = ", ".join(f"#{n}" for n in sorted(numbers))
    if column == "dev" and pr and pr.get("number"):
        n, ci = pr["number"], (pr.get("ci") or {}).get("state")
        return {"green": f"Pull request #{n} is green: tell me what to check before I merge it (it carries {carries}).",
                "red": f"Pull request #{n} is red: find why, fix it, run its CI again and tell me when it is green.",
                "running": f"How is the CI of pull request #{n} going? Tell me when it is green or red, and why if red."}.get(
            ci, f"Run the CI of pull request #{n} (saani ci pr) and tell me when it is green (it carries {carries}).")
    return {"dev": f"Prepare the {c.integration} into {c.production} pull request (it carries {carries}): milestone, CI until green, then "
                   f"tell me what to check before I merge it.",
            "main": f"Give me the deploy command for what is on {c.production} (it carries {carries}): read those issues for deploy "
                    f"warnings first."}.get(column)


def milestone_key(name):
    """Cards sort by milestone, lowest version first, then by issue number; no milestone goes last."""
    parts = re.findall(r"\d+", name or "")
    return (0, tuple(int(x) for x in parts)) if parts else (1, ())


ISSUE_REF = re.compile(r"#(\d+)")
SKIP_COMMIT = re.compile(r"^(Merge |Generated files rebuilt)")


def pr_ci(rollup, head, last_run=None, shas=(), comments=()):
    """The CI of the pull request's latest commit, from GitHub's checks and statuses: none, running, stale, green or red. A release-gate
    comment naming the head commit counts as green. With no check on the latest commit, the last PC run says whether an older commit
    passed, so an old green never shows as the current one."""
    states = []
    for r in rollup or []:
        if r.get("__typename") == "CheckRun" or "conclusion" in r:
            if (r.get("status") or "").upper() != "COMPLETED":
                states.append(("running", r.get("name") or "check", ""))
            else:
                ok = (r.get("conclusion") or "").upper() in ("SUCCESS", "NEUTRAL", "SKIPPED")
                states.append(("green" if ok else "red", r.get("name") or "check", ""))
        else:
            st = (r.get("state") or "").upper()
            states.append(({"SUCCESS": "green", "PENDING": "running", "EXPECTED": "running"}.get(st, "red"), r.get("context") or "status",
                           r.get("description") or ""))
    if head and any(f"release-gate: {head}" in (c.get("body") or "") for c in comments or []):
        states = [s for s in states if s[0] != "running"] + [("green", "release gate", f"passed on {head[:7]}")]
    if states:
        for want in ("red", "running", "green"):
            hit = [x for x in states if x[0] == want]
            if hit:
                return {"state": want, "text": "; ".join(f"{name}: {why}" if why else name for _, name, why in hit)[:200]}
    if last_run and last_run.get("sha") and last_run["sha"] != head:
        shas = list(shas)
        after = len(shas) - 1 - shas.index(last_run["sha"]) if last_run["sha"] in shas else None
        since = f"{after} commit{'' if after == 1 else 's'} came after it" if after else "the branch moved after it"
        return {"state": "stale", "text": f"CI {last_run.get('result', '?')} on {last_run['sha'][:7]}, but {since}; GitHub has no result for "
                                          f"the latest commit {(head or '')[:7]}, so it must run again"}
    return {"state": "none", "text": f"no CI result on the latest commit {(head or '')[:7]}"}


def pr_contents(commits, titles):
    """What a pull request carries: its commits grouped by the issue they refer to (the first #n of the headline), newest issue first,
    with the issue's title when the map knows it. Merges and rebuilt generated files are left out."""
    groups, order = {}, []
    for c in commits or []:
        message = core.commit_message(c)                     # a headline GitHub cut is joined back first (#198)
        head = message.split("\n", 1)[0]
        if SKIP_COMMIT.match(head):
            continue
        m = ISSUE_REF.findall(message)
        key = int(m[0]) if m else None
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append({"sha": (c.get("oid") or "")[:7], "text": head[:140]})
    order.sort(key=lambda k: (k is None, -(k or 0)))
    return [{"issue": k, "title": titles.get(k, ""), "commits": groups[k]} for k in order]


def pr_row(raw, titles, last_run=None):
    """The open integration -> production pull request as the page shows it, or None."""
    if not raw:
        return None
    commits = raw.get("commits") or []
    return {"number": raw["number"], "title": raw.get("title", "")[:160], "url": raw.get("url"), "draft": raw.get("isDraft", False),
            "created": raw.get("createdAt"), "mergeable": raw.get("mergeable"), "files": raw.get("changedFiles", 0),
            "additions": raw.get("additions", 0), "deletions": raw.get("deletions", 0), "commits": len(commits),
            "ci": pr_ci(raw.get("statusCheckRollup"), raw.get("headRefOid"), last_run, [c.get("oid") for c in commits],
                        raw.get("comments")),
            "contents": pr_contents(commits, titles)}


def lifecycle(issue, open_numbers, today=None):
    """What the issue's At a glance table adds to its card: the auto fit (marked as read from the table), whether an open issue or a
    date still blocks it, and whether it is a tracking issue (an epic, the live checks) drawn as an anchor, not a task."""
    g = glance.merge(issue.get("glance"), issue.get("native"))     # the rows and GitHub's own links (saani/native.py, #188)
    out = {"blocked": glance.is_blocked(g, open_numbers, today or datetime.date.today().isoformat()),
           "anchor": bool(re.search(r"\(epic\)|^live checks", issue.get("title", ""), re.I))}
    fit = (g.get("auto") or {}).get("fit")
    if fit:
        out["auto"] = {"fit": fit, "why": g["auto"].get("why", ""), "source": "table"}
    out["blocked_by"] = (g.get("blocked_by") or {}).get("issues", [])
    if (g.get("blocked_by") or {}).get("other"):
        out["blocked_other"] = g["blocked_by"]["other"]          # open blockers in another repository ("owner/name#n"): blocked, whatever is open here
    if (g.get("blocked_by") or {}).get("unreadable"):
        out["blocked_unreadable"] = True                          # GitHub's blockers could not be read: shown blocked, never as none
    return out


def repo_statuses(issues=()):
    """(statuses_on, error): whether the repo has GitHub issue statuses and Saani uses them, the one answer of `status.has_statuses` (rests on
    `status.available` and its per-process cache, as `saani auto pick` and `saani doctor` do): a repo with statuses where no issue carries one
    yet has them on, so an issue with no status is in Backlog, as the pick sees it. No GitHub call per issue. When the statuses cannot be read,
    the map still serves: the answer falls back to whether a listed issue carries a status, and `error` says why (None otherwise).
    `saani ui` lives long, so it keeps the answer for STATUSES_SECONDS only (turning statuses on shows within that, or at once with the
    Refresh button: `forget_statuses`), and a failed read is remembered for FAILED_SECONDS, so the 5 s refresh does not ask GitHub every time."""
    if not issue_status.enabled():
        return False, None
    repo, now = cfg().repo, time.time()
    with _lock:
        failed = _statuses_failed.get(repo)
        if failed and now - failed[0] < FAILED_SECONDS:
            return any(i.get("status") for i in issues), failed[1]
        if now - _statuses_seen.setdefault(repo, now) >= STATUSES_SECONDS:
            issue_status._cache.pop(repo, None)                # the per-process answer of the CLI commands is read again here
            _statuses_seen[repo] = now
    try:
        _statuses_failed.pop(repo, None)
        return issue_status.has_statuses(strict=True), None
    except (Exception, SystemExit) as e:                       # SystemExit (gh) or a malformed answer: the fallback, never a failed state
        error = str(e) or type(e).__name__
        with _lock:
            _statuses_failed[repo] = (time.time(), error)
        return any(i.get("status") for i in issues), error


def forget_statuses():
    """The Refresh button (`?fresh=1`): the repo's statuses and a remembered failure are read again at the next state."""
    repo = cfg().repo
    with _lock:
        _statuses_seen.pop(repo, None)
        _statuses_failed.pop(repo, None)
    issue_status._cache.pop(repo, None)


def queue_for(issue, statuses_on):
    """Where a Ready card waits on the map: `backlog` (the Wayfarers' Tents: filed, not released) or `todo` (the Granary: released, an auto run
    takes it when it is ready). With statuses, by the issue's GitHub status: Todo, and In progress / In review with nobody working on it, are
    `todo`; Backlog, no status, and Done, Not planned or Duplicate on an open issue are `backlog` (`saani auto pick` takes none of those).
    Without statuses, as `saani status sync` would set them: a milestone is `todo`, none is `backlog`. The resolver decides, among these
    two places (saani/profile.py)."""
    signals = {**profile.read(issue, statuses_on=bool(statuses_on)), "idea": False}
    return profile.resolve(signals, among=("todo", "backlog")).place


# ---------------------------------------------------------------- the kanban page: one column per place of the map (#118)

# The owner, 2026-11-27: the kanban shows the map's places, in the map's flow order and with its names (the Hollow never
# holds issues: no column). A card is in the column of its place on the map: the place the resolver gave it (saani/profile.py).
KANBAN_COLUMNS = [
    ("backlog", "Wayfarers' Tents", "Backlog", "Filed, not released: status Backlog or none. `saani auto pick` skips it: set its Type and milestone, then move it to Todo when a run may take it."),
    ("todo", "The Granary", "Todo", "Released: status Todo, nobody on it yet. An auto run takes it when it is ready; a badge says why it would not (Auto no, blocked, needs you)."),
    ("you", "Council Rock", "Waiting for you", "Waits for your answer or your action. Copy the card's prompt and paste it to Claude Code."),
    ("works", "The Workshops", "In progress", "Started or being built: an agent works on it in its own folder (a worktree). Command: /saani:land when it is committed."),
    ("proving", "Proving Ground", "Testing", "Tests run in its folder, or the last check before it lands. Command: /saani:test (/saani:progress for a slow run)."),
    ("yard", "The Loading Yard", "Ready to land", "Committed, clean, and its landing tests are green for this very commit: it only waits to land. A new commit sends it back to the workshops. Command: /saani:land."),
    ("depot", "Caravan Depot", "Integrated", "Merged into the integration branch: goes to production with the next release pull request. Command: /saani:ci pr."),
    ("tower", "The Refinery", "Release PR", "Carried by the open integration -> production pull request. The light is its CI; red goes back to the integration branch."),
    ("pad", "Launch Pad", "To deploy", "Merged into production with something to deploy: goes live with the next deploy. Command: /saani:ci merged <pr>."),
    ("outpost", "The Far Outpost", "Live checks", "The checklist of the live system (an open issue titled \"Live checks ...\") of a milestone whose release is merged: every other issue of it is closed or on production, and none waits for the deploy. Close it when you have checked the live system."),
    ("citadel", "The Citadel", "Done", f"Closed in the last {LIVE_DAYS} days: deployed, closed after merge, or not planned. The done issues of closed milestones are left out, as on the map. Folded by default."),
]
KANBAN_PROMPT_OF = {"depot": "dev", "pad": "main"}                         # place -> the column prompt it uses


def kanban_place(card):
    """The place of a card: the one the resolver gave it in `build_board` (`place`), the same the map draws it at."""
    return card["place"]


def kanban_why(card):
    """[{text, kind}] for a Backlog or Todo card: what `saani auto pick` would say about it (Auto no or partly, blocked, needs the owner,
    no Type), so the owner sees why a released issue is not taken."""
    out = []
    fit = (card.get("auto") or {}).get("fit")
    if fit in ("no", "partly"):
        out.append({"text": f"Auto: {fit}", "kind": "warn"})
    if card.get("blocked"):
        by = ", ".join([f"#{n}" for n in card.get("blocked_by") or []] + list(card.get("blocked_other") or []))
        out.append({"text": f"blocked by {by}" if by else "blockers unreadable" if card.get("blocked_unreadable") else "blocked", "kind": "warn"})
    if card.get("need") or ((card.get("glance") or {}).get("needs_owner") or {}).get("kind") in ("answer", "act"):
        out.append({"text": "needs the owner", "kind": "warn"})
    if not card.get("type"):
        out.append({"text": "no Type", "kind": "warn"})
    return out


def build_kanban(board, landing=None, closed_milestones=(), releases=()):
    """The kanban page's columns, one per place of the map, and `pinned`: every open card that waits for the owner, at any place (it also
    stays in its own column). `landing`: the issue number joining dev now. `closed_milestones`: the Citadel leaves out the done issues of
    those, as the map does. Each card is the board's, plus `section` (the Citadel's not planned and duplicates) and `badges` (testing,
    landing, and for Backlog and Todo the reasons a run would not take it). The Refinery column carries the release pull request (`pr`).
    `releases`: the release record (`releases`, #147); the Done column shows it as its "Released" section, by version (The Archive of the
    map holds no issue, so it has no column)."""
    pr = next((c.get("pr") for c in board if c["id"] == "dev"), None)
    left_out = set(closed_milestones or ())
    cols, pinned = {key: [] for key, _, _, _ in KANBAN_COLUMNS}, {}
    for column in board:
        for card in column["cards"]:
            place = kanban_place(card)
            if place == "citadel" and card.get("milestone") in left_out:
                continue
            badges = kanban_why(card) if place in ("backlog", "todo") else []
            if card.get("problems"):                                      # the card sits at its probable place; the card lists why it is a guess
                badges.insert(0, {"text": "incorrect profile", "kind": "warn", "why": card["problems"]})
            if column["id"] == "testing":
                badges.append({"text": "testing", "kind": "info"})
            if column["id"] == "tested":
                badges.append({"text": "ready to land", "kind": "info"})
            if landing is not None and card["number"] == landing:
                badges.append({"text": "landing", "kind": "info"})
            if place == "backlog" and not card.get("need"):              # not released: the prompt is to get it ready, not to start it
                card = {**card, "prompt": f"Get #{card['number']} ready for a run: set its Type and milestone, rewrite it in the issue template, "
                                          f"say what blocks it, then tell me whether it may move to Todo."}
            apart = place == "citadel" and (issue_status.step_of(card.get("status")) == "closed" or not_planned(card))
            cols[place].append({**card, "section": "notplanned" if apart else None, "badges": badges})
            if card.get("need") and card.get("state", "OPEN") == "OPEN":          # a closed issue with a leftover label waits for nobody
                pinned.setdefault(card["number"], card)
    order = lambda c: (milestone_key(c.get("milestone")), c["number"])
    out = []
    for key, title, stage, hint in KANBAN_COLUMNS:
        cards = sorted(cols[key], key=order)
        numbers = [c["number"] for c in cards]
        apart = sum(1 for c in cards if c["section"] == "notplanned")
        sections = [{"id": "notplanned", "title": "Not planned and duplicates", "hint": "Closed as not planned or as a duplicate.",
                     "count": apart, "pr": None, "prompt": None}] if apart else []
        if key == "citadel" and releases:
            sections.append({"id": "released", "title": "Released", "hint": "The release record (The Archive on the map): each GitHub release, "
                             "newest first, with the issues of its milestone by Type.", "count": len(releases), "pr": None, "prompt": None,
                             "releases": list(releases)})
        prompt = (column_prompt("dev", numbers, pr) if key == "tower"
                  else column_prompt(KANBAN_PROMPT_OF[key], numbers, None) if key in KANBAN_PROMPT_OF else None)
        out.append({"id": key, "title": title, "stage": stage, "hint": hint, "cards": cards, "sections": sections, "prompt": prompt,
                    "pr": pr if key == "tower" else None})
    return {"columns": out, "pinned": sorted(pinned.values(), key=order)}


def build_board(issues, worktrees, testing, sessions, runs, pr=None, settled=(), landed=(), on_main=None, statuses_on=None):
    """Columns of cards: each issue once, with its worktree, its agents, its test runs, what it needs from the owner and the prompt, and
    its place from the resolver (`place`, `confidence`, `agree`, `contradict`: saani/profile.py). `settled`: closed issues that are not
    placed, only counted for the release of their milestone (see `released_milestones`); `landed`: the issues commits `refs #n` name
    between production and the integration branch (the git signal); `on_main`: the issues commits on production name (None: not read);
    `statuses_on`: the repo has statuses (None: `repo_statuses` answers)."""
    by_number = {}
    for i in issues:
        by_number.setdefault(i["number"], i)
    trees = {w["issue"]: w for w in worktrees if w.get("issue")}
    for n, w in trees.items():
        by_number.setdefault(n, {"number": n, "title": w["branch"].split("-", 1)[-1].replace("-", " "), "labels": [], "state": "OPEN"})
    crew = {}
    for s in sessions:
        n = agent_issue(s, worktrees)
        s["issue"] = n
        if n:
            crew.setdefault(n, []).append(s)
    columns = {key: [] for key, _, _ in COLUMNS}
    if statuses_on is None:
        statuses_on = repo_statuses(issues)[0]
    on_dev = {cfg().labels["in_dev"], cfg().labels["in_main"]}      # a blocker that reached dev no longer blocks: its code is there
    open_numbers = {n for n, i in by_number.items() if i.get("state", "OPEN") == "OPEN" and not on_dev & set(i.get("labels") or [])}
    released = released_milestones(list(by_number.values()) + [i for i in settled if i["number"] not in by_number])
    carried = {g["issue"] for g in (pr or {}).get("contents", []) if g.get("issue")}
    for n, issue in by_number.items():
        w = trees.get(n)
        signals, found = place_of(issue, w, testing, released, carried, landed, bool(crew.get(n)), statuses_on, on_main)
        col = profile.column_of(found, signals)
        if not col:
            continue
        need = need_of(issue.get("labels"))
        columns[col].append({**issue, **lifecycle(issue, open_numbers), "worktree": w, "agents": crew.get(n, []), "need": need,
                             **({"queue": queue_for(issue, statuses_on)} if col in ("ready", "you") else {}),
                             "prompt": prompt_for(n, col, need),
                             "runs": [r for r in runs if w and r.get("checkout") == w["folder"]],
                             "place": found.place, "confidence": found.confidence, "agree": list(found.agree),
                             "contradict": list(found.contradict), "problems": doctor.problems(issue, signals, found),
                             "signals": signals})        # what `saani doctor --fix` settles from (saani/history.py)
    order = lambda c: (milestone_key(c.get("milestone")), c["number"])
    return [{"id": key, "title": title, "hint": hint, "cards": sorted(columns[key], key=order),
             "prompt": column_prompt(key, [c["number"] for c in columns[key]], pr),
             "pr": {**pr, "inside": sorted(c["number"] for c in columns[key] if c["place"] == "tower")} if key == "dev" and pr else None}
            for key, title, hint in COLUMNS]


def off_map_problems(issues, statuses_on=None):
    """The entries (as `doctor.scan` reads them) for the issues the map leaves out (an `idea` with no worktree) that still have a problem
    of their profile, such as an `idea` carrying a stage label. `statuses_on`: as for `build_board`."""
    if statuses_on is None:
        statuses_on = repo_statuses(issues)[0]
    out = []
    for issue in issues:
        signals, found = place_of(issue, statuses_on=statuses_on)
        if found is None and (words := doctor.problems(issue, signals, None)):
            out.append(doctor.entry({"number": issue["number"], "title": issue.get("title", ""), "state": issue.get("state", "OPEN"),
                                     "problems": words}))
    return out


def touches_deployed(files, paths):
    """True when one of `files` is under one of the `paths` (prefixes) a served project deploys."""
    return any(f.startswith(tuple(paths)) for f in files)


def closing_issues(numbers):
    """The issues among `numbers` (on production) whose commits touch nothing deployed: nothing waits for a deploy, so one still open was
    left open (the hygiene strip, `hygiene`). Empty without `[deploy] paths`."""
    paths = cfg().deploy_paths
    out = set()
    for n in numbers if paths else ():
        raw = run("git", "log", f"origin/{cfg().production}", "-E", f"--grep=#{n}\b", "--name-only", "--format=", timeout=60)
        files = [f for f in raw.splitlines() if f.strip()]
        if files and not touches_deployed(files, paths):
            out.add(n)
    return out


def testing_issues(worktrees, runs, landing_issue):
    """Issues whose tests run now: the one holding the landing lock, and every worktree with a live test run."""
    live = {r["checkout"] for r in runs if r.get("live")}
    found = {w["issue"] for w in worktrees if w.get("issue") and w["folder"] in live}
    return found | ({landing_issue} if landing_issue else set())


def frontmatter(text):
    """name, description and model from an agent definition's YAML front matter (simple `key: value` lines only)."""
    out = {}
    if text.startswith("---"):
        for line in text.split("---", 2)[1].splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                out[key.strip()] = value.strip().strip("\"'")
    return out


def agent_key(kind):
    """The role an agent type stands for: `saani:coder` (a plugin's agent) and `coder` are both the Coder (#42)."""
    return str(kind).split(":")[-1].lower()


def roster(defined, sessions):
    """Every subagent kind: defined in the repo or the plugin, planned for Saani, or built in; with the runs seen in the sessions listed.
    A plugin's agent (`saani:coder`) is the same row as its role (`coder`, `Coder`): its runs are counted there, not in a row of its own."""
    seen = collections.defaultdict(lambda: {"runs": 0, "running": []})
    for s in sessions:
        for sub in s.get("subagents", []):
            entry = seen[sub["type"]]
            entry["runs"] += 1
            if sub["state"] != "done":
                ref = ISSUE_REF.search(sub["description"] or "")       # the map draws one figure per run, on this issue (#53)
                entry["running"].append({"description": sub["description"], "session": s.get("name"), "state": sub["state"],
                                         "issue": int(ref.group(1)) if ref else None})
    rows = [{"name": d["name"], "kind": "defined", "model": d.get("model", ""), "what": d.get("description", ""),
             "file": d.get("file", f".claude/agents/{d['name']}.md")} for d in defined]
    names = {r["name"].lower() for r in rows}
    rows += [{"name": n, "kind": "planned", "model": m, "what": w, "file": f"planned: .claude/agents/{n.lower()}.md"}
             for n, m, w in PLANNED_ROLES if n.lower() not in names]
    roles = {r["name"].lower() for r in rows}
    rows += [{"name": n, "kind": "built-in", "model": "", "what": w, "file": "built into Claude Code (no file in the repo)"} for n, w in BUILTIN.items()]
    rows += [{"name": n, "kind": "built-in", "model": "", "what": "", "file": "built into Claude Code (no file in the repo)"}
             for n in seen if n.lower() not in names and agent_key(n) not in roles and n not in BUILTIN]
    for r in rows:
        mine = [seen[t] for t in seen if t == r["name"] or (r["kind"] in ("defined", "planned") and agent_key(t) == r["name"].lower())]
        r.update({"runs": sum(m["runs"] for m in mine), "running": [x for m in mine for x in m["running"]]})
    def rank(r):                       # running, defined, used lately, planned, the rest
        return 0 if r["kind"] == "defined" else 1 if r["runs"] else 2 if r["kind"] == "planned" else 3
    return sorted(rows, key=lambda r: (-len(r["running"]), rank(r), -r["runs"], r["name"]))


def parse_resources(raw, disk_total, disk_free, cores):
    """The PowerShell sample (JSON) as CPU %, memory used and total in GB, the disk, and the heaviest programs with friendly names."""
    data = json.loads(raw)
    total = float(data.get("total") or 0) / 1048576
    free = float(data.get("free") or 0) / 1048576
    procs = data.get("procs") or []
    if isinstance(procs, dict):
        procs = [procs]
    top = [{"name": FRIENDLY.get(str(p.get("n", "")).lower(), p.get("n")), "count": p.get("c"), "mb": p.get("m")} for p in procs]
    return {"cpu": round(float(data.get("cpu") or 0)), "cores": cores, "mem_used": round(total - free, 1), "mem_total": round(total, 1),
            "disk_free": round(disk_free / 1e9), "disk_total": round(disk_total / 1e9), "top": top}


def host_allowed(host, port):
    """Only the page's own address: a page elsewhere cannot read it through a rebound name (DNS rebinding)."""
    return host in (f"127.0.0.1:{port}", f"localhost:{port}")


def project_info():
    """What the map needs to know about the project: its name, repo, branches and the folders its prompts name."""
    c = cfg()
    return {"name": c.name, "repo": c.repo, "integration": c.integration, "production": c.production, "folders": c.folders,
            "labels": c.labels}


# ---------------------------------------------------------------- collectors (each one fails alone)

def cached(key, seconds, fn):
    key = (cfg().repo, key)                      # one project's answer is never another's
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < seconds:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def safe(fn, default=None):
    try:
        return fn()
    except Exception as e:                       # one source down never blanks the page
        return {"error": f"{type(e).__name__}: {e}"[:300]} if default is None else default


def run(*args, cwd=None, timeout=60):
    r = subprocess.run(list(args), cwd=cwd or cfg().root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.stdout.strip() if r.returncode == 0 else ""


def saani_version(code=None, runner=None):
    """Which Saani serves the map (the help's last line): its release tag when its code sits on one, else its short commit; the package
    version when its folder is not a git checkout (an installed copy). {"label": ..., "kind": "tag" | "commit" | "version"}."""
    code = code or HERE.parent
    runner = runner or (lambda *a: run(*a, cwd=code, timeout=10))
    if (code / ".git").exists():
        tag = runner("git", "describe", "--tags", "--exact-match", "HEAD")
        if tag:
            return {"label": tag, "kind": "tag"}
        sha = runner("git", "rev-parse", "--short", "HEAD")
        if sha:
            return {"label": sha, "kind": "commit"}
    from . import __version__
    return {"label": "v" + __version__, "kind": "version"}


def landing_green(path, now=None):
    """True when the worktree at `path` is clean and the test queue holds a green landing-tests result for its tree (saani/queue.py), so
    `saani land` would reuse it: the work is tested and only waits to land. No landing tests set, a dirty checkout, no result or anything
    unclear: False. A new commit changes the tree, so the answer follows the worktree by itself."""
    c = cfg()
    if not c.landing:
        return False
    status = run("git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", cwd=path)
    tree = run("git", "rev-parse", "HEAD^{tree}", cwd=path)
    common = run("git", "rev-parse", "--git-common-dir", cwd=path)
    if status or not tree or not common:
        return False
    folder = pathlib.Path(common)
    folder = (folder if folder.is_absolute() else pathlib.Path(path) / folder) / queue.QUEUE_DIR
    return queue.find_green(folder, tree, c.command("landing"), "landing", now) is not None


def tasks():
    rows = []
    for path, branch in core.worktrees():
        if not core.in_wt_dir(path):
            continue
        ahead = run("git", "rev-list", "--count", f"origin/{cfg().integration}..HEAD", cwd=path) or "0"
        dirty = len([x for x in run("git", "--no-optional-locks", "status", "--porcelain", cwd=path).splitlines() if x.strip()])
        last = run("git", "log", "-1", "--format=%s%x1f%cr", cwd=path).split("\x1f")
        row = worktree_row(path, branch, int(ahead), dirty, last[0][:100], last[1] if len(last) > 1 else "")
        row["green"] = bool(int(ahead) and not dirty and safe(lambda: landing_green(path), default=False) is True)
        rows.append(row)
    return rows


def landing():
    held = core.read_lock(core.lock_path())
    if held:
        held = {**held, "dead": core.lock_holder_dead(held)}
    log = core.main_checkout() / "build" / core.LANDINGS
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()] if log.is_file() else []
    return {"lock": held, "summary": core.landing_summary(rows),
            "recent": [{k: r.get(k) for k in ("time", "branch", "result", "conflicts", "auto_resolved", "seconds", "head", "why",
                                              "push_retries")} for r in rows[-8:][::-1]]}


def tail_lines(path, size=TAIL_BYTES):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.seek(max(0, end - size))
        data = f.read().decode("utf-8", errors="replace")
    lines = data.splitlines()
    return lines[1:] if end > size else lines


def agents(now=None):
    now = now or time.time()
    out = []
    if not CLAUDE_PROJECTS.is_dir():
        return out
    match = (cfg().session_match or cfg().name).lower()
    wt_name = cfg().wt_dir.name
    for project in CLAUDE_PROJECTS.iterdir():
        if not project.is_dir() or match not in project.name.lower():
            continue
        for f in project.glob("*.jsonl"):
            age = now - f.stat().st_mtime
            if age > SESSION_HOURS * 3600:
                continue
            meta = session_meta(tail_lines(f), wt_name)
            subs = []
            folder = project / f.stem / "subagents"
            if folder.is_dir():
                for m in sorted(folder.glob("*.meta.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:12]:
                    log = m.with_name(m.name.removesuffix(".meta.json") + ".jsonl")
                    sub_age = now - (log.stat().st_mtime if log.exists() else m.stat().st_mtime)
                    try:
                        subs.append(subagent_row(json.loads(m.read_text(encoding="utf-8")), sub_age))
                    except ValueError:
                        continue
            name = pathlib.Path((meta["cwd"] or "?").replace("\\", "/")).name
            out.append({"session": f.stem[:6], "name": name, "folder": meta["cwd"], "branch": meta["branch"], "model": meta["model"],
                        "focus": meta["focus"], "state": activity(age, meta["turn_open"]), "age_min": round(age / 60), "subagents": subs})
    return sorted(out, key=lambda s: s["age_min"])


def defined_agents(plugin_folder=None):
    """The agents the project defines (.claude/agents/*.md) and the ones the Saani plugin brings (agents/*.md beside this code), the project's
    first: a project agent of the same name wins."""
    rows = []
    for folder, base in ((cfg().root / ".claude" / "agents", cfg().root), (plugin_folder or HERE.parent / "agents", None)):
        for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            meta = frontmatter(f.read_text(encoding="utf-8"))
            name = meta.get("name") or f.stem
            if name.lower() in {r["name"].lower() for r in rows}:
                continue
            rows.append({"name": name, "description": meta.get("description", "")[:160], "model": meta.get("model", ""),
                         "file": f.relative_to(base).as_posix() if base else f"the saani plugin: agents/{f.name}"})
    return rows


def tests():
    runs, tier1 = [], []
    now = time.time()
    for root, _ in core.worktrees():
        build = root / "build"
        if not build.is_dir():
            continue
        for meta in build.glob("*.meta.json"):
            out = meta.with_name(meta.name.removesuffix(".meta.json"))
            if out.exists() and now - out.stat().st_mtime < 3600:
                line = safe(lambda: progress.line(out), default="")
                line = line if isinstance(line, str) else ""
                runs.append({"checkout": root.name, "file": out.name, "line": line, "age_min": round((now - out.stat().st_mtime) / 60),
                             "live": now - out.stat().st_mtime < TEST_LIVE_SECONDS and "100%" not in line})
        t1 = build / "tier1-runs.json"
        if t1.is_file():
            try:
                for row in json.loads(t1.read_text(encoding="utf-8"))[-3:]:
                    tier1.append(tier1_row(root.name, row))
            except ValueError:
                pass
    return {"runs": runs, "tier1": sorted(tier1, key=lambda r: str(r.get("time")), reverse=True)[:6]}


def issue_types(state, since=None):
    """({issue number: its GitHub issue Type (Bug, Task, Feature...)}, {issue number: its GitHub status {name, category}}, {issue number:
    GitHub's own parent and open blockers {blocked_by, other (open blockers in another repository, "owner/name#n"), unreadable (the blockers
    call failed, `run` gave "", or the answer was odd: the issue is held, never free), parent}}) of the open or the closed issues. `gh issue list --json` has none of these
    fields (#38, saani/status.py; the parent and blockers need gh 2.94, #188), so all are read from one REST listing; an issue without
    them, or a refused call, is simply not in the dicts. The native links are read for the open issues only: one more call per issue with a
    native blocker."""
    repo = cfg().repo
    url = f"repos/{repo}/issues?state={state}&per_page=100" + (f"&since={since}T00:00:00Z" if since else "")
    rows = run("gh", "api", *(["--paginate"] if state == "open" else []), url, "--jq", native.LISTING_JQ, timeout=60)
    types, statuses, links = native.parse_listing(rows, repo)
    if state != "open":
        links = {}
    return types, statuses, native.read_native(links, repo, lambda *a: run("gh", *a, timeout=60))


def gh_issues(*filters):
    rows = run("gh", "issue", "list", "--repo", cfg().repo, *filters, "--json", "number,title,labels,milestone,state,stateReason,updatedAt,body", timeout=60)
    state = filters[filters.index("--state") + 1] if "--state" in filters else "open"
    since = next(iter(re.findall(r"closed:>=(\d{4}-\d{2}-\d{2})", " ".join(filters))), None)
    types, statuses, links = issue_types(state, since)
    return [{"number": r["number"], "title": r["title"][:120], "state": r.get("state", "OPEN"), "state_reason": r.get("stateReason"),
             "type": types.get(r["number"]),
             "status": statuses.get(r["number"]), "native": links.get(r["number"]),
             "labels": [x["name"] for x in r.get("labels", [])], "milestone": (r.get("milestone") or {}).get("title"),
             "glance": glance.parse(r.get("body"))}                  # the body itself stays here: the panel asks for it on demand
            for r in json.loads(rows or "[]")]


def issues():
    since = (datetime.date.today() - datetime.timedelta(days=LIVE_DAYS)).isoformat()
    queries = {"open": ("--state", "open", "--limit", "300"),
               "closed": ("--state", "closed", "--search", f"closed:>={since}", "--limit", "40"),
               # closed by the merge, not deployed yet: still in-main, however long ago (To deploy does not expire after LIVE_DAYS)
               "waiting": ("--state", "closed", "--label", cfg().labels["in_main"], "--limit", "100")}
    if not cfg().deploy_command:                                   # no deploy: a closed in-main issue is not To deploy (column_for), no need to fetch them
        queries.pop("waiting")
    with concurrent.futures.ThreadPoolExecutor(len(queries)) as pool:
        got = dict(zip(queries, pool.map(lambda q: gh_issues(*q), queries.values())))
    got["closed"] += [i for i in got.pop("waiting", []) if i["number"] not in {x["number"] for x in got["closed"]}]
    # The closed issues of a milestone with an open "Live checks" issue, however long ago they closed: they are not placed on the board
    # (a closed issue older than LIVE_DAYS is not shown), they only tell `released_milestones` that the milestone has other issues, all done (#120).
    # One call per such milestone (a few at most), each capped at 100 issues.
    seen = {x["number"] for x in got["open"] + got["closed"]}
    with_checks = sorted({i["milestone"] for i in got["open"] if is_live_checks(i)})
    settled = []
    for m in with_checks:
        settled += [i for i in gh_issues("--state", "closed", "--milestone", m, "--limit", "100") if i["number"] not in seen]
    # Both pages place every open issue (an `idea` stays off, see column_for), assigned to the owner or not, and the recently closed ones.
    return {"board": got["open"] + got["closed"], "open": got["open"], "closed": got["closed"], "settled": settled}


def milestones(rows, open_issues):
    """The milestone strip: per open milestone its open and closed issues, its live-checks issue (an open issue titled "Live checks ..."
    in it) and whether it is ready to release (everything closed, something done). `rows` is GitHub's milestone list."""
    out = []
    for m in rows:
        if m.get("state") != "open":
            continue
        title = m["title"]
        checks = next((i["number"] for i in open_issues if i.get("milestone") == title and is_live_checks(i)), None)
        out.append({"title": title, "open": m["open_issues"], "closed": m["closed_issues"], "checks": checks,
                    "ready": m["open_issues"] == 0 and m["closed_issues"] > 0})
    return sorted(out, key=lambda m: milestone_key(m["title"]))


def closed_milestones(rows):
    """The titles of the closed milestones, from the same list of GitHub's milestones as the strip: the map leaves the done issues of
    these out of its Citadel (a milestone not named here is kept)."""
    return [m["title"] for m in rows if m.get("state") == "closed" and m.get("title")]


def hygiene(open_issues, labels, closing=()):
    """What needs tidying besides an incorrect profile: [{kind, issues}] without the empty ones. no_milestone: open (not an idea) with
    no milestone. open_on_main: open, on production (`in-main`) with nothing to deploy (`closing`, `closing_issues`): the release did not
    close it (no `Closes #n`), nothing is left to do but close it or say what is left (#147). The profile's own contradictions (a closed issue still labelled in-dev, commits on the integration branch and no
    in-dev...) are `problems` (saani/doctor.py)."""
    found = {"no_milestone": [i["number"] for i in open_issues if not i.get("milestone") and labels["idea"] not in i["labels"]],
             "open_on_main": [i["number"] for i in open_issues if i["number"] in set(closing) and labels["in_main"] in i["labels"]]}
    return [{"kind": k, "issues": sorted(v)} for k, v in found.items() if v]


def fetch_branches():
    """`git fetch` of the production and integration branches, quietly, so the git signal (`landed_refs`) is not stale after a merge done
    elsewhere (`saani merge` fetches nothing). Offline or refused: nothing is said, the local refs are read as they are."""
    c = cfg()
    try:
        run("git", "fetch", "-q", "origin", c.production, c.integration, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def branch_heads():
    """The commits the production and the integration branches point at (empty when git cannot say): the key of the git signal's cache."""
    c = cfg()
    return run("git", "rev-parse", f"origin/{c.production}", f"origin/{c.integration}", timeout=15)


def refs_in(rng, empty_is_unread=False):
    """Issue numbers that the commits of a git range name (`refs #n` or `Closes #n`), read by one `git log` and kept while neither branch
    head moves (#131: no new `git log` between two merges, the board's refresh stays as fast). None (unread) when `git rev-parse` cannot
    name both heads (a branch missing on origin: a range may legitimately be empty, so the output says nothing) or the `git log` times out."""
    key = (cfg().repo, "refs", rng)
    try:
        heads = branch_heads()
        if not heads:
            return None
        with _lock:
            hit = _heads_cache.get(key)
        if hit and hit[0] == heads:
            return hit[1]
        raw = run("git", "log", rng, "--format=%B", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    value = {int(n) for n in re.findall(r"(?:refs|closes) #(\d+)", raw, re.I)}
    with _lock:
        _heads_cache[key] = (heads, value)
    return value


def landed_refs():
    """Issue numbers that commits between production and the integration branch name (`refs #n`, `Closes #n`); None when unread."""
    c = cfg()
    return refs_in(f"origin/{c.production}..origin/{c.integration}")


def main_refs():
    """Issue numbers that commits anywhere in the production branch's history name; None when that history cannot be read."""
    return refs_in(f"origin/{cfg().production}")


def issue_detail(body, comments, url):
    """The panel's Context, Acceptance criteria and History from an issue's Markdown and its comments."""
    def section(name):
        m = re.search(r"^##\s*" + name + r"\s*$(.*?)(?=^##\s|\Z)", body or "", re.M | re.S | re.I)
        return m.group(1).strip() if m else ""
    criteria = [{"done": m.group(1).lower() == "x", "text": m.group(2).strip()}
                for m in re.finditer(r"^\s*[-*]\s*\[( |x|X)\]\s*(.+)$", section("Acceptance criteria"), re.M)]
    history = []
    for c in comments or []:
        text = (c.get("body") or "").strip()
        head = re.match(r"^#{1,4}\s*(.+)", text)
        history.append({"when": (c.get("createdAt") or "")[:10], "kind": head.group(1).strip()[:40] if head else "Comment",
                        "text": (text[head.end():].strip() if head else text)[:300]})
    return {"summary": section("Context")[:1500], "criteria": criteria, "history": history, "url": url}


def issue_page(number):
    raw = run("gh", "issue", "view", str(number), "--repo", cfg().repo, "--json", "body,comments,url", timeout=60)
    got = json.loads(raw) if raw else {}
    return issue_detail(got.get("body"), got.get("comments"), got.get("url"))


def milestone_rows():
    return json.loads(run("gh", "api", f"repos/{cfg().repo}/milestones?state=all&per_page=50", timeout=60) or "[]")


# ---------------------------------------------------------------- The Archive: the release record (#147)

RELEASES_LIMIT = 20                     # the newest releases the record lists (one issue listing per release with a milestone)
TYPE_ORDER = ("Feature", "Bug", "Task")  # the Types in this order, then the others by name, then the issues with no Type


def release_milestone(release, rows):
    """The milestone of a release: the one titled as its tag or its name, with or without a leading v (v1.4.0 and 1.4.0 match); None."""
    bare = lambda t: (t or "").strip().lower().removeprefix("v")  # noqa: E731
    want = {bare(release.get("tagName")), bare(release.get("name"))} - {""}
    return next((m for m in rows if bare(m.get("title")) in want), None)


def release_row(release, milestone, items, repo):
    """One release of the record: tag, name, date, its page, its milestone, and the issues of that milestone: closed as completed grouped
    by Type (`types`, TYPE_ORDER first), closed as not planned or a duplicate (`not_planned`), still open (`open`: partly done). The open
    "Live checks ..." issue of the milestone is left out: it is open by design after a release (The Far Outpost), not partly done."""
    groups, apart, still_open = {}, [], []
    for i in sorted(items or [], key=lambda i: i["number"]):
        item = {"number": i["number"], "title": (i.get("title") or "")[:120], "url": i.get("url")}
        if (i.get("state") or "").lower() == "open" and is_live_checks({**i, "milestone": (milestone or {}).get("title") or True}):
            continue
        if (i.get("state") or "").lower() == "open":
            still_open.append(item)
        elif (i.get("state_reason") or "").lower() in ("not_planned", "duplicate"):
            apart.append(item)
        else:
            groups.setdefault(i.get("type") or "", []).append(item)
    rank = lambda t: (t == "", TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER), t)  # noqa: E731
    tag = release.get("tagName") or ""
    return {"tag": tag, "name": release.get("name") or tag, "date": (release.get("publishedAt") or release.get("createdAt") or "")[:10],
            "url": f"https://github.com/{repo}/releases/tag/{urllib.parse.quote(tag)}", "milestone": (milestone or {}).get("title"),
            "types": [{"type": t or "No type", "issues": groups[t]} for t in sorted(groups, key=rank)],
            "not_planned": apart, "open": still_open}


def build_releases(rows, milestone_list, issues_of, repo):
    """The release record, newest first: the published releases (drafts left out) as `release_row`s; `issues_of(milestone number)` lists
    the issues of a release's milestone (a release with no milestone has none)."""
    out = []
    for r in sorted((r for r in rows or [] if not r.get("isDraft")), key=lambda r: r.get("publishedAt") or r.get("createdAt") or "", reverse=True):
        m = release_milestone(r, milestone_list or [])
        out.append(release_row(r, m, issues_of(m["number"]) if m else [], repo))
    return out


def read_or_fail(*args, what):
    """`run`'s output, or OSError when gh gave nothing (it failed, or was refused): the record is then not cached, and read again next time."""
    raw = run(*args, timeout=60)
    if not raw:
        raise OSError(f"GitHub could not be read: {what}")
    return raw


def json_lines(raw):
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def release_list():
    """The newest published releases (drafts left out), at most RELEASES_LIMIT."""
    return json.loads(read_or_fail("gh", "release", "list", "--repo", cfg().repo, "--limit", str(RELEASES_LIMIT), "--exclude-drafts", "--json",
                                   "tagName,name,publishedAt,createdAt,isDraft,isPrerelease", what="the releases"))


def release_milestones():
    """Every milestone of the repo, open and closed ({number, title}), all pages: a release finds its milestone however many there are."""
    return json_lines(read_or_fail("gh", "api", "--paginate", f"repos/{cfg().repo}/milestones?state=all&per_page=100", "--jq",
                                   ".[] | {number, title}", what="the milestones"))


def milestone_issues(number):
    """The issues (not the pull requests) of a milestone, open and closed, with their Type and state reason: every page of one REST listing.
    A milestone with no issue gives none; a refused call raises (`read_or_fail`)."""
    raw = run("gh", "api", "--paginate", f"repos/{cfg().repo}/issues?milestone={number}&state=all&per_page=100", "--jq",
              ".[] | select(.pull_request | not) | {number, title, state, state_reason, type: (.type.name // null), url: .html_url}", timeout=60)
    if not raw and not milestone_exists(number):
        raise OSError(f"GitHub could not be read: the issues of milestone {number}")
    return json_lines(raw)


def milestone_exists(number):
    """True when GitHub answers for the milestone (it then has no issue); False when the call itself failed."""
    return bool(run("gh", "api", f"repos/{cfg().repo}/milestones/{number}", "--jq", ".number", timeout=60))


def releases():
    """The release record (`build_releases`). The release list is cached 5 minutes; the issues of each release are cached with that list
    (an hour at most): a new release, or a release renamed or published again, reads them again. A failed read raises, so nothing wrong
    is cached: the state then shows an empty record until GitHub answers."""
    rows = cached("release_list", 300, release_list)
    key = tuple((r.get("tagName"), r.get("name"), r.get("publishedAt"), r.get("isDraft")) for r in rows)
    return cached(("release_record", key), 3600, lambda: build_releases(rows, release_milestones(), milestone_issues, cfg().repo))


PR_FIELDS = "number,title,url,isDraft,headRefOid,statusCheckRollup,commits,changedFiles,additions,deletions,mergeable,createdAt,comments"


def last_ci_run():
    """The latest pull request CI recorded by `saani ci` in any checkout of the project (build/saani-ci.json)."""
    best = None
    for path, _ in core.worktrees():
        try:
            rows = json.loads((pathlib.Path(path) / "build" / "saani-ci.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in rows if isinstance(rows, list) else []:
            if r.get("pr") and r.get("sha") and (best is None or r.get("date", "") > best.get("date", "")):
                best = r
    return best


def pull_request(titles):
    c = cfg()
    rows = json.loads(run("gh", "pr", "list", "--repo", c.repo, "--base", c.production, "--head", c.integration, "--state", "open",
                          "--json", PR_FIELDS, timeout=60) or "[]")
    if not rows:
        return {"open": None}
    run_ = last_ci_run()
    return {"open": pr_row(rows[0], titles, run_ if run_ and run_.get("pr") == rows[0]["number"] else None)}


def ci():
    return {"text": run(sys.executable, "-I", str(SAANI_PY), "ci", "status", timeout=90) or "saani ci status gave nothing"}


def sample_resources():
    raw = run("powershell", "-NoProfile", "-NonInteractive", "-Command", PS_SAMPLE, timeout=30) if os.name == "nt" else ""
    disk = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\" if os.name == "nt" else "/")
    now = parse_resources(raw or "{}", disk.total, disk.free, os.cpu_count())
    point = {"t": time.strftime("%H:%M:%S"), "cpu": now["cpu"], "mem": round(100 * now["mem_used"] / now["mem_total"]) if now["mem_total"] else 0}
    with _lock:
        _resources["now"] = now
        _resources["history"].append(point)


def sampler():
    while True:
        safe(sample_resources)
        time.sleep(SAMPLE_SECONDS)


def resources():
    with _lock:
        return {"now": _resources["now"], "history": list(_resources["history"])}


def waiting(c):
    """How many open issues of project `c` wait for its owner (the answer or act label): that project's own issue list, cached 60 s."""
    with _project_lock:
        previous = config.current()
        config.use(c)
        try:
            lab = c.labels
            return len([i for i in cached("issues", 60, issues)["open"] if {lab["answer"], lab["act"]} & set(i["labels"])])
        finally:
            config.use(previous)


def read_board(strict=False):
    """The board as the map and the kanban draw it, and what it was read from: {board, off, iss, strips, trees, land, crew, tst, m}. `off`: the
    problems of issues the map leaves out (`off_map_problems`). `strict`: a failure to read the issues stops (`saani doctor`: never an
    empty answer); else it leaves the board empty, as the page does."""
    trees = safe(tasks, default=[])
    land = safe(landing)
    crew = safe(agents, default=[])
    tst = safe(tests, default={"runs": [], "tier1": []})
    iss = (cached("issues", 60, issues) if strict else
           safe(lambda: cached("issues", 60, issues), default={"board": [], "open": [], "closed": []}))
    lock = (land or {}).get("lock") if isinstance(land, dict) else None
    m = cfg().worker_branch.match((lock or {}).get("branch") or "")
    testing = testing_issues(trees, tst["runs"], int(m.group(2)) if m else None)
    titles = {i["number"]: i["title"] for i in iss.get("open", []) + iss.get("closed", [])}
    pr = safe(lambda: cached("pr", 30, lambda: pull_request(titles)), default={"open": None})
    def strips_of():
        rows = milestone_rows()                                              # one fetch for the strip and the closed ones
        fetch_branches()                                                     # cached with the strips: once every 120 s at most
        landed = landed_refs()                                               # the hygiene strip and the git signal of each place
        on_main = main_refs()                                                # the rest of the git signal: on production (None: unread)
        return {"milestones": milestones(rows, iss.get("open", [])), "closed_milestones": closed_milestones(rows),
                "landed": None if landed is None else sorted(landed), "on_main": None if on_main is None else sorted(on_main)}
    strips = safe(lambda: cached("strips", 120, strips_of), default={"milestones": [], "closed_milestones": [], "landed": []})
    in_main = [i["number"] for i in iss.get("open", []) if cfg().labels["in_main"] in i["labels"]]
    closing = safe(lambda: cached("closing", 300, lambda: closing_issues(in_main)), default=set())
    closing = closing if isinstance(closing, set) else set()
    strips = {**strips, "hygiene": hygiene(iss.get("open", []), cfg().labels, closing)}
    statuses_on, statuses_error = repo_statuses(iss.get("board", []))        # once for the board, the problems and the profile
    board = build_board(iss.get("board", []), trees, testing, crew, tst["runs"], (pr or {}).get("open"), iss.get("settled", []),
                        None if strips.get("landed") is None else set(strips["landed"]), None if strips.get("on_main") is None else set(strips["on_main"]),
                        statuses_on)
    return {"board": board, "off": off_map_problems(iss.get("board", []), statuses_on), "iss": iss, "strips": strips, "trees": trees, "land": land,
            "crew": crew, "tst": tst, "m": m, "statuses": {"on": bool(statuses_on), "error": statuses_error}}


def state():
    got = read_board()
    board, off, iss, strips, land, crew, tst, m, statuses = (got[k] for k in ("board", "off", "iss", "strips", "land", "crew", "tst", "m", "statuses"))
    problems = doctor.scan(board, off)
    record = safe(releases, default=[])
    record = record if isinstance(record, list) else []
    return {"time": datetime.datetime.now().strftime("%H:%M:%S"), "project": safe(project_info, default={}),
            "profile": safe(lambda: profile.describe(cfg(), statuses["on"]), default=None),
            "statuses": statuses,
            "projects": [{"repo": c.repo, "name": c.name, "slug": slug(c.repo), "waiting": safe(lambda c=c: waiting(c), default=0)}
                         for c in projects()],
            "milestones": strips.get("milestones", []), "closed_milestones": strips.get("closed_milestones", []),
            "hygiene": strips.get("hygiene", []), "problems": problems, "releases": record,
            "board": board, "kanban": safe(lambda: build_kanban(board, int(m.group(2)) if m else None, strips.get("closed_milestones", []), record),
                                           default=False),
            "crew": crew, "roster": safe(lambda: roster(defined_agents(), crew), default=[]), "resources": resources(),
            "landing": land, "tests": tst, "phases": [], "ci": safe(lambda: cached("ci", 600, ci)),
            "saani": safe(lambda: cached("saani", 300, saani_version), default={})}


# ---------------------------------------------------------------- the pages

def page():
    """The status page, read at every request, so a change to its look shows at the next refresh without a restart."""
    return PAGE_FILE.read_text(encoding="utf-8").replace("__REPO__", cfg().repo)


def board_page():
    """The map page with its skeleton, read at every request like page()."""
    return SKELETON + MAP_FILE.read_text(encoding="utf-8") + "</body></html>"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not host_allowed(self.headers.get("Host", ""), self.server.server_address[1]):
            self.send_error(403)
            return
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        repo = (params.get("project") or [""])[0]           # the selector's choice: owner/name; none: the project the server started in
        if path in ("/kanban", "/kanban/"):
            text = in_project(repo, page)
            body, kind = (text or "").encode("utf-8"), "text/html; charset=utf-8"
        elif path in ("/", "/index.html", "/map", "/map/", "/board", "/board/"):      # the map is the default page; /board is its old address
            body, kind = board_page().encode("utf-8"), "text/html; charset=utf-8"
        elif path in ("/favicon.svg", "/favicon.ico"):       # the icon is an SVG; the browser's automatic /favicon.ico gets it too
            body, kind = FAVICON_FILE.read_bytes(), "image/svg+xml"
        elif path in ("/mock-state.json","/map/mock-state.json", "/board/mock-state.json"):
            body, kind = MOCK_FILE.read_bytes(), "application/json"
        elif path == "/api/issue":                           # one issue's context, criteria and history, asked for when its panel opens
            number = (params.get("n") or [""])[0]
            data = in_project(repo, lambda: issue_page(int(number))) if number.isdigit() else None
            body, kind = (json.dumps(data) if data is not None else "").encode("utf-8"), "application/json"
        elif path == "/api/state":
            if "1" in params.get("fresh", []):               # the Refresh button: GitHub and the rest asked again now, the repo's statuses too
                with _lock:
                    _cache.clear()
                in_project(repo, forget_statuses)
            data = in_project(repo, state)
            text = json.dumps(data) if data is not None else None
            body, kind = (text or "").encode("utf-8"), "application/json"
        else:
            self.send_error(404)
            return
        if not body:                                          # a project that is not in the list
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def projects_command(args):
    """The list the map's selector reads (~/.saani/projects.toml): list, add FOLDER, remove OWNER/NAME."""
    if args.what == "add":
        try:
            folder = config.main_checkout(args.target) if args.target else config.main_checkout()
        except OSError:
            folder = None
        if folder is None or load_project(str(folder)) is None:
            print(f"{args.target or 'here'}: no git checkout with a {config.FILE} there")
            return 1
        register(folder)
        print(f"listed: {load_project(str(folder)).repo} ({folder})")
    elif args.what == "remove":
        if not args.target:
            print("remove needs owner/name")
            return 1
        rows = read_registry()
        keep = [f for f in rows if not (load_project(f) and args.target in (load_project(f).repo, slug(load_project(f).repo)))]
        write_registry(keep)
        print(f"removed {args.target}" if len(keep) < len(rows) else f"{args.target} was not in the list")
    else:
        for c in projects():
            print(f"{c.repo}  {c.root}")
        if not projects():
            print("no project listed: run `saani projects add` in a project, or start `saani ui` in one")
    return 0


def already_running(port):
    """True when a Saani map answers on this port (it is what holds it)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=10) as r:
            return "board" in json.loads(r.read())
    except (OSError, ValueError):
        return False


def run_command(args):
    global _home
    _home = cfg()
    if getattr(args, "profile", None):
        if args.profile == "json":
            print(json.dumps(profile.describe(cfg()), indent=1, ensure_ascii=False))
        else:
            print(profile.markdown())
            print("\nOrder of trust here: " + profile.trust_words(tuple(cfg().trust))
                  + "".join(f"; {profile.NAME[p]}: {profile.trust_words(o)}" for p, o in cfg().trust_by_place.items()))
        return 0
    if args.json:
        safe(sample_resources)
        print(json.dumps(state(), indent=1))
        return 0
    safe(lambda: register(_home.root))                   # the project it starts in is listed from now on, so any later map offers it
    port = args.port or cfg().board_port
    url = f"http://127.0.0.1:{port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        if not already_running(port):
            raise
        print(f"Saani is already running: {url}#{slug(_home.repo)} (this project is in its selector)")
        if args.open:
            webbrowser.open(f"{url}#{slug(_home.repo)}")
        return 0
    threading.Thread(target=sampler, daemon=True).start()
    print(f"Saani: {url} (map) and {url}kanban (kanban), this PC only; Ctrl+C stops it")
    if args.open:
        webbrowser.open(f"{url}#{slug(_home.repo)}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def add_parsers(sub):
    p = sub.add_parser("ui", aliases=["map", "board"], help="the local status page and the isometric map (this PC only); map, board: aliases of ui")
    p.add_argument("--port", type=int)
    p.add_argument("--open", action="store_true", help="open the map in the browser")
    p.add_argument("--json", action="store_true", help="print the state once and exit")
    p.add_argument("--profile", nargs="?", const="markdown", choices=["markdown", "json"],
                   help="print the profile of each place (the table of docs/SAANI.md, or json: the rules the map shows for this project) and exit")
    p.set_defaults(run=run_command)
    p = sub.add_parser("projects", help="the projects the map offers in its selector: list, add [FOLDER], remove OWNER/NAME")
    p.add_argument("what", nargs="?", choices=["list", "add", "remove"], default="list")
    p.add_argument("target", nargs="?", help="add: the project's folder (default: here); remove: owner/name")
    p.set_defaults(run=projects_command)
