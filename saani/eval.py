"""Eval (docs/SAANI.md, Eval): replays landed issues with a candidate coder model and compares the result with the original landing.

  saani eval pick --count N [--since DATE]       the set: landed issues (closed, a ## Result, acceptance criteria, `refs #n` commits on
                                                 the integration branch, tests added or changed), written to build/saani-eval-set-<stamp>.json
  saani eval run --set FILE --coder-model M [--effort E] --budget USD [--id ID] [--max-rounds N] [--minutes M] [--json]
                                                 per issue: a throwaway repository holding only the base commit, the candidate coder, the
                                                 fixed reviewer, the original's test files applied, the landing tests through the test
                                                 queue; the report
  saani eval report --id ID [--json]             the report of a run again, from build/saani-eval-<id>.json
  saani eval clean [--id ID] [--dry-run]         removes the eval's run folders (the reports in build/ stay)

An eval never pushes, lands, comments or labels: nothing reaches GitHub (it reads issues and fetches). Each issue is replayed in a
repository of its own, `<name>-eval/<id>/<n>` beside the main checkout: `git init`, then only the base commit fetched from the main
checkout (no remote, no other branch, none of the original change's objects). It is no worktree of the project and lies outside the
workers' worktrees folder: `saani auto pick`, its overlap check, `saani status`, `saani prune`, the doctor and the cost of `saani kpis`
never see it. Saani's guard does not apply to its sessions (no auto run is registered): they run with no MCP server, the user's
settings only, deny rules for the web, gh, pushes, remotes and the folders that hold the original change, gh signed out and git unable
to push. The guard's allowlist does not
know `saani eval`: an auto run is refused it. Standard library only; pure functions first (tests/test_eval.py).
"""
import datetime
import json
import pathlib
import re
import shutil
import subprocess
import sys
import time

from . import config, core, cost, kpis, runner

REVIEWER_MODEL = "opus"           # the fixed judge: every candidate is reviewed by the same model (the owner's decision)
REVIEWER_EFFORT = "high"          # and at the same effort, passed explicitly so the machine's default never changes the judge
MAX_ROUNDS = 3                    # coder, then reviewer; again while the reviewer finds an unmet criterion, at most this many reviews
CALL_MINUTES = 60                 # a session (coder or reviewer) is stopped past this many minutes
GH_TIMEOUT = 120
ISSUE_LIMIT = 1000                # closed issues read by `pick`
BRANCH = "replay"                 # the branch of an eval repository (its own repository: no branch of the project's)
MARK = ".saani-eval"              # the file in each run folder `saani eval run` made: `saani eval clean` removes only those folders
# The main checkout's side of the eval repository's fetch: it may give any commit asked for by its id, whatever protocol version the
# machine's git speaks (a `-c` on the fetch itself would not reach it; protocol v2 allows it anyway, v0 does not).
UPLOAD_PACK = "git -c uploadpack.allowAnySHA1InWant=true upload-pack"
SETTINGS = "settings"           # the folder of a run's session settings files (beside its issues' repositories)
PROMPT = "Your brief is on standard input: read it whole, then do what it says."
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[^/.]+$|\.(test|spec)\.[^/]+$")
CRITERIA_LINE = re.compile(r"Criteria:\s*\**\s*(\d+) met, (\d+) not met, (\d+) uncertain", re.I)
CRITERIA_NONE = re.compile(r"Criteria:\s*\**\s*none\b", re.I)
RESULT_HEADING = re.compile(r"^#{2,3}\s+Results?\b", re.I | re.M)
CRITERIA_HEADING = re.compile(r"^#{2,3}\s+Acceptance criteria\b", re.I)
CHECKBOX = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+\S")
BUMP_SUBJECT = re.compile(r"^\s*Release\s+v?\d+(\.\d+)+\S*\s*:\s*version bump\b", re.I)   # `saani release`'s own bump commits
BUMP_MAX_LINES = 2                # a bump commit changes the version line of each file it touches: at most this many lines per file
NO_PUSH = "no-push"               # where an eval session's git pushes: a folder that does not exist
NO_GH = ".gh-signed-out"          # the gh config folder an eval session gets: empty, so gh is signed out
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN")
PUSH_PREFIXES = ("https://github.com/", "git@github.com:", "ssh://")
# What an eval session may never do, whatever the user's own settings allow (a deny wins over any allow): the web, GitHub, a push, a
# remote, the commands of Saani that write to GitHub or land. The reviewer also never edits or commits. Each command pattern is denied in
# both shells (SHELLS), from one list, so the two cannot drift apart.
SHELLS = ("Bash", "PowerShell")
DENY_TOOLS = ["WebFetch", "WebSearch",
              "mcp__github", "mcp__plugin_github_github"]   # the GitHub MCP server's usual names, should one load despite --strict-mcp-config
DENY_COMMANDS = ["gh", "gh *", "gh.exe *", "git push*", "git * push*", "git remote*", "git * remote*", "git fetch*", "git * fetch*",
                 "git pull*", "git * pull*", "git clone*", "git * clone*", "git ls-remote*", "git * ls-remote*",
                 "curl *", "curl.exe *", "wget *", "ssh *", "scp *", "Invoke-WebRequest*", "Invoke-RestMethod*", "iwr *", "irm *",
                 "saani start*", "saani land*", "saani comment*", "saani merge*", "saani deploy*", "saani release*", "saani ci*",
                 "saani prune*", "saani doctor*", "saani auto*", "saani eval*", "saani status *"]
REVIEWER_TOOLS = ["Edit", "Write", "NotebookEdit"]
REVIEWER_COMMANDS = ["git commit*", "git * commit*", "git reset*", "git * reset*", "git checkout*", "git * checkout*"]


def cfg():
    return config.current()


# ---------------------------------------------------------------- pure functions

def is_test_path(path):
    """True for a test file by its path: under tests/, test/, __tests__/, spec/ or specs/, or named test_*, *_test.*, *.test.*, *.spec.*."""
    return bool(TEST_PATH.search(str(path).replace("\\", "/")))


def has_result(body):
    return bool(RESULT_HEADING.search(body or ""))


def criteria_of(body):
    """The acceptance criteria of an issue body: the checkbox lines under its `## Acceptance criteria` heading, up to the next heading."""
    out, inside = [], False
    for line in (body or "").splitlines():
        if CRITERIA_HEADING.match(line):
            inside = True
            continue
        if inside and re.match(r"^#{1,6}\s", line):
            break
        if inside and CHECKBOX.match(line):
            out.append(line.strip())
    return out


def parse_log(text):
    """The commits of `git log --numstat --format=%x1e%H%x1f%P%x1f%cI%x1f%B%x1d`: [{sha, parents, date, message, files: {path: lines}}],
    in the log's order. `lines` is added + deleted (a binary file counts 0)."""
    out = []
    for chunk in (text or "").split("\x1e"):
        head, sep, rest = chunk.partition("\x1d")
        if not sep:
            continue
        parts = head.split("\x1f", 3)
        if len(parts) != 4 or not parts[0].strip():
            continue
        files = {}
        for line in rest.splitlines():
            cells = line.split("\t", 2)
            if len(cells) == 3 and cells[2]:
                files[cells[2]] = sum(int(x) for x in cells[:2] if x.isdigit())
        out.append({"sha": parts[0].strip(), "parents": parts[1].split(), "date": parts[2].strip(), "message": parts[3], "files": files})
    return out


def is_version_bump(commit, version_file=""):
    """True for a release's version bump, which names every issue of the release and so is no issue's own commit: the subject `Release
    <version>: version bump` (`saani release`'s), or a commit that touches `[release] version_file` and changes no more than the version
    line of each file it touches (BUMP_MAX_LINES lines a file, no test file)."""
    if BUMP_SUBJECT.match(commit["message"].splitlines()[0] if commit["message"] else ""):
        return True
    files = commit["files"]
    return bool(version_file) and version_file in files and all(n <= BUMP_MAX_LINES and not is_test_path(p) for p, n in files.items())


def landings(commits, version_file=""):
    """{issue: its landing} from the commits oldest first (non-merge, the integration branch's): the issue's own commits, those whose
    message names it (`refs #n` or a closing keyword, as `saani kpis` reads them), the generated-files commits and the version bumps
    left out. A landing is {commits (shas, oldest first), base (the first parent of its first commit), landed (its last commit),
    landed_at (that commit's time), tests ({test file: the last of its own commits that touched it}), lines (added + deleted over its
    commits)}; an issue whose first commit has no parent is left out."""
    grouped = {}
    for c in commits:
        if kpis.GENERATED_COMMIT.match(c["message"]) or is_version_bump(c, version_file):
            continue
        for n in kpis.issues_in(c["message"]):
            grouped.setdefault(n, []).append(c)
    out = {}
    for n, cs in grouped.items():
        if not cs[0]["parents"]:
            continue
        tests = {}
        for c in cs:                                   # oldest first: the last commit that touched a file wins
            for p in c["files"]:
                if is_test_path(p):
                    tests[p] = c["sha"]
        out[n] = {"commits": [c["sha"] for c in cs], "base": cs[0]["parents"][0], "landed": cs[-1]["sha"], "landed_at": cs[-1]["date"],
                  "tests": dict(sorted(tests.items())), "lines": sum(v for c in cs for v in c["files"].values())}
    return out


def choose(found, closed, count, since=None):
    """The set: the landings of `found` ({issue: landing}) whose issue is in `closed` ({issue: {title, body, ...}}) with a `## Result`
    and acceptance criteria, with test files, landed on `since` (a date) or later; the most recently landed first, at most `count`."""
    keep = []
    for n, land in found.items():
        issue = closed.get(n)
        if not issue or not land["tests"] or not has_result(issue.get("body")) or not criteria_of(issue.get("body")):
            continue
        if since and parse_time(land["landed_at"]).date() < since:
            continue
        keep.append(n)
    keep.sort(key=lambda n: (parse_time(found[n]["landed_at"]), n), reverse=True)
    return keep[:max(0, count)]


def parse_time(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def body_at(nodes, current, landed_at, last_edited):
    """(the issue's body as it was when it landed, where it came from). `nodes`: GitHub's edit history of the body ([{editedAt, diff}],
    each `diff` the whole body of that version, the first version included), or None when it could not be read; `last_edited`: the
    issue's lastEditedAt (None: never edited)."""
    if not last_edited:
        return current, "current (never edited)"
    landed = parse_time(landed_at)
    if parse_time(last_edited) <= landed:
        return current, "current (not edited after landing)"
    if nodes is None:
        return current, "current (edit history unreadable)"
    versions = sorted(((parse_time(v["editedAt"]), v["diff"]) for v in nodes
                       if isinstance(v, dict) and v.get("editedAt") and isinstance(v.get("diff"), str)), key=lambda x: x[0])
    before = [v for v in versions if v[0] <= landed]
    if before:
        return before[-1][1], f"edit history (the version of {before[-1][0].strftime('%Y-%m-%dT%H:%M:%SZ')})"
    return current, "current (no version before landing in the edit history)"


def verdict(text):
    """The reviewer's verdict from its report: the last `Criteria: <n> met, <n> not met, <n> uncertain` line as {"met", "not met",
    "uncertain"}, {} for `Criteria: none`, None when there is neither."""
    found = None
    for line in (text or "").splitlines():
        m = CRITERIA_LINE.search(line)
        if m:
            found = dict(zip(("met", "not met", "uncertain"), map(int, m.groups())))
        elif CRITERIA_NONE.search(line):
            found = {}
    return found


def numstat_lines(text):
    """Added + deleted lines of `git diff --numstat` output (a binary file counts 0)."""
    total = 0
    for line in (text or "").splitlines():
        cells = line.split("\t", 2)
        if len(cells) == 3:
            total += sum(int(x) for x in cells[:2] if x.isdigit())
    return total


def budget_stop(spent, budget, unknown):
    """Why the run stops before the next session, or None: the budget is spent (`spent` >= `budget`), or a cost could not be read
    (`unknown`: the reason), so the budget cannot be kept."""
    if unknown:
        return f"the cost could not be read ({unknown}), so the budget cannot be kept"
    if spent >= budget:
        return f"the budget is spent (${spent:.2f} of ${budget:.2f})"
    return None


def model_priced(model):
    """True when saani/cost.py has a price for the model (an alias is its family): without one the budget cannot be kept."""
    full = f"claude-{model}-" if model in config.MODEL_ALIASES else model
    return cost.price_of(full) is not None


def shell_rules(patterns):
    """Each command pattern as a deny rule of each shell: `Bash(<p>)` and `PowerShell(<p>)`."""
    return [f"{shell}({p})" for p in patterns for shell in SHELLS]


def rule_path(path):
    """An absolute path in Claude Code's permission-rule syntax: `//` and the path with forward slashes, a Windows drive as `/c`
    (`C:\\work\\webshop` -> `//c/work/webshop`)."""
    text = str(path).replace("\\", "/").rstrip("/")
    m = re.match(r"^([A-Za-z]):(/.*)?$", text)
    if m:
        text = f"/{m.group(1).lower()}{m.group(2) or ''}"
    return "/" + text if text.startswith("/") else "//" + text


def command_spellings(path):
    """How a shell command may name the folder `path`: with forward slashes, its drive letter in either case, and as Git Bash's `/c/...`
    (a backslash spelling is not denied: a backslash in a rule is not relied on)."""
    text = str(path).replace("\\", "/").rstrip("/")
    m = re.match(r"^([A-Za-z]):(/.*)?$", text)
    if not m:
        return [text]
    rest = m.group(2) or ""
    return [f"{m.group(1).upper()}:{rest}", f"{m.group(1).lower()}:{rest}", f"/{m.group(1).lower()}{rest}"]


def fenced_rules(paths):
    """The deny rules that keep a session out of the folders `paths`: Read (which Grep and Glob apply too) and Edit (which covers
    Write) under each, and `git -C <folder>` and `cd <folder>` in both shells. A folder is matched with what follows its name (a space,
    a slash, a closing quote), never as a bare prefix: `.../webshop*` would match `.../webshop-eval` too."""
    rules, commands = [], []
    for p in paths:
        rules += [f"Read({rule_path(p)}/**)", f"Edit({rule_path(p)}/**)"]
        for s in command_spellings(p):
            commands += [f"git -C {s}", f"git -C {s} *", f"git -C {s}/*", f'git -C "{s}"*', f'git -C "{s}/*',
                         f"cd {s}", f"cd {s} *", f"cd {s}/*", f'cd "{s}"*', f'cd "{s}/*']
    return rules + shell_rules(commands)


def session_settings(role, fenced=()):
    """The `--settings` of an eval session: the deny rules (the reviewer's also deny the editing tools and committing), and those that
    keep it out of the folders `fenced` (the main checkout, the transcripts, the other eval repositories: where the original change is)."""
    deny = DENY_TOOLS + shell_rules(DENY_COMMANDS)
    if role == "reviewer":
        deny += REVIEWER_TOOLS + shell_rules(REVIEWER_COMMANDS)
    return {"permissions": {"deny": deny + fenced_rules(fenced)}}


def session_argv(exe, model, effort, settings_file, max_usd=None):
    """The argv of an eval session, through the runner function: the candidate's or the judge's model and effort, then no MCP server
    (`--strict-mcp-config` with no `--mcp-config`), the user's settings only (`--setting-sources user`: the project's allow rules do not
    load), the deny rules (`--settings`), and the budget left as Claude Code's own cap (`--max-budget-usd`)."""
    extra = ["--strict-mcp-config", "--setting-sources", "user", "--settings", str(settings_file)]
    if max_usd is not None:
        extra += ["--max-budget-usd", f"{max(max_usd, 0.01):.2f}"]
    return runner.claude_argv(PROMPT, claude=exe, model=model, effort=effort, extra=extra)


def money(value, unpriced=False):
    if value is None:
        return "?"
    return f"${value:.2f}" + ("+?" if unpriced else "")


def minutes_text(seconds):
    return "?" if seconds is None else f"{seconds / 60:.0f} min"


FAILED_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.M)
EXCEPTION_LINE = re.compile(r"^E\s+(?:([A-Za-z_.]*(?:Error|Exit|Exception))\b|(assert)\b)", re.M)
NAME_ERRORS = ("ImportError", "ModuleNotFoundError", "AttributeError")


def failing_ids(text):
    """The tests (or files, at collection) a pytest output names as failed or in error."""
    return sorted({m.group(1) for m in FAILED_LINE.finditer(text)})


def exception_kinds(text):
    """{kind: count} of the exceptions the output's `E` lines show (a bare `assert` is an AssertionError)."""
    kinds = {}
    for m in EXCEPTION_LINE.finditer(text):
        kind = m.group(1) or "AssertionError"
        kinds[kind] = kinds.get(kind, 0) + 1
    return kinds


def hidden_verdict(code, text, control_text):
    """The verdict of the hidden tests against their control (the same tests on the original landed commit, in the same environment):
    `pass` when the candidate's failing tests all fail in the control too, `fail (n new)` otherwise, `inconclusive` when what the
    candidate adds is only ImportError, ModuleNotFoundError or AttributeError (a name the issue does not specify, which the landing's
    tests use). Returns {"verdict", "new", "control_failures"}."""
    control = failing_ids(control_text)
    if code == 0:
        return {"verdict": "pass", "new": [], "control_failures": control}
    ids = failing_ids(text)
    new = [i for i in ids if i not in control]
    if not ids:
        return {"verdict": "fail (output not readable)", "new": [], "control_failures": control}
    if not new:
        return {"verdict": "pass", "new": [], "control_failures": control}
    mine, theirs = exception_kinds(text), exception_kinds(control_text)
    added = {k for k, n in mine.items() if n > theirs.get(k, 0)}
    if added and added <= set(NAME_ERRORS):
        return {"verdict": "inconclusive", "new": new, "control_failures": control}
    return {"verdict": f"fail ({len(new)} new)", "new": new, "control_failures": control}


def totals(issues):
    """The totals of the replayed issues: counts, sums and means, beside the original's."""
    done = [i for i in issues if not i.get("error")]
    crit = {"met": 0, "not met": 0, "uncertain": 0}
    for i in done:
        for k in crit:
            crit[k] += (i.get("criteria") or {}).get(k, 0)
    orig_cost = [i["original"]["cost"] for i in done if (i.get("original") or {}).get("cost") is not None]
    orig_rounds = [i["original"]["review_rounds"] for i in done if (i.get("original") or {}).get("review_rounds") is not None]
    return {"issues": len(done), "errors": len(issues) - len(done),
            "hidden_tests_pass": sum(1 for i in done if i.get("hidden_tests") == "pass"),
            "hidden_tests_inconclusive": sum(1 for i in done if str(i.get("hidden_tests")).startswith("inconclusive")),
            "criteria": crit, "cost": round(sum(i["cost"]["total"] for i in issues), 4),
            "cost_coder": round(sum(i["cost"]["coder"] for i in issues), 4),
            "rounds_per_issue": round(sum(i["rounds"] for i in done) / len(done), 2) if done else None,
            "seconds": round(sum(i.get("seconds") or 0 for i in done)),
            "lines": sum(i.get("lines") or 0 for i in done),
            "original_cost": round(sum(orig_cost), 4), "original_cost_issues": len(orig_cost),
            "original_rounds_per_issue": round(sum(orig_rounds) / len(orig_rounds), 2) if orig_rounds else None,
            "original_lines": sum((i.get("original") or {}).get("lines") or 0 for i in done)}


def stopped_text(stopped):
    return f"#{stopped['issue']}, {stopped['when']}: {stopped['reason']}"


def render(result):
    """The report's Markdown (pure)."""
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    t = totals(result["issues"])
    stopped = result.get("stopped")
    where = stopped_text(stopped) if stopped else ("finished the set" if result.get("finished") else "still running, or cut off")
    judge = ", ".join(sorted({m for i in result["issues"] for m in i.get("reviewer_models") or []})) or "no session yet"
    out = [f"# Eval {result['id']}", "", "| | |", "|---|---|",
           f"| Set | {esc(pathlib.Path(result['set']).name)} ({result['set_size']} issues) |",
           f"| Coder (the candidate) | {esc(result['coder_model'])}, effort {esc(result.get('effort') or 'the machine default')} |",
           f"| Reviewer (fixed) | {result.get('reviewer_model', REVIEWER_MODEL)} at effort {result.get('reviewer_effort') or '?'} "
           f"(model ids seen: {esc(judge)}): every candidate is judged by the same model |",
           f"| Budget | {money(result['budget'])}, spent {money(result.get('spent', 0.0))} |",
           f"| Stopped | {esc(where)} |", f"| Start | {result['started']} |", f"| End | {result.get('ended') or '?'} |", "",
           f"## Per issue ({len(result['issues'])})",
           "| Issue | Hidden tests | Criteria met / not met / uncertain | Rounds | Cost | Time | Lines | Original cost | Original rounds "
           "| Original lines | Brief |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for i in result["issues"]:
        o = i.get("original") or {}
        if i.get("error"):
            out.append(f"| #{i['number']} {esc(i.get('title', ''))} | error: {esc(i['error'])} | | | {money(i['cost']['total'])} | | "
                       f"| {money(o.get('cost'), o.get('unpriced'))} | {o.get('review_rounds', '?')} | {o.get('lines', '?')} | |")
            continue
        c = i.get("criteria")
        crit = "no verdict" if c is None else "none" if c == {} else f"{c['met']} / {c['not met']} / {c['uncertain']}"
        out.append(f"| #{i['number']} {esc(i.get('title', ''))} | {esc(i['hidden_tests'])} | {crit} | {i['rounds']} "
                   f"| {money(i['cost']['total'], i['cost'].get('unpriced'))} | {minutes_text(i.get('seconds'))} | {i.get('lines', '?')} "
                   f"| {money(o.get('cost'), o.get('unpriced'))} | {o.get('review_rounds', '?')} | {o.get('lines', '?')} | {esc(i.get('body_source', '?'))} |")
    if not result["issues"]:
        out.append("| none | | | | | | | | | | |")
    scored = [i for i in result["issues"] if "control" in i]
    if scored:
        out += ["", f"## Hidden tests against the control (retested {result.get('retested') or '?'})",
                "The control is the landing's tests on the original landed commit, in the same environment: what fails there is the "
                "environment's, not the candidate's. `inconclusive`: what the candidate adds is only an ImportError or AttributeError.",
                "| Issue | Verdict | New failures | Failing in the control |", "|---|---|---|---|"]
        for i in scored:
            new = i.get("hidden_new_failures") or []
            shown = ", ".join(new[:5]) + (f", and {len(new) - 5} more" if len(new) > 5 else "")
            out.append(f"| #{i['number']} | {esc(i['hidden_tests'])} | {esc(shown) or 'none'} | {len(i.get('control_failures') or [])} |")
    k = t["criteria"]
    out += ["", "## Total", "| | Eval | Original |", "|---|---|---|",
            f"| Issues replayed | {t['issues']}" + (f" ({t['errors']} with an error)" if t["errors"] else "") + " | |",
            f"| Hidden tests passing | {t['hidden_tests_pass']} of {t['issues']}"
            + (f" ({t['hidden_tests_inconclusive']} inconclusive)" if t["hidden_tests_inconclusive"] else "") + " | they landed green |",
            f"| Criteria met / not met / uncertain | {k['met']} / {k['not met']} / {k['uncertain']} | |",
            f"| Cost | {money(t['cost'])} (coder {money(t['cost_coder'])}) | {money(t['original_cost'])} ({t['original_cost_issues']} issues with a transcript) |",
            f"| Review rounds per issue | {t['rounds_per_issue'] if t['rounds_per_issue'] is not None else '?'} "
            f"| {t['original_rounds_per_issue'] if t['original_rounds_per_issue'] is not None else '?'} |",
            f"| Wall time | {minutes_text(t['seconds'])} | |",
            f"| Lines changed | {t['lines']} | {t['original_lines']} |", "",
            "Costs are estimates from Claude Code's transcripts (saani/cost.py). The eval's cost is its coder and its reviewer; the original's is "
            "every session attributed to the issue (main session's share, coder, reviewer, tester). The hidden tests are the original landing's "
            "test files, applied after the candidate's change, run with the landing tests through the test queue."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- places

def eval_dir(c=None):
    """`<name>-eval` beside the main checkout: outside the workers' worktrees folder (so the auto machinery never sees it) and outside
    the main checkout; its transcript folders match neither the main checkout's nor the worktrees folder's (so `saani kpis` leaves them out)."""
    c = c or cfg()
    d = pathlib.Path(c.root).resolve().parent / f"{c.name}-eval"
    for other, what in ((c.root, "the main checkout"), (c.wt_dir, "the worktrees folder ([worktrees] folder)")):
        if config.holds_path(other, d) or config.holds_path(d, other):
            raise SystemExit(f"saani eval: its folder {d} and {what} ({other}) hold one another: move the worktrees folder elsewhere")
    return d


def build_dir():
    path = pathlib.Path(cfg().root) / "build"
    path.mkdir(parents=True, exist_ok=True)
    return path


def results_path(run_id):
    return build_dir() / f"saani-eval-{run_id}.json"


def session_env(folder, environ=None, tests=False):
    """The environment of an eval session and of its hidden tests: an away session's (it waits for its background tasks), with gh
    signed out (an empty config folder, no token variable) and git unable to push to GitHub or to ask for a password (GIT_CONFIG_COUNT:
    no credential helper; origin's push URL and every https://github.com/, git@github.com: and ssh:// push URL rewritten to a folder
    that does not exist). A guardrail, not a sandbox. With `tests` (the hidden tests and their control) origin's push URL is left alone:
    it would reach every repository the tests make themselves, whose origin is a local folder, and fail their start, land and prune
    tests whatever the candidate wrote; the eval repository has no origin, and the rewrite of the GitHub URLs stays."""
    from . import auto
    env = auto.away_env(environ)
    for var in TOKEN_VARS:
        env.pop(var, None)
    nowhere = (pathlib.Path(folder) / NO_PUSH).as_posix()
    pairs = ([("credential.helper", "")] + ([] if tests else [("remote.origin.pushurl", nowhere)])
             + [(f"url.{nowhere}.pushInsteadOf", p) for p in PUSH_PREFIXES])
    env["GH_CONFIG_DIR"] = str(pathlib.Path(folder) / NO_GH)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for k, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"] = key, value
    return env


def agent_text(role):
    """The body of the plugin's agent file (agents/<role>.md), its front matter left out: the eval's sessions get the same rules."""
    text = (pathlib.Path(__file__).resolve().parent.parent / "agents" / f"{role}.md").read_text(encoding="utf-8")
    parts = text.split("---", 2)
    return parts[2].strip() if text.startswith("---") and len(parts) == 3 else text.strip()


def coder_brief(item, wt, branch, test_command, findings=None):
    """The coder's brief: the plugin's coder rules, then the task. Paths with forward slashes and the landing command as saani.toml
    writes it (`{python}` as `python`), as those rules ask."""
    wt = pathlib.PurePath(wt).as_posix()
    shown = " ".join("python" if p == "{python}" else p for p in test_command) if test_command else "(none configured)"
    lines = [agent_text("coder"), "", "---", "", "# Your task: an eval replay (docs/SAANI.md, Eval)",
             f"Issue #{item['number']}: {item['title']}", f"Worktree: {wt} (branch {branch}; a repository of its own, holding only the commit "
             "the work starts from).", f"The landing tests: saani test --worktree {wt} --kind landing -- {shown}", "",
             "This issue was done once already; it is replayed to measure a model. The issue's text as it was when it landed is below: it is all "
             "you get. Do not read the issue, its comments or anything else from GitHub or the web (this session cannot). Never push, land or "
             "comment. Commit on this repository's branch, as the rules above say.", OUTSIDE]
    if findings:
        lines += ["", "## The reviewer's findings on your last commit", "Fix every finding and every unmet criterion on the same branch, "
                  "commit, and hand back.", "", findings.strip()]
    lines += ["", f"## Issue #{item['number']} as it was when it landed", "", item["body"].strip()]
    return "\n".join(lines) + "\n"


OUTSIDE = ("Never look outside this repository's folder: not the project's own checkout or its history, not its other worktrees or "
           "eval folders, not Claude Code's transcripts or file history, with no tool and no script. The original change is there, and "
           "reading it voids the eval.")


def reviewer_brief(item, wt, base):
    wt = pathlib.PurePath(wt).as_posix()
    lines = [agent_text("reviewer"), "", "---", "", "# Your review: an eval replay (docs/SAANI.md, Eval)",
             f"Issue #{item['number']}: {item['title']}", f"Worktree: {wt} (a repository of its own).",
             f"The diff to review: git -C {wt} diff {base} HEAD (the commit the work started from; this is not an auto run, so name it "
             "as it is). There is no earlier review: review the whole diff, and do not run `saani review diff`.", "",
             "The issue's text as it was when it landed is below: do not read GitHub or the web (this session cannot). You are read-only: "
             "never edit or commit. Judge the acceptance criteria below and end with the Criteria line.", OUTSIDE,
             "",f"## Issue #{item['number']} as it was when it landed", "", item["body"].strip()]
    return "\n".join(lines) + "\n"


def transcript_files(path):
    """{(transcript, is_subagent)} of the Claude Code sessions run in the folder `path` (its transcript folder, by Claude Code's slug)."""
    want = cost.slug(pathlib.Path(path)).lower()
    projects = cost.claude_dir() / "projects"
    try:
        folders = [d for d in projects.iterdir() if d.is_dir() and d.name.lower() == want]
    except OSError:
        return set()
    return set(cost.transcripts(folders))


def spent_by(files):
    """{cost, unpriced, messages, models} of the transcripts (an estimate, saani/cost.py); `models`: the model ids the sessions ran on."""
    got = cost.aggregate(cost.usage_rows(sorted(files), "", datetime.date.min, datetime.date.max))
    total = got["total"]
    return {"cost": total["cost"], "unpriced": total["unpriced"], "messages": total["messages"],
            "models": sorted(e["model"] for e in got["per_model"])}


# ---------------------------------------------------------------- reading git and GitHub

def gh(*args):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=GH_TIMEOUT)
    except FileNotFoundError:
        raise SystemExit("saani eval: gh is not installed or not on the PATH")
    except subprocess.TimeoutExpired:
        raise SystemExit(f"saani eval: gh {' '.join(args[:2])} took more than {GH_TIMEOUT} s")
    if r.returncode != 0:
        raise SystemExit(f"saani eval: gh {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def read_landings(ref):
    """{issue: landing} of the integration branch `ref` (git only)."""
    log = core.git("log", ref, "--no-merges", "--no-renames", "--topo-order", "--reverse", "--numstat",
                   "--format=%x1e%H%x1f%P%x1f%cI%x1f%B%x1d")
    return landings(parse_log(log), cfg().version_file)


def read_closed():
    """{issue: {title, body, rounds}} of the closed issues (up to ISSUE_LIMIT); `rounds`: the reviews their `In review` comments record."""
    from . import comments, review
    try:
        rows = json.loads(gh("issue", "list", "--repo", cfg().repo, "--state", "closed", "--limit", str(ISSUE_LIMIT), "--json",
                             "number,title,body,comments") or "[]")
    except json.JSONDecodeError:
        raise SystemExit("saani eval: gh issue list gave an answer that is not JSON")
    return {r["number"]: {"title": r.get("title") or "", "body": r.get("body") or "",
                          "rounds": len(review.records(comments.trusted_bodies(r.get("comments"))))} for r in rows}


EDITS_QUERY = ("query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){issue(number:$number){"
               "lastEditedAt userContentEdits(first:100){nodes{editedAt diff}}}}}")


def read_edits(number):
    """(the edit history's nodes or None when unreadable, lastEditedAt) of an issue's body."""
    owner, name = cfg().repo.split("/", 1)
    try:
        data = json.loads(gh("api", "graphql", "-f", f"query={EDITS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                             "-F", f"number={int(number)}"))
        issue = data["data"]["repository"]["issue"]
        return issue["userContentEdits"]["nodes"], issue.get("lastEditedAt")
    except (SystemExit, ValueError, KeyError, TypeError):
        return None, "unknown"


def read_original_costs(numbers, since):
    """{issue: {cost, unpriced, messages}} of the original landings, from the project's transcripts since `since` (a date); an issue with no
    transcript left is not in it."""
    got = cost.read(cfg(), since, datetime.date.today(), top=10 ** 6)
    return {e["issue"]: {"cost": e["cost"], "unpriced": e["unpriced"], "messages": e["messages"]}
            for e in got["per_issue"] if e["issue"] in set(numbers)}


def present_files(sha, paths):
    """The paths that exist in the commit `sha`."""
    if not paths:
        return set()
    return set(core.git("ls-tree", "-r", "--name-only", sha, "--", *paths).splitlines())


# ---------------------------------------------------------------- pick

def make_set(count, since=None, ref=None, closed_fn=None, edits_fn=None, costs_fn=None, now=None):
    """The set's data: the chosen landings with their base, test files (each at the last of the issue's own commits that touched it,
    or deleted there), the body at landing, the original's cost and review rounds."""
    c = cfg()
    found = read_landings(ref or f"origin/{c.integration}")
    closed = (closed_fn or read_closed)()
    chosen = choose(found, closed, count, since)
    first = min((parse_time(found[n]["landed_at"]).date() for n in chosen), default=datetime.date.today())
    costs = (costs_fn or read_original_costs)(chosen, first - datetime.timedelta(days=30)) if chosen else {}
    items = []
    for n in chosen:
        land, issue = found[n], closed[n]
        nodes, last = (edits_fn or read_edits)(n)
        if last == "unknown":
            body, source = issue["body"], "current (edit history unreadable)"
        else:
            body, source = body_at(nodes, issue["body"], land["landed_at"], last)
        tests = []
        for sha in dict.fromkeys(land["tests"].values()):
            paths = [p for p, s in land["tests"].items() if s == sha]
            there = present_files(sha, paths)
            tests += [{"path": p, "sha": sha, "deleted": p not in there} for p in paths]
        orig = costs.get(n) or {}
        items.append({"number": n, "title": issue["title"], "body": body, "body_source": source, "base": land["base"],
                      "landed": land["landed"], "landed_at": land["landed_at"], "commits": land["commits"],
                      "tests": sorted(tests, key=lambda t: t["path"]),
                      "original": {"cost": orig.get("cost"), "unpriced": bool(orig.get("unpriced")), "messages": orig.get("messages", 0),
                                   "review_rounds": issue.get("rounds"), "lines": land["lines"]}})
    return {"version": 2, "made": (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "repo": c.repo,
            "integration": c.integration, "count": count, "since": since.isoformat() if since else None, "issues": items}


def cmd_pick(args):
    if args.count is None or args.count < 1:
        raise SystemExit("saani eval pick: --count N, 1 or more (the number of landed issues in the set)")
    core.git("fetch", "-q", "origin", cfg().integration, check=False)
    data = make_set(args.count, args.since)
    path = build_dir() / f"saani-eval-set-{datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')}.json"
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"set: {len(data['issues'])} of the {args.count} asked" + (f", landed since {args.since}" if args.since else ""))
    for i in data["issues"]:
        o = i["original"]
        print(f"  #{i['number']} {i['title']} (landed {i['landed_at'][:10]}, {len(i['tests'])} test file(s), original "
              f"{money(o['cost'], o['unpriced'])}, {o['review_rounds']} review round(s); brief: {i['body_source']})")
    print(f"written: {path}")
    print(f"next (spends tokens, the owner's): saani eval run --set {path} --coder-model <model> --budget <usd>")
    return 0


# ---------------------------------------------------------------- run

def spent_so_far(result):
    """What the run has spent: every issue's sessions, one that ended in an error included."""
    return sum(i["cost"]["total"] for i in result["issues"])


def save(result):
    result["spent"] = round(spent_so_far(result), 4)
    results_path(result["id"]).write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    (build_dir() / f"saani-eval-{result['id']}.md").write_text(render(result), encoding="utf-8")


def default_tests(wt, log, env):
    """The landing tests in the eval repository, through the project's test queue (its main checkout's), as `saani test --kind landing
    --fresh` runs them (never a stored result), with the eval sessions' environment `env` (candidate-written code runs here) and their
    output in `log`: their exit code, None when no landing tests are set."""
    from . import queue
    command = cfg().command("landing")
    if not command:
        return None

    def to_log(cmd, cwd):
        with open(log, "wb") as f:
            return subprocess.call(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, env=env)
    return queue.run("landing", command, core.lock_path().parent, wt, core.git("rev-parse", "HEAD", cwd=wt),
                     pathlib.Path(cfg().root) / "build" / core.TESTS_LOG, runner=to_log, fresh=True)


def make_repo(wt, base, root):
    """The eval repository of an issue: `git init`, then only the base commit fetched from the main checkout (shallow, no tags), checked
    out on the branch `replay`. No remote, no other ref, none of the original change's objects. The main checkout's user.name and
    user.email are copied in, so the coder can commit."""
    wt.mkdir(parents=True, exist_ok=False)
    core.git("init", "-q", str(wt), cwd=wt.parent)
    core.git("fetch", "-q", "--no-tags", "--depth", "1", "--upload-pack", UPLOAD_PACK, str(root), base, cwd=wt)
    core.git("checkout", "-q", "-b", BRANCH, base, cwd=wt)
    for key in ("user.name", "user.email"):
        got = core.git("config", "--get", key, cwd=root, check=False)
        if got.returncode == 0 and got.stdout.strip():
            core.git("config", key, got.stdout.strip(), cwd=wt)


def fenced_folders(folder, run_id, n):
    """The folders an issue's sessions are kept out of, where the original change can be read: the main checkout (its history and
    build/), the workers' worktrees folder, Claude Code's transcripts and file history, the other eval runs' folders and the other
    issues' repositories of this run (a later issue's base can hold this one's change)."""
    c, claude = cfg(), cost.claude_dir()
    out = [pathlib.Path(c.root), pathlib.Path(c.wt_dir), claude / "projects", claude / "file-history"]
    out += [d for d in sorted(folder.iterdir()) if d.is_dir() and d.name not in (run_id, NO_GH)]
    out += [d for d in sorted((folder / run_id).iterdir()) if d.is_dir() and d.name not in (str(n), SETTINGS)]
    return out


def write_settings(folder, run_id, n):
    """{role: the settings file of the issue's sessions}, in the run's folder (outside the eval repository)."""
    where = folder / run_id / SETTINGS
    where.mkdir(parents=True, exist_ok=True)
    fenced = fenced_folders(folder, run_id, n)
    out = {}
    for role in ("coder", "reviewer"):
        out[role] = where / f"{n}-{role}.json"
        out[role].write_text(json.dumps(session_settings(role, fenced), indent=1), encoding="utf-8")
    return out


def apply_hidden_tests(wt, item, root):
    """The original landing's test files over the candidate's change: each as the last of the issue's own commits that touched it left
    it (read from the main checkout: the eval repository does not hold it); one that commit deleted is removed."""
    for t in item["tests"]:
        target = pathlib.Path(wt) / t["path"]
        if t["deleted"]:
            target.unlink(missing_ok=True)
            continue
        r = subprocess.run(["git", "show", f"{t.get('sha') or item['landed']}:{t['path']}"], cwd=str(root), capture_output=True)
        if r.returncode != 0:
            raise SystemExit(f"git show {t['path']} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(r.stdout)


def replay(item, run_id, coder_model, effort, exe, max_rounds, minutes, call, tests, say, budget=float("inf"), spent_before=0.0):
    """One issue: its eval repository at the base, the coder and the reviewer (again while a criterion is not met, at most `max_rounds`
    reviews), the hidden tests. Before each session the budget is checked (the run's spending so far, this issue's included): once it is
    spent, or a cost could not be read, the issue stops there (`stopped`). Returns the issue's result."""
    n = item["number"]
    folder = eval_dir()
    wt = folder / run_id / str(n)
    record = build_dir() / f"saani-eval-{run_id}"
    root = pathlib.Path(cfg().root)
    out = {"number": n, "title": item.get("title", ""), "body_source": item.get("body_source"), "base": item["base"], "worktree": str(wt),
           "rounds": 0, "criteria": None, "hidden_tests": "not run", "tests_code": None,
           "cost": {"coder": 0.0, "reviewer": 0.0, "total": 0.0, "unpriced": False, "messages": 0}, "seconds": None, "lines": None,
           "uncommitted": None, "timed_out": False, "reviewer_models": [], "original": item.get("original") or {}}
    try:
        make_repo(wt, item["base"], root)
    except (SystemExit, OSError) as e:
        out["error"] = f"no eval repository: {str(e).strip().splitlines()[-1] if str(e).strip() else type(e).__name__}"
        return out
    (wt / "build").mkdir(exist_ok=True)
    failed = core.run_setup(wt, say=say)
    if failed:
        say(f"saani eval: #{n}: setup `{subprocess.list2cmdline(failed[0])}` exited {failed[1]}: going on")
    env = session_env(folder)
    settings = write_settings(folder, run_id, n)
    started = time.monotonic()
    findings = None
    for rnd in range(1, max_rounds + 1):
        for role in ("coder", "reviewer"):
            unknown = (f"#{n} used a model with no price" if out["cost"]["unpriced"] else
                       f"no transcript of a session of #{n} was found" if out.get("no_transcript") else None)
            why = budget_stop(spent_before + out["cost"]["total"], budget, unknown)
            if why:
                out["stopped"] = {"issue": n, "when": f"before its {role} session of round {rnd}", "reason": why}
                break
            if role == "coder":
                model, level = coder_model, effort
                brief = coder_brief(item, wt, BRANCH, cfg().landing, findings)
            else:
                model, level = REVIEWER_MODEL, REVIEWER_EFFORT
                brief = reviewer_brief(item, wt, item["base"])
            record.mkdir(parents=True, exist_ok=True)
            (record / f"{n}-{role}-{rnd}.brief.md").write_text(brief, encoding="utf-8")
            left = budget - spent_before - out["cost"]["total"]
            argv = session_argv(exe, model, level, settings[role], left if left != float("inf") else None)
            before = transcript_files(wt)
            say(f"saani eval: #{n} round {rnd}: {role} ({model}{', effort ' + level if level else ''})")
            try:
                _, timed_out = call(argv, wt, env, brief, record / f"{n}-{role}-{rnd}.out.txt", minutes * 60)
            except OSError as e:                   # the session could not start: the issue is an error, the run goes on
                out["error"] = f"the {role} could not start ({e})"
                return out
            spent = spent_by(transcript_files(wt) - before)
            out["cost"][role] = round(out["cost"][role] + spent["cost"], 4)
            out["cost"]["total"] = round(out["cost"]["coder"] + out["cost"]["reviewer"], 4)
            out["cost"]["unpriced"] = out["cost"]["unpriced"] or spent["unpriced"]
            out["cost"]["messages"] += spent["messages"]
            if role == "reviewer":
                out["reviewer_models"] = sorted(set(out["reviewer_models"]) | set(spent["models"]))
            if not spent["messages"]:
                out["no_transcript"] = True          # its cost is unknown: nothing more is started
            out["timed_out"] = out["timed_out"] or timed_out
        if out.get("stopped"):
            break
        out["rounds"] = rnd
        try:
            text = (record / f"{n}-reviewer-{rnd}.out.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        out["criteria"] = verdict(text)
        if out["criteria"] is None or out["criteria"].get("not met", 0) == 0:
            break
        findings = text
    out["seconds"] = round(time.monotonic() - started)
    out["lines"] = numstat_lines(core.git("diff", "--numstat", item["base"], "HEAD", cwd=wt, check=False).stdout)
    dirty = core.git("status", "--porcelain", cwd=wt, check=False)
    out["uncommitted"] = len([x for x in dirty.stdout.splitlines() if x.strip()]) if dirty.returncode == 0 else None
    if out.get("stopped") and not out["rounds"]:
        out["hidden_tests"] = "not run (stopped before a review)"
        return out
    try:
        apply_hidden_tests(wt, item, root)
    except SystemExit as e:
        out["hidden_tests"] = "not applied"
        out["error_tests"] = str(e).splitlines()[0] if str(e) else "git failed"
        return out
    t0 = time.monotonic()
    code = tests(wt, record / f"{n}-tests.txt", session_env(folder, tests=True))
    out["tests_seconds"] = round(time.monotonic() - t0)
    out["tests_code"] = code
    out["hidden_tests"] = "not run (no landing tests set)" if code is None else "pass" if code == 0 else "fail"
    return out


def load_set(path):
    p = pathlib.Path(path)
    if not p.is_file() and not p.is_absolute() and (build_dir() / p.name).is_file():
        p = build_dir() / p.name
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"saani eval run: --set {path}: cannot read it ({type(e).__name__}); `saani eval pick` writes one in build/")
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise SystemExit(f"saani eval run: --set {path}: not a set file of `saani eval pick`")
    return p, data


def run_set(set_path, data, coder_model, budget, effort="", run_id=None, max_rounds=MAX_ROUNDS, minutes=CALL_MINUTES, call=None,
            tests=None, which=None, say=print, now=None):
    """The eval run (see the module's doc): every issue of the set in order; before each session the budget is checked, and the run
    stops once it is spent or a cost could not be read. The result is saved after each issue (build/saani-eval-<id>.json and .md).
    `call`, `tests` and `which` are the runner, the test run and the lookup of `claude` (the tests give their own: no model is ever
    called there)."""
    from . import guard
    coder_model = config.check_model(coder_model, "saani eval run: --coder-model")
    if not coder_model:
        raise SystemExit("saani eval run: --coder-model is needed (sonnet, opus, haiku or a full id claude-...)")
    effort = config.check_effort(effort, "saani eval run: --effort")
    if not model_priced(coder_model):
        raise SystemExit(f"saani eval run: saani/cost.py has no price for {coder_model}, so the budget cannot be kept: add its price first")
    if not budget or budget <= 0:
        raise SystemExit("saani eval run: --budget USD, more than 0 (the run stops before a session once it is spent)")
    if max_rounds < 1 or minutes <= 0:
        raise SystemExit("saani eval run: --max-rounds is 1 or more and --minutes more than 0")
    moment = now or datetime.datetime.now()
    run_id = run_id or moment.strftime("%Y-%m-%d_%H%M")
    if not guard.RUN_ID.fullmatch(run_id):
        raise SystemExit(f"saani eval run: id '{run_id}': letters, digits, - and _ only, at most 64")
    if results_path(run_id).exists():
        raise SystemExit(f"saani eval run: {results_path(run_id)} exists: give another --id")
    exe = (which or shutil.which)("claude")
    if exe is None:
        raise SystemExit("saani eval run: `claude` is not on the PATH")
    folder = eval_dir()
    if (folder / run_id).exists():
        raise SystemExit(f"saani eval run: {folder / run_id} exists: give another --id, or `saani eval clean --id {run_id}`")
    (folder / NO_GH).mkdir(parents=True, exist_ok=True)
    (folder / run_id).mkdir(parents=True)
    (folder / run_id / MARK).write_text(f"saani eval run {run_id}: `saani eval clean --id {run_id}` removes this folder\n", encoding="utf-8")
    result ={"id": run_id, "set": str(set_path), "set_size": len(data["issues"]), "repo": data.get("repo"), "coder_model": coder_model,
              "effort": effort or None, "reviewer_model": REVIEWER_MODEL, "reviewer_effort": REVIEWER_EFFORT, "budget": float(budget),
              "max_rounds": max_rounds, "started": moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ended": None,
              "finished": False, "stopped": None, "spent": 0.0, "issues": []}
    save(result)
    call, tests = call or runner.run, tests or default_tests
    unknown = None
    for item in data["issues"]:
        why = budget_stop(spent_so_far(result), budget, unknown)
        if why:
            result["stopped"] = {"issue": item["number"], "when": "before the issue", "reason": why}
            say(f"saani eval: stopped before #{item['number']}: {why}")
            break
        got = replay(item, run_id, coder_model, effort, exe, max_rounds, minutes, call, tests, say, budget, spent_so_far(result))
        result["issues"].append(got)
        save(result)
        if got.get("stopped"):
            result["stopped"] = got["stopped"]
            say(f"saani eval: stopped: {stopped_text(got['stopped'])}")
            break
        if got["cost"]["unpriced"]:
            unknown = f"#{got['number']} used a model with no price"
        elif got.get("no_transcript"):
            unknown = f"no transcript of a session of #{got['number']} was found"
    else:
        result["finished"] = True
    result["ended"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save(result)
    return result


def cmd_run(args):
    import contextlib
    path, data = load_set(args.set)
    # --json: stdout holds the JSON alone (the progress lines and the test queue's own lines go to stderr; the tests' output to a file)
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        result = run_set(path, data, args.coder_model, args.budget, effort=args.effort or "", run_id=args.id,
                         max_rounds=args.max_rounds, minutes=args.minutes)
    if args.json:
        print(json.dumps(result, indent=1, ensure_ascii=False))
    else:
        print(render(result))
        print(f"written: {build_dir() / ('saani-eval-' + result['id'] + '.md')} (and .json); `saani eval clean --id {result['id']}` "
              "removes its repositories")
    return 0


def cmd_report(args):
    if not args.id:
        raise SystemExit("saani eval report: --id ID (the eval's id, in build/saani-eval-<id>.json)")
    try:
        result = json.loads(results_path(args.id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"saani eval report: no readable {results_path(args.id)}")
    if args.json:
        print(json.dumps(result, indent=1, ensure_ascii=False))
    else:
        print(render(result), end="")
    return 0


# ---------------------------------------------------------------- retest

def retest(run_id, tests=None, say=print):
    """Scores an eval's hidden tests again, with no model session and no spending: each replayed issue whose repository still exists
    gets the original landing's test files over its code and its tests run again in the tests' environment, beside a control (the
    landing's tests on the original landed commit, once per commit): see `hidden_verdict`. The first verdict stays as `hidden_tests_first`.
    The result is saved (build/saani-eval-<id>.json and .md) and returned."""
    try:
        result = json.loads(results_path(run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"saani eval retest: no readable {results_path(run_id)}")
    _, data = load_set(result["set"])
    items = {i["number"]: i for i in data["issues"]}
    tests = tests or default_tests
    folder, root = eval_dir(), pathlib.Path(cfg().root)
    record = build_dir() / f"saani-eval-{run_id}"
    record.mkdir(parents=True, exist_ok=True)
    env = session_env(folder, tests=True)
    controls = {}
    for got in result["issues"]:
        n, item = got["number"], items.get(got["number"])
        wt = pathlib.Path(got.get("worktree") or "")
        if got.get("error") or item is None or got.get("hidden_tests", "").startswith("not run") or not wt.is_dir():
            say(f"saani eval retest: #{n}: skipped (no replayed repository left, or its tests never ran)")
            continue
        sha = item["landed"]
        if sha not in controls:
            ctl = folder / run_id / f"control-{sha[:10]}"
            log = record / f"control-{sha[:10]}-tests.txt"
            if not ctl.exists():
                make_repo(ctl, sha, root)
                core.run_setup(ctl, say=say)
            say(f"saani eval retest: control of {sha[:10]}: the landing's tests on the landed commit")
            code = tests(ctl, log, env)
            controls[sha] = (code, log.read_text(encoding="utf-8", errors="replace") if log.is_file() else "")
        if controls[sha][0] is None:
            say("saani eval retest: no landing tests set: nothing to score")
            return result
        try:
            apply_hidden_tests(wt, item, root)
        except SystemExit as e:
            say(f"saani eval retest: #{n}: hidden tests not applied: {str(e).splitlines()[0] if str(e) else 'git failed'}")
            continue
        log = record / f"{n}-retest.txt"
        say(f"saani eval retest: #{n}: the hidden tests again")
        code = tests(wt, log, env)
        v = hidden_verdict(code, log.read_text(encoding="utf-8", errors="replace") if log.is_file() else "", controls[sha][1])
        got.setdefault("hidden_tests_first", got.get("hidden_tests"))
        got["hidden_tests"], got["tests_code"] = v["verdict"], code
        got["hidden_new_failures"], got["control_failures"], got["control"] = v["new"], v["control_failures"], sha
    result["retested"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save(result)
    return result


def cmd_retest(args):
    from . import guard
    if not guard.RUN_ID.fullmatch(args.id or ""):
        raise SystemExit("saani eval retest: --id ID (the eval's id, letters, digits, - and _ only)")
    result = retest(args.id)
    if args.json:
        print(json.dumps(result, indent=1, ensure_ascii=False))
    else:
        print(render(result), end="")
    return 0


# ---------------------------------------------------------------- clean

def cleanable(run_id=None):
    """The run folders `saani eval run` made in the eval folder (each holds its MARK file), that run's only with `run_id`. Nothing else is
    ever touched: no branch, no worktree, no folder of the project's repository."""
    from . import guard
    folder = eval_dir()
    return [d for d in (sorted(folder.iterdir()) if folder.is_dir() else [])
            if d.is_dir() and not d.is_symlink() and guard.RUN_ID.fullmatch(d.name) and (d / MARK).is_file()
            and (run_id is None or d.name == run_id)]


def cmd_clean(args):
    from . import guard
    if args.id and not guard.RUN_ID.fullmatch(args.id):
        raise SystemExit(f"saani eval clean: id '{args.id}': letters, digits, - and _ only")
    runs = cleanable(args.id)
    if not runs:
        print("nothing to clean: no eval run folder" + (f" of {args.id}" if args.id else ""))
        return 0
    for d in runs:
        if args.dry_run:
            print(f"would remove the eval run folder {d} (its repositories)")
        elif core.force_remove_folder(d):
            print(f"removed the eval run folder {d}")
        else:
            print(f"the folder {d} is in use: run `saani eval clean` again later")
    if not args.dry_run and not args.id and not cleanable():
        folder = eval_dir()
        shutil.rmtree(folder / NO_GH, ignore_errors=True)
        try:
            folder.rmdir()
        except OSError:
            pass
    print("the reports (build/saani-eval-*.md, .json) and the briefs (build/saani-eval-<id>/) stay")
    return 0


# ---------------------------------------------------------------- the command

def cmd_eval(args):
    return {"pick": cmd_pick, "run": cmd_run, "report": cmd_report, "retest": cmd_retest, "clean": cmd_clean}[args.eval_cmd](args)


def add_parsers(sub):
    p = sub.add_parser("eval", help="replay landed issues with a candidate coder model and compare with the original landing (never reaches GitHub)")
    esub = p.add_subparsers(dest="eval_cmd", required=True)
    k = esub.add_parser("pick", help="the set: landed issues with a Result, acceptance criteria and tests, in build/saani-eval-set-<stamp>.json")
    k.add_argument("--count", type=int, help="how many landed issues (the most recent first)")
    k.add_argument("--since", type=datetime.date.fromisoformat, help="only issues landed on this date (YYYY-MM-DD) or later")
    k.set_defaults(run=cmd_eval)
    r = esub.add_parser("run", help="replay the set: per issue a repository at the base, the candidate coder, the fixed reviewer, the hidden tests")
    r.add_argument("--set", required=True, help="the set file `saani eval pick` wrote")
    r.add_argument("--coder-model", dest="coder_model", required=True, metavar="MODEL", help="the candidate: sonnet, opus, haiku or a full id claude-...")
    r.add_argument("--effort", default=None, metavar="LEVEL", help="the candidate coder's effort: low, medium, high, xhigh or max")
    r.add_argument("--budget", type=float, required=True, metavar="USD", help="stop before a session once this much is spent (estimate)")
    r.add_argument("--id", help="the eval's id (default: the date and time, YYYY-MM-DD_HHMM)")
    r.add_argument("--max-rounds", dest="max_rounds", type=int, default=MAX_ROUNDS, help=f"reviews per issue at most (default {MAX_ROUNDS})")
    r.add_argument("--minutes", type=float, default=CALL_MINUTES, help=f"a session is stopped past this many minutes (default {CALL_MINUTES})")
    r.add_argument("--json", action="store_true", help="print the result as JSON")
    r.set_defaults(run=cmd_eval)
    t = esub.add_parser("report", help="the report of an eval again, from build/saani-eval-<id>.json")
    t.add_argument("--id", required=True)
    t.add_argument("--json", action="store_true")
    t.set_defaults(run=cmd_eval)
    q = esub.add_parser("retest", help="score the hidden tests of an eval again against a control (the landing's tests on the landed commit): no model session, no spending")
    q.add_argument("--id", required=True)
    q.add_argument("--json", action="store_true")
    q.set_defaults(run=cmd_eval)
    c = esub.add_parser("clean", help="remove the eval's run folders and their repositories (the reports stay)")
    c.add_argument("--id", help="only this eval's")
    c.add_argument("--dry-run", action="store_true", help="print what would go")
    c.set_defaults(run=cmd_eval)
